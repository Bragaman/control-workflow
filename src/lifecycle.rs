use crate::{
    args::{s, strings},
    config::{Context, location},
    core::{self, extend},
    external::{self, error_code, launcher_may_be_alive},
    freehand, git, hc,
    store::{self, key, now},
};
use anyhow::{Result, anyhow, bail, ensure};
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

fn terminal_identity(pane: &Value) -> Result<&str> {
    pane["terminal_id"]
        .as_str()
        .filter(|id| !id.is_empty())
        .ok_or_else(|| anyhow!("Herdr не подтвердил terminal_id; нужна сверка"))
}

fn require_terminal(r: &Value, pane: &Value) -> Result<()> {
    ensure!(
        !s(r, "terminal_id").is_empty(),
        "При создании layout не сохранён terminal_id; нужна явная сверка"
    );
    ensure!(
        terminal_identity(pane)? == s(r, "terminal_id"),
        "Терминал запуска сменился; чужая работа сохранена"
    );
    Ok(())
}

pub fn workspace_binding(
    c: &Context,
    p: &mut Value,
    ns: &Value,
    repair: bool,
) -> Result<Option<Value>> {
    ensure!(
        p["layout_pending"].is_null(),
        "Неизвестен результат создания layout; сначала сверьте запуск {}",
        s(p, "layout_pending")
    );
    let session = ns["session"].as_str();
    if p["workspace"].is_null() {
        let result = c.herdr(&["workspace", "list"], session)?;
        ensure!(
            result["workspaces"].is_array(),
            "Некорректный список workspace"
        );
        return Ok(None);
    }
    if p["workspace_namespace"].is_null() {
        let evidence = c
            .runs()?
            .into_iter()
            .filter(|r| r["project"] == p["id"] && r["workspace"] == p["workspace"])
            .map(|r| {
                r.get("herdr_namespace")
                    .filter(|v| !v.is_null())
                    .unwrap_or(&r["herdr_session"])
                    .clone()
            })
            .collect::<Vec<_>>();
        if evidence.is_empty() || evidence.iter().any(|v| v != ns && *v != ns["session"]) {
            if repair && evidence.is_empty() {
                match c.herdr(&["workspace", "get", s(p, "workspace")], session) {
                    Err(e) if error_code(&e) == "workspace_not_found" => {
                        p["workspace"] = Value::Null;
                        p["workspace_namespace"] = ns.clone();
                        return Ok(None);
                    }
                    Err(e) => return Err(e),
                    Ok(_) => {}
                }
            }
            bail!(
                "Старая привязка workspace без подтверждённой сессии; используйте project-set --workspace"
            );
        }
    } else {
        ensure!(
            p["workspace_namespace"] == *ns,
            "Workspace принадлежит другому namespace; нужна явная перепривязка"
        );
    }
    let result = match c.herdr(&["workspace", "get", s(p, "workspace")], session) {
        Ok(v) => {
            ensure!(
                v["workspace"]["workspace_id"] == p["workspace"],
                "Herdr вернул другой workspace"
            );
            Some(v["workspace"].clone())
        }
        Err(e) if error_code(&e) == "workspace_not_found" => None,
        Err(e) => return Err(e),
    };
    p["workspace_namespace"] = ns.clone();
    Ok(result)
}
// Herdr omits optional agent on ordinary shells. Check pane identity before
// interpreting either an omitted agent or an explicit null as absence.
fn current_pane(c: &Context, r: &Value) -> Result<Option<Value>> {
    let v = match c.herdr(
        &["pane", "current", "--pane", s(r, "pane")],
        r["herdr_session"].as_str(),
    ) {
        Ok(v) => v,
        Err(e) if error_code(&e) == "pane_not_found" => return Ok(None),
        Err(e) => return Err(e),
    };
    let pane = &v["pane"];
    ensure!(
        pane.is_object()
            && pane["pane_id"] == r["pane"]
            && (pane["agent"].is_null() || pane["agent"].as_str().is_some_and(|v| !v.is_empty())),
        "Herdr не подтвердил состояние исполнителя"
    );
    Ok(Some(pane.clone()))
}
// A requested ID or a terminal title is not evidence of an actual thread.
fn capture_session(c: &Context, r: &mut Value) {
    if hc::enabled(r)
        || external::agent_kind(c, r) != "codex"
        || r["terminal_id"].as_str().is_none()
    {
        return;
    }
    let name = format!("cp-{}", s(r, "id").trim_start_matches("run-"));
    let Ok(v) = c.herdr_timeout(
        &["agent", "get", &name],
        r["herdr_session"].as_str(),
        Duration::from_secs(3),
    ) else {
        return;
    };
    let a = &v["agent"];
    let session = &a["agent_session"];
    if a["name"] == name
        && a["agent"] == "codex"
        && a["pane_id"] == r["pane"]
        && a["tab_id"] == r["tab"]
        && a["terminal_id"] == r["terminal_id"]
        && session["agent"] == "codex"
        && session["kind"] == "id"
        && session["source"] == "herdr:codex"
        && !s(session, "value").is_empty()
    {
        r["agent_session"] = session.clone();
    }
}
fn start_rejected(r: &Value) -> bool {
    ["startup_error", "error"].iter().any(|field| {
        serde_json::from_str::<Value>(s(r, field))
            .is_ok_and(|error| error["error"]["code"] == "agent_pane_busy")
    })
}

// Wait only on our newly created pane. Never send shell probes or input.
fn wait_new_shell(c: &Context, r: &Value) -> Result<()> {
    let deadline = Instant::now()
        + Duration::from_millis(
            c.settings["agent_start_timeout_ms"]
                .as_u64()
                .unwrap()
                .min(10_000),
        );
    let mut shell_pid = None;
    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        ensure!(
            !remaining.is_zero(),
            "Не дождались готовности нового shell; agent start не отправлен"
        );
        let v = c
            .herdr_timeout(
                &["pane", "process-info", "--pane", s(r, "pane")],
                r["herdr_session"].as_str(),
                remaining,
            )
            .map_err(|e| {
                anyhow!("Не дождались готовности нового shell; agent start не отправлен: {e}")
            })?;
        let info = &v["process_info"];
        ensure!(
            info["pane_id"] == r["pane"],
            "Herdr не подтвердил процессы нового shell"
        );
        if let Some(pid) = info["shell_pid"].as_u64().filter(|pid| *pid > 0) {
            ensure!(
                shell_pid.is_none_or(|old| old == pid),
                "Shell нового терминала сменился"
            );
            shell_pid = Some(pid);
            if info["foreground_process_group_id"].as_u64() == Some(pid)
                && info["foreground_processes"]
                    .as_array()
                    .is_some_and(|processes| {
                        processes.len() == 1
                            && processes[0]["pid"].as_u64() == Some(pid)
                            && matches!(
                                processes[0]["name"].as_str(),
                                Some(
                                    "sh" | "bash"
                                        | "zsh"
                                        | "fish"
                                        | "dash"
                                        | "ksh"
                                        | "mksh"
                                        | "csh"
                                        | "tcsh"
                                        | "elvish"
                                        | "xonsh"
                                        | "nu"
                                        | "pwsh"
                                        | "powershell"
                                )
                            )
                    })
            {
                return Ok(());
            }
        }
        ensure!(
            Instant::now() < deadline,
            "Не дождались готовности нового shell; agent start не отправлен"
        );
        std::thread::sleep(Duration::from_millis(100));
    }
}

pub fn require_absent(c: &Context, r: &Value) -> Result<()> {
    ensure!(
        !launcher_may_be_alive(r),
        "Подготовитель ещё работает: {}",
        s(r, "id")
    );
    c.check_namespace(r)?;
    ensure!(
        r["pane"].is_null() || !r["herdr_namespace"].is_null() || !r["herdr_session"].is_null(),
        "Не подтверждена сессия прежнего исполнителя: {}",
        s(r, "id")
    );
    ensure!(
        r["layout_intent"].is_null() || !r["pane"].is_null(),
        "Неизвестен результат создания layout: {}",
        s(r, "id")
    );
    ensure!(
        r["worktree_intent"].is_null(),
        "Неизвестен результат создания Git worktree: {}; сначала сверьте Git и состояние запуска",
        s(r, "id")
    );
    if freehand::enabled(r) {
        ensure!(
            freehand::process_state(r) == external::ProcessState::Absent,
            "FreeHand ещё работает либо видимость процесса неизвестна; повтор запрещён"
        );
        return Ok(());
    }
    if hc::enabled(r) {
        ensure!(hc::terminal(c, r)?.is_none(), "Терминал hc ещё работает");
        return Ok(());
    }
    if r["pane"].is_null() {
        return Ok(());
    }
    let Some(pane) = current_pane(c, r)? else {
        return Ok(());
    };
    ensure!(
        pane["agent"].is_null(),
        "Прежний исполнитель ещё работает; продолжите {} в {}",
        s(r, "id"),
        s(r, "pane")
    );
    ensure!(
        r["agent_start_intent"] != true || r["agent_start_completed"] == true || start_rejected(r),
        "Результат agent start неизвестен; сверьте {} через recover-start",
        s(r, "id")
    );
    Ok(())
}
/// Explicit operator confirmation after an ambiguous layout mutation.
pub fn recover_layout(c: &Context, r: &mut Value, t: &mut Value, a: &Value) -> Result<Value> {
    ensure!(!launcher_may_be_alive(r), "Подготовитель ещё работает");
    ensure!(
        ["launch_failed", "launching", "interrupted"].contains(&s(r, "status"))
            && r["agent_start_intent"].is_null(),
        "Восстановление доступно до старта агента"
    );
    ensure!(
        !hc::enabled(r),
        "Для hc используйте open для сверки запуска"
    );
    c.check_namespace(r)?;
    let ns = c.namespace(None)?;
    ensure!(ns == r["herdr_namespace"], "Выбран другой namespace");
    let intent = r["layout_intent"].clone();
    let kind = s(&intent, "kind");
    ensure!(
        ["repository_workspace", "worktree_open"].contains(&kind),
        "Нет поддерживаемого намерения layout"
    );
    for wt in r["worktrees"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет worktrees"))?
    {
        git::validate_worktree(wt)?;
    }
    let workspace = s(a, "workspace");
    let listed = c.herdr(
        &["worktree", "list", "--workspace", workspace],
        r["herdr_session"].as_str(),
    )?;
    ensure!(
        listed["source"]["repo_root"] == intent["repository"],
        "Workspace другого репозитория"
    );
    let mut p = c.read(&c.path("projects", s(t, "project"))?)?;
    ensure!(
        p["layout_pending"].is_null() || p["layout_pending"] == r["id"],
        "Проект не ожидает layout этого запуска"
    );
    if kind == "repository_workspace" {
        ensure!(
            listed["worktrees"].as_array().is_some_and(|items| items
                .iter()
                .any(|w| w["path"] == intent["repository"] && w["open_workspace_id"] == workspace)),
            "Нужен основной workspace репозитория"
        );
        if p["repository_workspaces"].is_null() {
            p["repository_workspaces"] = json!([]);
        }
        let bindings = p["repository_workspaces"]
            .as_array_mut()
            .ok_or_else(|| anyhow!("Некорректные привязки"))?;
        // A replacement is allowed only after Herdr positively confirms the
        // old parent is gone. Transport errors and live parents stay intact.
        for binding in bindings.iter().filter(|v| {
            v["repository"] == intent["repository"]
                && v["namespace"] == ns
                && v["workspace"] != workspace
        }) {
            match c.herdr(
                &["workspace", "get", s(binding, "workspace")],
                r["herdr_session"].as_str(),
            ) {
                Err(e) if error_code(&e) == "workspace_not_found" => {}
                Err(e) => return Err(e),
                Ok(_) => bail!("Уже есть живая привязка родителя"),
            }
        }
        bindings.retain(|v| {
            !(v["repository"] == intent["repository"]
                && v["namespace"] == ns
                && v["workspace"] != workspace)
        });
        if !bindings
            .iter()
            .any(|v| v["repository"] == intent["repository"] && v["namespace"] == ns)
        {
            bindings.push(
                json!({"repository":intent["repository"],"namespace":ns,"workspace":workspace}),
            );
        }
        r.as_object_mut().unwrap().remove("layout_intent");
    } else {
        ensure!(
            r["pane"].is_null() || (r["workspace"] == workspace && r["pane"] == a["pane"]),
            "Подтвердите сохранённые workspace и pane"
        );
        ensure!(
            listed["worktrees"].as_array().is_some_and(|items| items
                .iter()
                .any(|w| w["path"] == intent["path"] && w["open_workspace_id"] == workspace)),
            "Workspace другого checkout"
        );
        let panes = c.herdr(
            &["pane", "list", "--workspace", workspace],
            r["herdr_session"].as_str(),
        )?;
        let panes = panes["panes"]
            .as_array()
            .ok_or_else(|| anyhow!("Некорректные панели"))?;
        ensure!(
            panes.len() == 1 && panes[0]["pane_id"] == a["pane"] && panes[0]["agent"].is_null(),
            "Подтвердите единственную свободную панель через --pane"
        );
        ensure!(
            r["tab"].is_null() || r["tab"] == panes[0]["tab_id"],
            "Сохранённый tab изменился"
        );
        r["workspace"] = json!(workspace);
        r["pane"] = panes[0]["pane_id"].clone();
        r["tab"] = panes[0]["tab_id"].clone();
        if !r["terminal_id"].is_null() {
            require_terminal(r, &panes[0])?;
        }
        r["terminal_id"] = json!(terminal_identity(&panes[0])?);
        ensure!(!s(r, "tab").is_empty(), "Herdr не подтвердил tab");
        r["repository_workspace"] = json!({"repository":intent["repository"],"parent":intent["parent_workspace"],"path":intent["path"],"namespace":ns});
    }
    r["layout_recovery"] =
        json!({"at":now(),"workspace":workspace,"pane":a["pane"],"intent":intent});
    p.as_object_mut().unwrap().remove("layout_pending");
    c.save(&c.path("projects", s(t, "project"))?, &p)?;
    c.update(r, t)?;
    Ok(json!({"run":r["id"],"status":r["status"],"next":"open выбранной задачи продолжит запуск"}))
}
fn old_workspace_idle(c: &Context, p: &Value, ns: &Value, current: Option<&str>) -> Result<()> {
    for r in c.runs()? {
        if Some(s(&r, "id")) != current
            && r["project"] == p["id"]
            && r["workspace"] == p["workspace"]
        {
            // Finished cleanup is final evidence. Legacy launcher PIDs may be
            // invisible now, and Herdr may already have reused their pane IDs.
            if ["done", "cancelled"].contains(&s(&r, "status"))
                && ["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
            {
                continue;
            }
            ensure!(
                (r["herdr_namespace"].is_null() || r["herdr_namespace"] == *ns)
                    && r["herdr_session"] == ns["session"],
                "Namespace прежнего запуска не подтверждён: {}",
                s(&r, "id")
            );
            require_absent(c, &r)?;
        }
    }
    Ok(())
}
pub fn agent_state(c: &Context, r: &Value) -> Result<&'static str> {
    c.check_namespace(r)?;
    if hc::enabled(r) {
        let Some(v) = hc::terminal(c, r)? else {
            return Ok("absent");
        };
        return Ok(if v["argv"] == r["launch_argv"] {
            "confirmed"
        } else {
            "unconfirmed"
        });
    }
    let Some(pane) = current_pane(c, r)? else {
        return Ok("absent");
    };
    if pane["agent"].is_null() {
        return Ok("absent");
    }
    if pane["agent"] != external::agent_kind(c, r) {
        return Ok("unconfirmed");
    }
    let text = c.herdr_text(
        &[
            "pane",
            "read",
            s(r, "pane"),
            "--source",
            "recent-unwrapped",
            "--lines",
            "120",
        ],
        r["herdr_session"].as_str(),
        Duration::from_secs(60),
    )?;
    Ok(
        if text.contains(
            &c.run_file(s(r, "id"))?
                .with_file_name("assignment.md")
                .to_string_lossy()
                .to_string(),
        ) {
            "confirmed"
        } else {
            "unconfirmed"
        },
    )
}
fn confirm_agent_start(r: &mut Value) {
    r["agent_start_completed"] = json!(true);
    r.as_object_mut()
        .unwrap()
        .remove("startup_confirmation_pending");
}
pub fn mark_recovered(c: &Context, r: &mut Value, t: &mut Value) -> Result<()> {
    if hc::enabled(r) {
        hc::recover(c, r)?;
    }
    capture_session(c, r);
    confirm_agent_start(r);
    if let Some(error) = r.as_object_mut().unwrap().remove("error") {
        r["startup_error"] = error;
    }
    r["status"] = json!("running");
    t["status"] = json!("running");
    r["progress"] = json!(if freehand::enabled(r) {
        "Старт восстановлен: процесс FreeHand удерживает lease сохранённого запуска"
    } else {
        "Старт восстановлен: агент и путь задания подтверждены в созданном терминале"
    });
    c.update(r, t)
}
pub fn start(
    c: &Context,
    id: &str,
    reopen: bool,
    repair: bool,
    requested: Option<&str>,
    executor: Option<&str>,
) -> Result<Value> {
    let t = c.task(id)?;
    let (_, r) = start_task(c, t, reopen, repair, requested, executor)?;
    Ok(json!({"run":r["id"],"status":"launching","state":c.run_file(s(&r, "id"))?}))
}

fn inherit_plan(c: &Context, r: &mut Value, previous: Option<&Value>, dir: &Path) -> Result<()> {
    let mut source = c.root.join("tasks").join(s(r, "task")).join("plan.md");
    let mut expected = None;
    if let Some(old) = previous {
        let latest = c.run_file(s(old, "id"))?.with_file_name("plan.md");
        if latest.try_exists()? {
            source = latest;
        } else if let Some(hash) = old["initial_plan"]["sha256"].as_str() {
            source = latest.with_file_name("plan.initial.md");
            expected = Some(hash);
        }
    }
    if expected.is_none() && !source.try_exists()? {
        return Ok(());
    }
    ensure!(source.is_file(), "Нет файла плана {}", source.display());
    // Both files come from the same read even if the source changes during launch.
    let contents = fs::read(&source)?;
    let hash = crate::review::digest(&contents);
    ensure!(
        expected.is_none_or(|value| value == hash),
        "Повреждён исходный план {}. Сверьте checkpoint и восстановите plan.md",
        source.display()
    );
    let snapshot = dir.join("plan.initial.md");
    store::atomic(&snapshot, &contents)?;
    store::atomic(&dir.join("plan.md"), &contents)?;
    r["initial_plan"] = json!({"source":source,"path":snapshot,"sha256":hash});
    Ok(())
}

fn start_task(
    c: &Context,
    mut t: Value,
    reopen: bool,
    repair: bool,
    requested: Option<&str>,
    executor: Option<&str>,
) -> Result<(Value, Value)> {
    let mut selected_context = c.clone();
    if let Some(executor) = executor {
        selected_context.settings["adapter"] = json!(match executor {
            "freehand" if hc::enabled(&c.settings) => hc::FREEHAND,
            "freehand" | "freehand-headless" => freehand::ADAPTER,
            _ => bail!("Неизвестный executor"),
        });
    }
    let c = &selected_context;
    crate::review::guard_restart(c, &t)?;
    let run_profile = core::profile_for_run(c, &t, requested)?;
    crate::policy::check_task(c, &t, &run_profile)?;
    if freehand::selected(&c.settings) {
        freehand::validate(&run_profile)?;
    }
    ensure!(
        reopen || ["backlog", "ready"].contains(&s(&t, "status")),
        "Запуск разрешён для backlog/ready. Для blocked сохраните answer и продолжите текущий запуск; для прерванной — interrupt"
    );
    for dep in strings(&t["depends"]) {
        ensure!(
            c.task(&dep)?["status"] == "done",
            "Не завершена зависимость: {dep}"
        );
    }
    let mut p = c.read(&c.path("projects", s(&t, "project"))?)?;
    let ns = c.new_namespace()?;
    let mut previous = if let Some(id) = t["active_run"].as_str().map(str::to_owned) {
        let mut r = c.read(&c.run_file(&id)?)?;
        check_run_owner(&t, &r, &id)?;
        // Old launchers journalled a parent creation before even reading the
        // saved binding. Only this precise read failure proves no create/open
        // was sent; ambiguous creation failures must keep their journal.
        if r["pane"].is_null()
            && r["agent_start_intent"].is_null()
            && r["layout_intent"]["kind"] == "repository_workspace"
            && serde_json::from_str::<Value>(s(&r, "error")).is_ok_and(|e| {
                e["error"]["code"] == "workspace_not_found" && e["id"] == "cli:worktree:list"
            })
        {
            ensure!(
                !launcher_may_be_alive(&r),
                "Подготовитель ещё работает: {id}"
            );
            c.check_namespace(&r)?;
            ensure!(
                r["herdr_namespace"] == ns,
                "Namespace прежнего запуска изменился"
            );
            ensure!(
                p["layout_pending"].is_null() || p["layout_pending"] == id,
                "Другой запуск ожидает сверки layout"
            );
            let binding = p["repository_workspaces"]
                .as_array()
                .into_iter()
                .flatten()
                .find(|b| {
                    b["repository"] == r["layout_intent"]["repository"] && b["namespace"] == ns
                })
                .ok_or_else(|| anyhow!("Не найдена привязка для проверки прежнего родителя"))?;
            match c.herdr(
                &["worktree", "list", "--workspace", s(binding, "workspace")],
                r["herdr_session"].as_str(),
            ) {
                Err(e) if error_code(&e) == "workspace_not_found" => {}
                Err(e) => return Err(e),
                Ok(_) => bail!("Прежний родитель существует; нужна сверка сохранённого layout"),
            }
            r["layout_probe_recovery"] =
                json!({"at":now(),"intent":r["layout_intent"],"error":r["error"]});
            r.as_object_mut().unwrap().remove("layout_intent");
            p.as_object_mut().unwrap().remove("layout_pending");
            c.save(&c.path("projects", s(&p, "id"))?, &p)?;
            c.update(&mut r, &mut t)?;
        }
        if !r["worktree_intent"].is_null() {
            ensure!(
                !launcher_may_be_alive(&r),
                "Подготовитель ещё работает: {id}"
            );
            c.check_namespace(&r)?;
            ensure!(
                external::worktree_mutation_state(&r) == external::ProcessState::Absent,
                "Git worktree add ещё выполняется либо его состояние неизвестно; намерение сохранено, повторный запуск запрещён: {id}"
            );
            let intended = r["worktree_intent"].clone();
            let path = Path::new(s(&intended, "path"));
            let repo = Path::new(s(&intended, "repository"));
            if path.exists() {
                git::validate_worktree(&intended)?;
                r["worktrees"]
                    .as_array_mut()
                    .ok_or_else(|| anyhow!("Нет worktrees"))?
                    .push(intended);
            } else {
                ensure!(
                    intended["command_finished"] == true,
                    "Git завершился без подтверждённого checkout; исход мутации неизвестен, намерение сохранено: {id}"
                );
                let branch = format!("refs/heads/{}", s(&intended, "branch"));
                ensure!(
                    git::git(repo, &["rev-parse", "--verify", &branch], true)?.is_empty(),
                    "Ветка существует без ожидаемого worktree; нужна ручная сверка"
                );
                let registered = git::git(repo, &["worktree", "list", "--porcelain"], false)?;
                ensure!(
                    !registered
                        .lines()
                        .any(|line| line == format!("worktree {}", path.display())),
                    "Git зарегистрировал отсутствующий worktree; нужна ручная сверка"
                );
            }
            r.as_object_mut().unwrap().remove("worktree_intent");
            c.update(&mut r, &mut t)?;
        }
        if r["pane"].is_null() && r["layout_intent"]["kind"] == "worktree_open" {
            ensure!(
                !launcher_may_be_alive(&r),
                "Подготовитель ещё работает: {id}"
            );
            c.check_namespace(&r)?;
            ensure!(
                p["layout_pending"].is_null() || p["layout_pending"] == id,
                "Другой запуск ожидает сверки layout"
            );
            let intent = &r["layout_intent"];
            let listed = match c.herdr(
                &[
                    "worktree",
                    "list",
                    "--workspace",
                    s(intent, "parent_workspace"),
                ],
                r["herdr_session"].as_str(),
            ) {
                Ok(listed) => listed,
                // A vanished parent does not prove its child disappeared.
                // Query by repository before allowing another worktree open.
                Err(e) if error_code(&e) == "workspace_not_found" => c.herdr(
                    &["worktree", "list", "--cwd", s(intent, "repository")],
                    r["herdr_session"].as_str(),
                )?,
                Err(e) => return Err(e),
            };
            ensure!(
                listed["source"]["repo_root"] == intent["repository"],
                "Родительский workspace относится к другому репозиторию"
            );
            let matches = listed["worktrees"]
                .as_array()
                .ok_or_else(|| anyhow!("Некорректный список worktree"))?
                .iter()
                .filter(|w| w["path"] == intent["path"])
                .collect::<Vec<_>>();
            ensure!(
                matches.len() == 1 && matches[0]["open_workspace_id"].is_null(),
                "Результат worktree open не подтверждён как отсутствующий; нужна ручная сверка"
            );
            p.as_object_mut().unwrap().remove("layout_pending");
            c.save(&c.path("projects", s(&p, "id"))?, &p)?;
            r.as_object_mut().unwrap().remove("layout_intent");
            c.update(&mut r, &mut t)?;
        }
        require_absent(c, &r)?;
        Some(r)
    } else {
        None
    };
    if !hc::enabled(&c.settings) && !freehand::enabled(&c.settings) {
        if t["code"] == true {
            ensure!(
                p["layout_pending"].is_null(),
                "Неизвестен результат создания layout; сначала сверьте запуск {}",
                s(&p, "layout_pending")
            );
        } else {
            let workspace = workspace_binding(c, &mut p, &ns, repair)?;
            if !p["workspace"].is_null() && workspace.is_none() {
                old_workspace_idle(c, &p, &ns, None)?;
            }
        }
        // session list discovers socket paths without proving socket access. Probe
        // only after validating bindings, before claiming a run or detaching.
        c.herdr(&["workspace", "list"], ns["session"].as_str())
        .map_err(|e| anyhow!("Нет доступа к herdr socket: {e}. При запрете песочницы повторите ту же команду вне неё; задача не запущена"))?;
        c.save(&c.path("projects", s(&p, "id"))?, &p)?;
    }
    let repos = if t["repositories"].is_null() {
        &p["repositories"]
    } else {
        &t["repositories"]
    };
    ensure!(
        t["code"] != true || !strings(repos).is_empty(),
        "Для изменения кода сначала укажите репозиторий проекта или задачи"
    );
    let repos = if t["code"] == true {
        strings(repos)
            .iter()
            .map(location)
            .collect::<Result<Vec<_>>>()?
    } else {
        vec![]
    };
    for repo in &repos {
        let top = location(git::git(repo, &["rev-parse", "--show-toplevel"], false)?)?;
        ensure!(
            *repo == top,
            "Укажите корень репозитория: {}",
            top.display()
        );
        git::git(repo, &["rev-parse", "--verify", "HEAD"], false)?;
    }
    let id = key("run-");
    if requested.is_none() {
        extend(&mut t, run_profile.clone());
    }
    let mut r = json!({"id":id,"task":t["id"],"project":p["id"],"status":"launching","created_at":now(),"updated_at":now(),"repositories":repos,"worktrees":[],"previous_run":t["active_run"],"workspace":null,"tab":null,"pane":null,"worker_pid":null,"herdr_session":ns["session"],"herdr_namespace":ns,"adapter":c.settings["adapter"],"capabilities":external::capabilities(s(&c.settings,"adapter")),"access_policy":if c.settings["adapter"]=="herdr-claude"{"default"}else{"workspace-write"},"program_root":c.program,"state_root":c.root,"bindings_root":c.bindings,"git_mode":t["git_mode"].as_str().unwrap_or("main")});
    if freehand::selected(&r) {
        r["access_policy"] = json!("host-permissions");
    }
    extend(&mut r, run_profile);
    if let Some(prev) = &previous
        && let Some(wts) = prev["worktrees"].as_array().filter(|w| !w.is_empty())
    {
        ensure!(
            wts.iter()
                .map(|w| w["repository"].clone())
                .collect::<Vec<_>>()
                == repos
                    .iter()
                    .take(wts.len())
                    .map(|r| json!(r))
                    .collect::<Vec<_>>(),
            "Набор репозиториев изменился. Сначала явно разберите прежние worktree"
        );
        r["worktrees"] = prev["worktrees"].clone();
    }
    let dir = c.run_file(&id)?.parent().unwrap().to_path_buf();
    inherit_plan(c, &mut r, previous.as_ref(), &dir)?;
    fs::create_dir_all(&dir)?;
    if reopen && let Some(prev) = &mut previous {
        prev["status"] = json!("interrupted");
        prev["interruption"] = json!(
            "open: подтверждено отсутствие исполнителя, контекст сохранён для нового запуска"
        );
        prev["updated_at"] = json!(now());
        c.save(&c.run_file(s(prev, "id"))?, prev)?;
    }
    t["active_run"] = json!(id);
    t["runs"]
        .as_array_mut()
        .ok_or_else(|| anyhow!("runs должен быть списком"))?
        .push(json!(id));
    t["status"] = json!("running");
    r["launcher_lease"] = json!(dir.join("launcher.lock"));
    c.update(&mut r, &mut t)?;
    let spawn = (|| {
        fs::write(
            dir.join("launcher.log"),
            "launcher: spawning; process visibility is tracked by launcher.lock\n",
        )?;
        external::detach_launcher(
            c.child().arg("_launch").arg(&id),
            &dir.join("launcher.log"),
            &dir.join("launcher.lock"),
        )
    })();
    match spawn {
        Ok(child) => {
            r["worker_pid"] = json!(child);
            r["worker_identity"] = json!(external::identity(child as i64));
            c.update(&mut r, &mut t)?;
        }
        Err(e) => {
            r["launcher_spawn_failed"] = json!(true);
            r["status"] = json!("launch_failed");
            r["error"] = json!(e.to_string());
            t["status"] = json!("blocked");
            c.update(&mut r, &mut t)?;
            return Err(e);
        }
    }
    Ok((t, r))
}
/// Caller holds the state lock. Never discard an ambiguous external mutation.
pub fn reconcile_launcher(c: &Context, r: &mut Value) -> Result<()> {
    if r["status"] != "launching"
        || external::launcher_state(r) != external::ProcessState::Absent
        || r["agent_start_intent"] == true
        || r["startup_confirmation_pending"] == true
    {
        return Ok(());
    }
    let mut t = c.task(s(r, "task"))?;
    if t["active_run"] != r["id"] {
        return Ok(());
    }
    r["status"] = json!("launch_failed");
    r["error"] = json!(
        "launcher завершился до завершения подготовки. Прочитайте launcher.log и docs/recovery.md; повтор open допустим только после проверки сохранённых намерений"
    );
    t["status"] = json!("blocked");
    let f = c
        .run_file(s(r, "id"))?
        .with_file_name("startup-checkpoint.md");
    store::atomic(&f, format!("# Потерян подготовитель\n\n{}\n\nНамерения worktree/layout/start сохранены в state.json; неизвестный исход запрещает слепой повтор.\n", s(r, "error")).as_bytes())?;
    r["checkpoint"] = json!(f);
    c.update(r, &mut t)
}
fn summary(c: &Context, t: &Value, r: Option<&Value>, action: &str) -> Result<Value> {
    let mut v = json!({"task":t["id"],"title":t["title"],"status":t["status"],"goal":t["goal"],"action":action});
    v["reviewer"] = t["reviewer"].clone();
    v["agent_review_policy"] = json!(t["agent_review_policy"].as_str().unwrap_or("manual"));
    let dir = if let Some(r) = r {
        extend(&mut v, core::run_context(r));
        v["adapter"] = r["adapter"].clone();
        if freehand::enabled(r) {
            v["freehand"] = freehand::inspect(r);
        }
        if hc::enabled(r) {
            v["hc"] = if matches!(action, "result" | "awaiting_answer") {
                hc::inspect(c, r)
            } else {
                hc::client(c, r, None)
            };
            if let Some(next_action) = v["hc"].get("next_action").cloned() {
                v["next_action"] = next_action;
            }
        }
        if action == "result" {
            v["result_summary"] = core::compact_summary(c, r)?;
        }
        extend(
            &mut v,
            json!({"run":r["id"],"run_status":r["status"],"state":c.run_file(s(r,"id"))?,"workspace":r["workspace"],"tab":r["tab"],"pane":r["pane"]}),
        );
        for k in [
            "model",
            "reasoning_effort",
            "profile",
            "model_selection",
            "error",
            "progress",
            "initial_plan",
        ] {
            if let Some(value) = r.get(k) {
                v[k] = value.clone();
            }
        }
        if let Some(prev) = r["previous_run"].as_str() {
            v["previous_run"] = json!(prev);
            let f = c.run_file(prev)?.with_file_name("checkpoint.md");
            if f.exists() {
                v["previous_checkpoint"] = json!(f);
            }
        }
        c.run_file(s(r, "id"))?.parent().unwrap().to_path_buf()
    } else {
        c.root.join("tasks").join(s(t, "id"))
    };
    for k in ["plan", "checkpoint", "result"] {
        let f = dir.join(format!("{k}.md"));
        if f.exists() {
            v[k] = json!(f);
        }
    }
    if r.is_some() && dir.join("questions.json").exists() {
        let q = c.read(&dir.join("questions.json"))?;
        if q["answer"].is_null() {
            v["question"] = q["question"].clone();
            v["checkpoint"] = q["checkpoint"].clone();
        }
    }
    Ok(v)
}
fn check_executor(executor: Option<&str>, r: &Value) -> Result<()> {
    ensure!(
        match executor {
            None => true,
            Some("freehand") => freehand::selected(r),
            Some("freehand-headless") => freehand::enabled(r),
            _ => false,
        },
        "--executor требует нового запуска; текущий исполнитель {} ещё используется",
        s(r, "adapter")
    );
    Ok(())
}
fn check_run_owner(t: &Value, r: &Value, id: &str) -> Result<()> {
    ensure!(
        r["task"] == t["id"]
            && r["id"] == id
            && (r["project"].is_null() || r["project"] == t["project"]),
        "Предыдущий запуск не соответствует задаче и проекту"
    );
    Ok(())
}

fn open_one(
    c: &Context,
    id: &str,
    requested: Option<&str>,
    executor: Option<&str>,
) -> Result<Value> {
    let mut t = c.task(id)?;
    let selected = requested
        .map(|name| core::profile_for_run(c, &t, Some(name)))
        .transpose()?;
    let mut r = t["active_run"]
        .as_str()
        .map(|id| c.read(&c.run_file(id)?))
        .transpose()?;
    if let Some(run) = &r {
        check_run_owner(&t, run, s(&t, "active_run"))?;
    }
    if let Some(r) = &mut r
        && r["adapter"] == hc::ADAPTER
        && r["restore_open"] == false
        && !["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
    {
        r["restore_open"] = json!(true);
        c.update(r, &mut t)?;
    }
    if ["done", "cancelled", "review"].contains(&s(&t, "status")) {
        ensure!(
            requested.is_none() && executor.is_none(),
            "--profile/--executor требуют нового запуска; задача находится в {}",
            t["status"]
        );
        if t["status"] == "review"
            && let Some(r) = &mut r
            && hc::retry_desktop(c, r)
        {
            c.update(r, &mut t)?;
        }
        return summary(c, &t, r.as_ref(), "result");
    }
    if let Some(r) = &mut r
        && r["status"] == "blocked"
    {
        check_executor(executor, r)?;
        crate::policy::check_reuse(selected.as_ref(), r)?;
        if hc::retry_desktop(c, r) {
            c.update(r, &mut t)?;
        }
        return summary(c, &t, Some(r), "awaiting_answer");
    }
    if let Some(mut r) = r {
        freehand::reconcile(c, &mut r)?;
        reconcile_launcher(c, &mut r)?;
        if !hc::enabled(&r) && !freehand::enabled(&r) {
            let ns = c.namespace(None)?;
            ensure!(
                (!r["herdr_namespace"].is_null() && r["herdr_namespace"] == ns)
                    || (r["herdr_namespace"].is_null() && r["herdr_session"] == ns["session"]),
                "Запуск принадлежит другому или неподтверждённому namespace"
            );
        }
        if launcher_may_be_alive(&r) {
            check_executor(executor, &r)?;
            ensure!(
                external::launcher_state(&r) != external::ProcessState::Unknown,
                "Видимость launcher неизвестна (PID namespace или недоступный lease); повторный запуск запрещён. Сверьте подготовитель с хоста и docs/recovery.md"
            );
            c.check_namespace(&r)?;
            crate::policy::check_reuse(selected.as_ref(), &r)?;
            return summary(
                c,
                &t,
                Some(&r),
                if freehand::enabled(&r) && r["status"] == "running" {
                    "existing"
                } else {
                    "preparing"
                },
            );
        }
        if freehand::enabled(&r) {
            c.check_namespace(&r)?;
            let state = freehand::process_state(&r);
            ensure!(
                state != external::ProcessState::Unknown,
                "Видимость процесса FreeHand неизвестна; повтор запрещён. Проверьте freehand.lock и freehand.log на машине исполнителя"
            );
            if state == external::ProcessState::Alive {
                check_executor(executor, &r)?;
                crate::policy::check_reuse(selected.as_ref(), &r)?;
                let action =
                    if ["launching", "launch_failed", "interrupted"].contains(&s(&r, "status")) {
                        crate::review::guard_restart(c, &t)?;
                        mark_recovered(c, &mut r, &mut t)?;
                        "recovered"
                    } else {
                        "existing"
                    };
                return summary(c, &t, Some(&r), action);
            }
        } else if hc::enabled(&r) {
            if let Some(v) = hc::terminal(c, &r)? {
                check_executor(executor, &r)?;
                let needs_identity = r["pane"].is_null() || r["hc_created_ms"].is_null();
                hc::confirm(&mut r, &v)?;
                crate::policy::check_reuse(selected.as_ref(), &r)?;
                let mut t = t.clone();
                let action =
                    if ["launch_failed", "interrupted", "launching"].contains(&s(&r, "status")) {
                        crate::review::guard_restart(c, &t)?;
                        mark_recovered(c, &mut r, &mut t)?;
                        "recovered"
                    } else {
                        let layout_changed = hc::retry_desktop(c, &mut r);
                        if needs_identity {
                            confirm_agent_start(&mut r);
                        }
                        if needs_identity || layout_changed {
                            c.update(&mut r, &mut t)?;
                        }
                        "existing"
                    };
                let mut result = summary(c, &t, Some(&r), action)?;
                result["hc"] = hc::client(c, &r, Some(&v));
                return Ok(result);
            }
        } else if !r["pane"].is_null() {
            c.check_namespace(&r)?;
            if let Some(pane) = current_pane(c, &r)?
                && !pane["agent"].is_null()
            {
                check_executor(executor, &r)?;
                ensure!(
                    pane["agent"] == external::agent_kind(c, &r)
                        && agent_state(c, &r)? == "confirmed",
                    "Терминал не подтверждает исполнителя с заданием этого запуска"
                );
                crate::policy::check_reuse(selected.as_ref(), &r)?;
                let mut t = t;
                let mut action = "existing";
                if ["launch_failed", "interrupted", "launching"].contains(&s(&r, "status")) {
                    crate::review::guard_restart(c, &t)?;
                    mark_recovered(c, &mut r, &mut t)?;
                    action = "recovered";
                } else {
                    let confirm_start = r["startup_confirmation_pending"] == true
                        || (r["worker_start_confirmed"] == true
                            && r["agent_start_completed"] != true);
                    let capture = r["agent_session"].is_null();
                    if capture {
                        capture_session(c, &mut r);
                    }
                    if confirm_start {
                        confirm_agent_start(&mut r);
                    }
                    if confirm_start || (capture && !r["agent_session"].is_null()) {
                        c.update(&mut r, &mut t)?;
                    }
                }
                return summary(c, &t, Some(&r), action);
            }
        }
    }
    ensure!(
        ["backlog", "ready", "running", "blocked"].contains(&s(&t, "status")),
        "Открытие недоступно для статуса {}",
        s(&t, "status")
    );
    let reopen = !t["active_run"].is_null();
    let (t, r) = start_task(c, t, reopen, true, requested, executor)?;
    let mut result = summary(c, &t, Some(&r), "preparing")?;
    // The terminal server can have a different PATH from the manager.
    let agent = external::agent_kind(c, &r);
    if !freehand::selected(&r) && crate::shipping::which(agent).is_none() {
        result["warning"] = json!(format!(
            "{agent} не найден в PATH панели. Подготовка началась. Проверьте {agent} в терминале исполнителя и статус через run {} --compact",
            s(&r, "id")
        ));
    }
    Ok(result)
}
pub fn open(c: &Context, a: &Value) -> Result<Value> {
    let mut results = vec![];
    let mut seen = std::collections::HashSet::new();
    for id in strings(&a["ids"]) {
        if !seen.insert(id.clone()) {
            continue;
        }
        let _lock = c.lock()?;
        match open_one(c, &id, a["profile"].as_str(), a["executor"].as_str()) {
            Ok(v) => results.push(v),
            Err(e) => {
                let hc_unavailable = e.is::<hc::ConnectionUnavailable>();
                let spawn_failed = e.is::<external::SpawnError>();
                let next_action = if spawn_failed {
                    "Проверьте установку команды, PATH, путь в bindings/runtime.json и право на запуск. Выполните doctor".into()
                } else if hc_unavailable {
                    let mut operation = format!("open {}", quote(&id));
                    if let Some(profile) = a["profile"].as_str() {
                        operation.push_str(&format!(" --profile {}", quote(profile)));
                    }
                    if let Some(executor) = a["executor"].as_str() {
                        operation.push_str(&format!(" --executor {}", quote(executor)));
                    }
                    hc::retry(c, &operation)
                } else {
                    "Прочитайте файлы указанного запуска и docs/recovery.md программы".into()
                };
                let mut v = json!({"task":id,"action":"error","error":e.to_string(),"error_code":error_code(&e),"next_action":next_action});
                if let Ok(t) = c.task(&id) {
                    extend(
                        &mut v,
                        crate::args::subset(&t, &["title", "status", "goal"]),
                    );
                    if spawn_failed {
                        v["adapter"] = c.settings["adapter"].clone();
                        v["active_run"] = t["active_run"].clone();
                        let step = if t["active_run"].is_null() {
                            "Новый запуск не создан. После исправления повторите open"
                        } else {
                            "Сначала сверьте сохранённый запуск и терминал. Не запускайте второго исполнителя"
                        };
                        v["next_action"] = json!(format!("{next_action}. {step}"));
                    }
                    if let Some(run) = t["active_run"].as_str()
                        && let Ok(r) = c.read(&c.run_file(run)?)
                        && check_run_owner(&t, &r, run).is_ok()
                    {
                        extend(&mut v, core::run_context(&r));
                        extend(
                            &mut v,
                            json!({"run":run,"run_status":r["status"],"state":c.run_file(run)?,"tab":r["tab"],"pane":r["pane"]}),
                        );
                        if spawn_failed || (hc_unavailable && hc::enabled(&r)) {
                            v["adapter"] = r["adapter"].clone();
                        }
                        if hc_unavailable && hc::enabled(&r) {
                            v["hc"] = hc::client(c, &r, None);
                            v["hc"]["terminal_state"] = json!("unknown");
                        }
                    }
                }
                results.push(v);
            }
        }
    }
    Ok(Value::Array(results))
}

fn save_worker_start(c: &Context, r: &mut Value, t: &mut Value) -> Result<Value> {
    core::confirm_worker_start(r);
    if r["status"] == "launching" {
        r["status"] = json!("running");
        t["status"] = json!("running");
    }
    c.update(r, t)?;
    Ok(json!({"run":r["id"],"status":r["status"]}))
}

pub fn launch(c: &Context, id: &str) -> Result<Value> {
    let result = launch_inner(c, id);
    if let Err(error) = &result {
        let _lock = c.lock()?;
        let mut r = c.read(&c.run_file(id)?)?;
        let mut t = c.task(s(&r, "task"))?;
        if t["active_run"] == id
            && r["status"] == "launching"
            && r["worker_pid"].as_u64() == Some(std::process::id() as u64)
            && external::identity_matches(std::process::id() as i64, &r["worker_identity"])
        {
            // The worker can report work after launch_inner saves the startup error.
            if r["startup_error"].is_string() && r["worker_start_confirmed"] == true {
                return save_worker_start(c, &mut r, &mut t);
            }
            r["status"] = json!("launch_failed");
            r["error"] = json!(error.to_string());
            t["status"] = json!("blocked");
            let f = c.run_file(id)?.with_file_name("startup-checkpoint.md");
            store::atomic(&f,format!("# Ошибка подготовки\n\n{error}\n\nСостояние и намерения сохранены в state.json. Не повторяйте create/start вслепую. Сверьте layout и исполнителя в сохранённом namespace. При живом агенте с assignment этого запуска используйте recover-start.\n").as_bytes())?;
            r["checkpoint"] = json!(f);
            c.update(&mut r, &mut t)?;
            core::notification(
                c,
                &format!("Не удалось запустить {}", s(&t, "id")),
                &error.to_string(),
                Some(&r),
            )?;
        }
    }
    result
}
fn launch_inner(c: &Context, id: &str) -> Result<Value> {
    let mut r;
    let mut t;
    {
        let _lock = c.lock()?;
        r = c.read(&c.run_file(id)?)?;
        t = c.task(s(&r, "task"))?;
        c.current(&t, id)?;
        ensure!(
            r["status"] == "launching"
                && r["worker_pid"].as_u64() == Some(std::process::id() as u64)
                && external::identity_matches(std::process::id() as i64, &r["worker_identity"]),
            "Запуск уже подготовлен или принадлежит другому подготовителю"
        );
        c.check_namespace(&r)?;
        if r["model"].is_null() || r["reasoning_effort"].is_null() {
            extend(&mut r, core::profile(c, &t)?);
            c.update(&mut r, &mut t)?;
        }
    }
    let repos = strings(&r["repositories"]);
    let done = r["worktrees"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет worktrees"))?
        .len();
    for (index, repo) in repos.iter().enumerate().skip(done) {
        let wt = location(c.worktrees_root())?
            .join(s(&t, "id"))
            .join(format!("{index}-{id}"));
        let branch = format!("control/{}/{id}", s(&t, "id"));
        // Record the intended checkout before invoking Git: a failed or timed-out
        // command may still have created it and must not be repeated blindly.
        let mutation_lease = {
            let _lock = c.lock()?;
            t = c.task(s(&r, "task"))?;
            r = c.current(&t, id)?;
            let lease_path = c
                .run_file(id)?
                .with_file_name(format!("worktree-{index}.lock"));
            let lease = external::ProcessLease::create(&lease_path)?;
            r["worktree_intent"] = json!({"repository":repo,"path":wt,"branch":branch,"main_branch":git::main_branch(Path::new(repo),None)?});
            r["worktree_intent"]["lease"] = json!(lease_path);
            c.update(&mut r, &mut t)?;
            lease
        };
        fs::create_dir_all(wt.parent().unwrap())?;
        let (ok, diagnostic) = git::add_worktree(Path::new(repo), &wt, &branch, &mutation_lease)?;
        if !ok {
            // A normal failed return is evidence of completion. Timeout, spawn
            // error or parent death never records this: missing files alone
            // cannot prove that an orphaned descendant will not write later.
            let _lock = c.lock()?;
            t = c.task(s(&r, "task"))?;
            r = c.current(&t, id)?;
            r["worktree_intent"]["command_finished"] = json!(true);
            c.update(&mut r, &mut t)?;
            bail!("Git worktree add не выполнен: {diagnostic}");
        }
        r["worktrees"].as_array_mut().unwrap().push(json!({"repository":repo,"path":wt,"branch":branch,"main_branch":git::main_branch(Path::new(repo),None)?}));
        let _lock = c.lock()?;
        let mut fresh = c.current(&c.task(s(&r, "task"))?, id)?;
        ensure!(
            fresh["status"] == "launching",
            "Подготовка остановлена: {}",
            s(&fresh, "status")
        );
        fresh["worktrees"] = r["worktrees"].clone();
        fresh.as_object_mut().unwrap().remove("worktree_intent");
        r = fresh;
        t = c.task(s(&r, "task"))?;
        c.update(&mut r, &mut t)?;
    }
    for wt in r["worktrees"].as_array().unwrap() {
        ensure!(
            Path::new(s(wt, "path")).is_dir(),
            "Не найден сохранённый worktree: {}",
            s(wt, "path")
        );
    }
    let project = c.read(&c.path("projects", s(&t, "project"))?)?;
    let cwd = if let Some(wt) = r["worktrees"].as_array().unwrap().first() {
        PathBuf::from(s(wt, "path"))
    } else {
        location(
            project["cwd"]
                .as_str()
                .map(PathBuf::from)
                .or_else(|| c.machine["cwd"].as_str().map(PathBuf::from))
                .unwrap_or(c.root.clone()),
        )?
    };
    ensure!(cwd.is_dir(), "Не найден рабочий каталог: {}", cwd.display());
    if freehand::enabled(&r) {
        return freehand::launch(c, id, &cwd);
    }
    if hc::enabled(&r) {
        return hc::launch(c, id, &cwd, &mut t, &mut r);
    }
    let layout;
    {
        let _lock = c.lock()?;
        t = c.task(s(&r, "task"))?;
        r = c.current(&t, id)?;
        ensure!(
            r["status"] == "launching",
            "Подготовка остановлена: {}",
            s(&r, "status")
        );
        let mut p = c.read(&c.path("projects", s(&t, "project"))?)?;
        let ns = r["herdr_namespace"].clone();
        let workspace = if r["worktrees"].as_array().unwrap().is_empty() {
            workspace_binding(c, &mut p, &ns, false)?
        } else {
            ensure!(
                p["layout_pending"].is_null(),
                "Неизвестен результат создания layout; сначала сверьте запуск {}",
                s(&p, "layout_pending")
            );
            None
        };
        if !r["worktrees"].as_array().unwrap().is_empty() {
            // Code tasks use a repository workspace as the parent, independent
            // of the project's ordinary workspace used by no-code tasks.
            let first = r["worktrees"][0].clone();
            let repo = s(&first, "repository");
            ensure!(
                p["repository_workspaces"].is_null() || p["repository_workspaces"].is_array(),
                "Некорректные привязки репозиториев"
            );
            let entries = p["repository_workspaces"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|v| v["repository"] == repo && v["namespace"] == ns)
                .collect::<Vec<_>>();
            ensure!(
                entries.len() <= 1,
                "Неоднозначные привязки родителя репозитория"
            );
            let entry = entries.first().map(|entry| (*entry).clone());
            if let Some(entry) = &entry {
                ensure!(
                    !s(entry, "workspace").is_empty(),
                    "Нет workspace в привязке репозитория"
                );
            }
            // Reads have no mutation outcome to reconcile. Do them before
            // claiming layout_pending, and replace only a missing parent in
            // the namespace selected by this run.
            let parent = if let Some(entry) = &entry {
                match c.herdr(
                    &["worktree", "list", "--workspace", s(entry, "workspace")],
                    r["herdr_session"].as_str(),
                ) {
                    Ok(listed) => {
                        ensure!(
                            listed["source"]["repo_root"] == repo,
                            "Родительский workspace относится к другому репозиторию"
                        );
                        Some(s(entry, "workspace").to_owned())
                    }
                    Err(e) if error_code(&e) == "workspace_not_found" => None,
                    Err(e) => return Err(e),
                }
            } else {
                None
            };
            let parent = if let Some(parent) = parent {
                parent
            } else {
                r["layout_intent"] =
                    json!({"kind":"repository_workspace","repository":repo,"path":first["path"]});
                p["layout_pending"] = json!(id);
                c.update(&mut r, &mut t)?;
                c.save(&c.path("projects", s(&p, "id"))?, &p)?;
                let created = c.herdr(
                    &[
                        "workspace",
                        "create",
                        "--cwd",
                        repo,
                        "--label",
                        s(&p, "name"),
                        "--no-focus",
                    ],
                    r["herdr_session"].as_str(),
                )?;
                let parent = s(&created["workspace"], "workspace_id").to_owned();
                ensure!(
                    !parent.is_empty(),
                    "Herdr не подтвердил родительский workspace"
                );
                if p["repository_workspaces"].is_null() {
                    p["repository_workspaces"] = json!([]);
                }
                let bindings = p["repository_workspaces"]
                    .as_array_mut()
                    .ok_or_else(|| anyhow!("Некорректные привязки репозиториев"))?;
                bindings.retain(|b| !(b["repository"] == repo && b["namespace"] == ns));
                bindings.push(json!({"repository":repo,"namespace":ns,"workspace":parent}));
                if let Some(entry) = &entry {
                    r["workspace_recovery"] = json!({"old":entry["workspace"],"new":parent,"reason":"workspace_not_found","repository":repo});
                }
                r["repository_parent_created"] =
                    json!({"workspace":parent,"repository":repo,"namespace":ns});
                c.update(&mut r, &mut t)?;
                p.as_object_mut().unwrap().remove("layout_pending");
                c.save(&c.path("projects", s(&p, "id"))?, &p)?;
                r.as_object_mut().unwrap().remove("layout_intent");
                c.update(&mut r, &mut t)?;
                parent
            };
            let listed = c.herdr(
                &["worktree", "list", "--workspace", &parent],
                r["herdr_session"].as_str(),
            )?;
            ensure!(
                listed["source"]["repo_root"] == repo,
                "Родительский workspace относится к другому репозиторию"
            );
            let matches = listed["worktrees"]
                .as_array()
                .ok_or_else(|| anyhow!("Некорректный список worktree"))?
                .iter()
                .filter(|w| w["path"] == first["path"])
                .collect::<Vec<_>>();
            ensure!(
                matches.len() == 1,
                "Git worktree не найден однозначно в Herdr"
            );
            if !matches[0]["open_workspace_id"].is_null() {
                let previous = r["previous_run"]
                    .as_str()
                    .map(|id| c.read(&c.run_file(id)?))
                    .transpose()?;
                ensure!(
                    previous
                        .as_ref()
                        .is_some_and(|prev| prev["workspace"] == matches[0]["open_workspace_id"]
                            && prev["herdr_namespace"] == ns),
                    "Worktree уже открыт в неподтверждённом workspace"
                );
            }
            r["layout_intent"] = json!({"kind":"worktree_open","repository":repo,"path":first["path"],"parent_workspace":parent});
            p["layout_pending"] = json!(id);
            c.update(&mut r, &mut t)?;
            c.save(&c.path("projects", s(&p, "id"))?, &p)?;
            let opened = c.herdr(
                &[
                    "worktree",
                    "open",
                    "--workspace",
                    &parent,
                    "--path",
                    s(&first, "path"),
                    "--label",
                    s(&t, "id"),
                    "--no-focus",
                ],
                r["herdr_session"].as_str(),
            )?;
            ensure!(
                opened["worktree"]["path"] == first["path"]
                    && opened["workspace"]["worktree"]["checkout_path"] == first["path"],
                "Herdr вернул другой worktree"
            );
            if opened["already_open"] == true {
                let previous = r["previous_run"]
                    .as_str()
                    .map(|id| c.read(&c.run_file(id)?))
                    .transpose()?;
                ensure!(
                    previous.as_ref().is_some_and(|prev| prev["workspace"]
                        == opened["workspace"]["workspace_id"]
                        && prev["pane"] == opened["root_pane"]["pane_id"]
                        && prev["herdr_namespace"] == ns
                        && !s(prev, "terminal_id").is_empty()
                        && prev["terminal_id"] == opened["root_pane"]["terminal_id"]),
                    "Открытый workspace не подтверждён прежним запуском"
                );
                let panes = c.herdr(
                    &[
                        "pane",
                        "list",
                        "--workspace",
                        s(&opened["workspace"], "workspace_id"),
                    ],
                    r["herdr_session"].as_str(),
                )?;
                ensure!(
                    panes["panes"]
                        .as_array()
                        .is_some_and(|panes| panes.len() == 1
                            && panes[0]["pane_id"] == opened["root_pane"]["pane_id"]
                            && panes[0]["agent"].is_null()),
                    "В существующем workspace есть другие панели или агент; нужна ручная сверка"
                );
            }
            r["workspace"] = opened["workspace"]["workspace_id"].clone();
            r["tab"] = opened["tab"]["tab_id"].clone();
            r["pane"] = opened["root_pane"]["pane_id"].clone();
            r["terminal_id"] = json!(terminal_identity(&opened["root_pane"])?);
            ensure!(
                ["workspace", "tab", "pane"]
                    .iter()
                    .all(|k| !s(&r, k).is_empty()),
                "Herdr не подтвердил layout worktree"
            );
            r["repository_workspace"] =
                json!({"repository":repo,"parent":parent,"path":first["path"],"namespace":ns});
            c.update(&mut r, &mut t)?;
            p.as_object_mut().unwrap().remove("layout_pending");
            c.save(&c.path("projects", s(&p, "id"))?, &p)?;
            layout = opened;
        } else {
            if !p["workspace"].is_null() && workspace.is_none() {
                old_workspace_idle(c, &p, &ns, Some(id))?;
            }
            r["layout_intent"] = json!({"kind":if workspace.is_some(){"tab"}else{"workspace"},"old_workspace":p["workspace"]});
            p["layout_pending"] = json!(id);
            c.save(&c.path("projects", s(&p, "id"))?, &p)?;
            c.update(&mut r, &mut t)?;
            layout = if let Some(workspace) = workspace {
                r["workspace"] = workspace["workspace_id"].clone();
                c.update(&mut r, &mut t)?;
                c.herdr(
                    &[
                        "tab",
                        "create",
                        "--workspace",
                        s(&r, "workspace"),
                        "--cwd",
                        &cwd.to_string_lossy(),
                        "--label",
                        s(&t, "id"),
                        "--no-focus",
                    ],
                    r["herdr_session"].as_str(),
                )?
            } else {
                let layout = c.herdr(
                    &[
                        "workspace",
                        "create",
                        "--cwd",
                        &cwd.to_string_lossy(),
                        "--label",
                        s(&p, "name"),
                        "--no-focus",
                    ],
                    r["herdr_session"].as_str(),
                )?;
                r["workspace"] = layout["workspace"]["workspace_id"].clone();
                if !p["workspace"].is_null() {
                    r["workspace_recovery"] = json!({"old":p["workspace"],"new":r["workspace"],"reason":"workspace_not_found"});
                }
                layout
            };
            r["tab"] = layout["tab"]["tab_id"].clone();
            r["pane"] = layout["root_pane"]["pane_id"].clone();
            r["terminal_id"] = json!(terminal_identity(&layout["root_pane"])?);
            ensure!(
                ["workspace", "tab", "pane"]
                    .iter()
                    .all(|k| !s(&r, k).is_empty()),
                "Herdr не подтвердил созданный layout"
            );
            p["workspace"] = r["workspace"].clone();
            p["workspace_namespace"] = ns;
            c.update(&mut r, &mut t)?;
            p.as_object_mut().unwrap().remove("layout_pending");
            c.save(&c.path("projects", s(&p, "id"))?, &p)?;
        }
    }
    if layout.get("workspace").is_some() {
        c.herdr(
            &["tab", "rename", s(&r, "tab"), s(&t, "id")],
            r["herdr_session"].as_str(),
        )?;
    }
    let assignment = c.run_file(id)?.with_file_name("assignment.md");
    store::atomic(&assignment, assignment_text(c, &r, &t)?.as_bytes())?;
    wait_new_shell(c, &r)?;
    let argv = external::start_args(c, &mut r, &t, &cwd, &assignment);
    {
        let _lock = c.lock()?;
        let requested = r["requested_agent_session_id"].clone();
        t = c.task(s(&r, "task"))?;
        r = c.current(&t, id)?;
        ensure!(
            r["status"] == "launching",
            "Подготовка остановлена: {}",
            s(&r, "status")
        );
        r["agent_start_intent"] = json!(true);
        r["cwd"] = json!(cwd);
        r["launch_argv"] = json!(argv);
        if !requested.is_null() {
            r["requested_agent_session_id"] = requested;
        }
        c.update(&mut r, &mut t)?;
    }
    if let Err(error) = c.herdr_timeout(
        &argv.iter().map(String::as_str).collect::<Vec<_>>(),
        r["herdr_session"].as_str(),
        Duration::from_millis(
            c.settings["agent_start_timeout_ms"]
                .as_u64()
                .unwrap()
                .saturating_add(30000),
        ),
    ) {
        let mut state = "unknown";
        for attempt in 0..3 {
            if attempt > 0 {
                std::thread::sleep(Duration::from_millis(250));
            }
            state = agent_state(c, &r).unwrap_or("unknown");
            if state == "confirmed" {
                break;
            }
        }
        let _lock = c.lock()?;
        t = c.task(s(&r, "task"))?;
        let mut fresh = c.current(&t, id)?;
        fresh["startup_error"] = json!(error.to_string());
        let reported = fresh["worker_start_confirmed"] == true
            || ["running", "blocked", "review"].contains(&s(&fresh, "status"))
            || !s(&fresh, "progress").is_empty();
        if state != "confirmed" {
            if reported {
                return save_worker_start(c, &mut fresh, &mut t);
            }
            if state == "absent" {
                c.update(&mut fresh, &mut t)?;
                return Err(error);
            }
            fresh["startup_confirmation_pending"] = json!(true);
            c.update(&mut fresh, &mut t)?;
            return Ok(json!({"run":id,"status":"launching"}));
        }
        c.update(&mut fresh, &mut t)?;
    }
    capture_session(c, &mut r);
    {
        let _lock = c.lock()?;
        let mut fresh = c.read(&c.run_file(id)?)?;
        t = c.task(s(&r, "task"))?;
        c.current(&t, id)?;
        if !r["agent_session"].is_null() {
            fresh["agent_session"] = r["agent_session"].clone();
        }
        confirm_agent_start(&mut fresh);
        if fresh["status"] == "launching" {
            fresh["status"] = json!("running");
        }
        c.update(&mut fresh, &mut t)?;
        r = fresh;
    }
    Ok(json!({"run":id,"status":r["status"]}))
}
fn quote(s: &str) -> String {
    if !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
    {
        s.into()
    } else {
        format!("'{}'", s.replace('\'', "'\"'\"'"))
    }
}
pub fn entry_command(c: &Context) -> String {
    let mut args = vec![
        std::env::current_exe()
            .unwrap()
            .to_string_lossy()
            .to_string(),
        "--state-root".into(),
        c.root.to_string_lossy().to_string(),
        "--bindings-root".into(),
        c.bindings.to_string_lossy().to_string(),
        "--program-root".into(),
        c.program.to_string_lossy().to_string(),
    ];
    if let Some(p) = &c.config {
        args.extend(["--config".into(), p.to_string_lossy().into()]);
    }
    args.iter().map(|s| quote(s)).collect::<Vec<_>>().join(" ")
}
pub fn assignment_text(c: &Context, r: &Value, t: &Value) -> Result<String> {
    let dir = c.run_file(s(r, "id"))?.parent().unwrap().to_path_buf();
    let previous = if let Some(id) = r["previous_run"].as_str() {
        let old_dir = c.run_file(id)?.parent().unwrap().to_path_buf();
        let review = old_dir.join("agent-review.json");
        let prepared = review.exists()
            && c.read(&review)?["attempts"]
                .as_array()
                .and_then(|v| v.last())
                .is_some_and(|a| {
                    !s(a, "feedback_message").is_empty()
                        && ["changes_requested", "failed"].contains(&s(a, "status"))
                });
        let feedback = if prepared {
            format!(
                " При продолжении прочитай последнюю попытку в {} и выполни её feedback_message.",
                review.display()
            )
        } else {
            String::new()
        };
        format!(
            "{}\nСначала checkpoint.md, затем state.json, questions.json, progress.md, result.md при наличии. Сверь решения с планом.{}",
            old_dir.display(),
            feedback
        )
    } else {
        "нет".into()
    };
    let mut context = String::new();
    for (field, label) in [
        ("request", "Исходный запрос или ссылка"),
        ("assumptions", "Допущения"),
        ("expected_result", "Ожидаемый результат"),
    ] {
        if let Some(value) = t[field].as_str() {
            context.push_str(&format!("\n\n{label}\n"));
            for line in value.lines() {
                context.push_str(&format!("\n> {line}"));
            }
        }
    }
    let plan = if r["initial_plan"].is_object() {
        "Прочитай рабочий план. В чате покажи только изменения. Сохрани исходный снимок plan.initial.md без правок."
    } else {
        "При отсутствии плана составь, покажи и сохрани его по worker.md."
    };
    let scope = match t["code"].as_bool() {
        Some(true) if r["worktrees"].as_array().is_some_and(|w| !w.is_empty()) => {
            "Правки только в указанных деревьях."
        }
        Some(false) => "Без правок репозитория. До правок запроси worktree.",
        _ => "Сверь область и worktree по полным правилам до правок.",
    };
    let review = match t["agent_review_policy"].as_str() {
        Some("auto") => {
            "До finish — комплект и передача по agent-review.md, затем сразу независимый subagent."
        }
        Some("off") => "Не запускай ревью. При обязательном preapply обратись к пользователю.",
        Some("manual") | None => "Сверь комплект до finish. Ревью ведёт управляющий по поручению.",
        _ => "Сверь полные правила agent-review.md и политику до сдачи.",
    };
    let project = store::ident(s(t, "project"))?;
    Ok(format!(
        "# Задача {}: {}\n\nЦель: {}\n\nКритерии готовности: {}{context}\n\nСостояние панели: {}\nРесурсы программы: {}\nЗапуск: {}\nАдаптер: {}\nПрофиль: {}.\nМодель: {}; reasoning effort: {}.\nПроект: {} ({})\nРабочие деревья: {}. {scope}\nЗавершение Git: {}\nПриёмка: {}.\nПолитика агентского ревью: {}. {review}\n\nДо работы прочитай {}. Память при необходимости: memory-list --project {project} --query 'тема' --limit 10 (включает shared).\nПлан: {}. {plan}\nПредыдущий запуск: {}.\nАртефакты и checkpoint текущего запуска сохраняй в {}.\nСборки и тесты запускай командой панели с temp-exec --run {} -- КОМАНДА. Для временной распаковки добавь --scratch до --. В runs и reviews сохраняй только постоянные результаты.\n\nКоманда панели (из любого cwd): {}\n",
        s(t, "id"),
        s(t, "title"),
        s(t, "goal"),
        s(t, "acceptance"),
        c.root.display(),
        c.program.display(),
        s(r, "id"),
        s(r, "adapter"),
        r["profile"].as_str().unwrap_or("legacy"),
        s(r, "model"),
        s(r, "reasoning_effort"),
        s(t, "project"),
        c.path("projects", s(t, "project"))?.display(),
        r["worktrees"],
        s(t, "git_mode"),
        s(t, "reviewer"),
        t["agent_review_policy"].as_str().unwrap_or("manual"),
        c.program.join("docs/worker.md").display(),
        dir.join("plan.md").display(),
        previous,
        dir.display(),
        s(r, "id"),
        entry_command(c)
    ))
}
pub fn plan(c: &Context, a: &Value) -> Result<Value> {
    let t = c.task(s(a, "id"))?;
    let dir = if let Some(run) = t["active_run"].as_str() {
        c.run_file(run)?.parent().unwrap().to_path_buf()
    } else {
        c.root.join("tasks").join(s(&t, "id"))
    };
    let file = if let Some(file) = a["file"].as_str() {
        let f = location(file)?;
        ensure!(f.is_file(), "Не найден файл плана");
        f
    } else if dir.join("plan.md").is_file() {
        dir.join("plan.md")
    } else {
        let mut content = format!(
            "# {}: {}\n\nСтатус: {}\n\nОтдельный plan.md пока не сохранён. Ниже цель, критерии и checkpoint задачи.\n\n## Цель\n\n{}\n\n## Критерии готовности\n\n{}\n",
            s(&t, "id"),
            s(&t, "title"),
            s(&t, "status"),
            s(&t, "goal"),
            s(&t, "acceptance")
        );
        if dir.join("questions.json").is_file() {
            let q = c.read(&dir.join("questions.json"))?;
            content.push_str(&format!(
                "\n## Checkpoint\n\n{}\n\n## Вопросы\n\n{}\n",
                s(&q, "checkpoint"),
                s(&q, "question")
            ));
            if !q["answer"].is_null() {
                content.push_str(&format!("\n## Ответ\n\n{}\n", s(&q, "answer")));
            }
        }
        let f = dir.join("plan-view.md");
        store::atomic(&f, content.as_bytes())?;
        f
    };
    let record = t["active_run"]
        .as_str()
        .map(|run| c.read(&c.run_file(run)?))
        .transpose()?;
    if hc::enabled(record.as_ref().unwrap_or(&c.settings)) && a["pane"].is_null() {
        return Ok(json!({"task":t["id"],"file":file,"text":fs::read_to_string(&file)?}));
    }
    let target = a["pane"]
        .as_str()
        .map(str::to_owned)
        .or_else(|| {
            std::env::var("HERDR_PANE_ID")
                .ok()
                .filter(|v| !v.is_empty())
        })
        .ok_or_else(|| {
            anyhow!("Для просмотра вне herdr укажите --herdr-session NAME и --pane ID нужного таба")
        })?;
    c.herdr(&["pane", "get", &target], None)?;
    let pager = crate::shipping::which("less")
        .or_else(|| crate::shipping::which("more"))
        .ok_or_else(|| anyhow!("Для просмотра установите less или more"))?;
    let layout = c.herdr(
        &[
            "pane",
            "split",
            "--pane",
            &target,
            "--direction",
            "right",
            "--cwd",
            &c.root.to_string_lossy(),
            "--no-focus",
        ],
        None,
    )?;
    let pane = s(&layout["pane"], "pane_id");
    ensure!(!pane.is_empty(), "Нет pane_id");
    let view = json!({"task":t["id"],"pane":pane,"parent_pane":target,"file":file,"herdr_session":c.session,"created_at":now()});
    c.save(
        &c.root.join("views").join(s(&t, "id")).join("state.json"),
        &view,
    )?;
    c.herdr(
        &["pane", "rename", pane, &format!("План: {}", s(&t, "id"))],
        None,
    )?;
    c.herdr(
        &[
            "pane",
            "run",
            pane,
            &format!(
                "{} -- {}",
                quote(&pager.to_string_lossy()),
                quote(&file.to_string_lossy())
            ),
        ],
        None,
    )?;
    Ok(view)
}
fn saved_tab(c: &Context, r: &Value) -> Result<Option<Value>> {
    c.check_namespace(r)?;
    match c.herdr(&["tab", "get", s(r, "tab")], r["herdr_session"].as_str()) {
        Ok(v) => Ok(Some(v["tab"].clone())),
        Err(e) if ["tab_not_found", "workspace_not_found"].contains(&error_code(&e).as_str()) => {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

fn unregistered_reviewer_identity(c: &Context, r: &Value, p: &Value) -> Result<Value> {
    let id = s(p, "pane_id");
    let agent = match c.herdr(&["agent", "get", id], r["herdr_session"].as_str()) {
        Ok(v) => {
            let agent = &v["agent"];
            ensure!(
                !s(agent, "name").is_empty()
                    && agent["pane_id"] == p["pane_id"]
                    && agent["tab_id"] == r["tab"]
                    && agent["terminal_id"] == p["terminal_id"]
                    && !s(&agent["agent_session"], "value").is_empty(),
                "Агент в панели ревьюера не подтверждён; чужая работа сохранена"
            );
            json!({"name":agent["name"],"pane_id":agent["pane_id"],"tab_id":agent["tab_id"],"terminal_id":agent["terminal_id"],"agent_session":agent["agent_session"]})
        }
        Err(e) if error_code(&e) == "agent_not_found" => Value::Null,
        Err(e) => return Err(e),
    };
    ensure!(
        ["reviewer", "reviewr"].contains(&s(&agent, "name"))
            || ["reviewer", "reviewr"].contains(&s(p, "label")),
        "В табе есть чужая или неподтверждённая панель; нужна сверка"
    );
    Ok(
        json!({"pane":id,"tab":r["tab"],"label":p["label"],"terminal_id":p["terminal_id"],"agent":agent,"foreground":crate::review::process_identity(c, r, id, agent.is_null())?}),
    )
}

// Persist the identity before closing, so a retry cannot adopt a replacement.
fn close_unregistered_reviewers(c: &Context, r: &Value, members: &[&Value]) -> Result<()> {
    let file = c
        .run_file(s(r, "id"))?
        .with_file_name("reviewer-pane-cleanup.json");
    if members.iter().all(|p| p["pane_id"] == r["pane"]) && !file.exists() {
        return Ok(());
    }
    ensure!(
        !r["herdr_namespace"].is_null(),
        "Namespace запуска не подтверждён"
    );
    let mut saved = if file.exists() {
        c.read(&file)?
    } else {
        json!({"panes": []})
    };
    let entries = saved["panes"]
        .as_array()
        .ok_or_else(|| anyhow!("Повреждена запись cleanup ревьюеров"))?;
    let mut discovered = Vec::new();
    for p in members.iter().filter(|p| p["pane_id"] != r["pane"]) {
        let id = s(p, "pane_id");
        ensure!(
            !id.is_empty() && !s(p, "terminal_id").is_empty(),
            "Неизвестна идентичность дополнительной панели"
        );
        ensure!(
            std::env::var("HERDR_PANE_ID").ok().as_deref() != Some(id),
            "Нельзя закрыть текущую панель управляющего"
        );
        for other in c.runs()? {
            ensure!(
                other["id"] == r["id"]
                    || other["herdr_namespace"] != r["herdr_namespace"]
                    || other["pane"] != p["pane_id"]
                    || ["done", "cancelled"].contains(&s(&other, "status")),
                "Панель используется другим запуском"
            );
        }
        let identity = unregistered_reviewer_identity(c, r, p)?;
        if let Some(old) = entries.iter().find(|e| e["pane"] == id) {
            ensure!(
                old == &identity,
                "Панель ревьюера изменилась; чужая работа сохранена"
            );
        }
        discovered.push(identity);
    }
    for p in members.iter().filter(|p| p["pane_id"] != r["pane"]) {
        let id = s(p, "pane_id");
        let identity = unregistered_reviewer_identity(c, r, p)?;
        ensure!(
            discovered.iter().any(|item| item == &identity),
            "Панель ревьюера изменилась; чужая работа сохранена"
        );
        if let Some(old) = saved["panes"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["pane"] == id)
        {
            ensure!(
                old == &identity,
                "Панель ревьюера изменилась; чужая работа сохранена"
            );
        } else {
            saved["panes"]
                .as_array_mut()
                .unwrap()
                .push(identity.clone());
            c.save(&file, &saved)?;
        }
        let current = c.herdr(
            &["pane", "list", "--workspace", s(r, "workspace")],
            r["herdr_session"].as_str(),
        )?;
        ensure!(
            current["panes"]
                .as_array()
                .is_some_and(|ps| ps.iter().any(|x| x["pane_id"] == id
                    && x["terminal_id"] == identity["terminal_id"]
                    && x["label"] == identity["label"]
                    && x["tab_id"] == r["tab"])),
            "Панель ревьюера исчезла или изменилась; повторите complete"
        );
        ensure!(
            unregistered_reviewer_identity(c, r, p)? == identity,
            "Агент ревьюера изменился; чужая работа сохранена"
        );
        c.herdr(&["pane", "close", id], r["herdr_session"].as_str())?;
        let all = c.herdr(&["pane", "list"], r["herdr_session"].as_str())?;
        ensure!(
            all["panes"].as_array().is_some_and(|ps| ps
                .iter()
                .all(|x| x["terminal_id"] != identity["terminal_id"])),
            "Закрытие ревьюера не подтверждено"
        );
    }
    // A disappeared pane must not have moved to another tab or workspace.
    if !saved["panes"].as_array().unwrap().is_empty() {
        let all = c.herdr(&["pane", "list"], r["herdr_session"].as_str())?;
        ensure!(
            all["panes"].as_array().is_some_and(|ps| saved["panes"]
                .as_array()
                .unwrap()
                .iter()
                .all(|e| ps.iter().all(|p| p["terminal_id"] != e["terminal_id"]))),
            "Терминал ревьюера ещё существует или перемещён"
        );
    }
    Ok(())
}

// Only linked worktree workspaces belong to a run. Ordinary project and
// repository-parent workspaces outlive tasks, even if a run claims their ID.
fn workspace_cleanup_scope(c: &Context, r: &Value) -> Result<&'static str> {
    let owned = &r["repository_workspace"];
    if owned.is_null() {
        return Ok("preserved_project");
    }
    ensure!(
        !r["herdr_namespace"].is_null()
            && owned["namespace"] == r["herdr_namespace"]
            && owned["path"].is_string()
            && owned["path"] != owned["repository"]
            && owned["path"] == r["worktrees"][0]["path"]
            && owned["repository"] == r["worktrees"][0]["repository"],
        "Не подтверждена принадлежность временного workspace запуску"
    );
    for project in c.rows("projects")? {
        if project["workspace"] == r["workspace"]
            && (project["workspace_namespace"].is_null()
                || project["workspace_namespace"] == r["herdr_namespace"])
        {
            return Ok("preserved_project");
        }
        if project["repository_workspaces"]
            .as_array()
            .into_iter()
            .flatten()
            .any(|p| p["workspace"] == r["workspace"] && p["namespace"] == r["herdr_namespace"])
        {
            return Ok("preserved_project");
        }
    }
    ensure!(
        owned["parent"] != r["workspace"],
        "Вместо временного workspace сохранён родительский"
    );
    for run in c.runs()? {
        if run["id"] != r["id"]
            && run["workspace"] == r["workspace"]
            && run["herdr_namespace"] == r["herdr_namespace"]
            && !["done", "cancelled"].contains(&s(&run, "status"))
            && !(run["task"] == r["task"] && run["status"] == "interrupted")
        {
            return Ok("preserved_other_run");
        }
    }
    Ok("owned")
}

fn workspace_panes(c: &Context, r: &Value) -> Result<Option<Vec<Value>>> {
    c.check_namespace(r)?;
    let live = match c.herdr(
        &["workspace", "get", s(r, "workspace")],
        r["herdr_session"].as_str(),
    ) {
        Ok(v) => v,
        Err(e) if error_code(&e) == "workspace_not_found" => return Ok(None),
        Err(e) => return Err(e),
    };
    ensure!(
        live["workspace"]["workspace_id"] == r["workspace"]
            && live["workspace"]["worktree"]["checkout_path"] == r["repository_workspace"]["path"],
        "Workspace больше не относится к worktree запуска"
    );
    let listed = c.herdr(
        &["pane", "list", "--workspace", s(r, "workspace")],
        r["herdr_session"].as_str(),
    )?;
    let panes = listed["panes"]
        .as_array()
        .ok_or_else(|| anyhow!("Некорректный список panes"))?;
    ensure!(
        !s(r, "terminal_id").is_empty(),
        "При создании layout не сохранён terminal_id; нужна явная сверка"
    );
    for pane in panes.iter().filter(|p| p["pane_id"] == r["pane"]) {
        require_terminal(r, pane)?;
    }
    Ok(Some(panes.clone()))
}

fn cleanup_workspace(c: &Context, r: &Value) -> Result<&'static str> {
    let scope = workspace_cleanup_scope(c, r)?;
    if scope != "owned" {
        return Ok(scope);
    }
    let Some(panes) = workspace_panes(c, r)? else {
        return Ok("closed");
    };
    if !panes
        .iter()
        .all(|p| p["pane_id"] == r["pane"] && p["tab_id"] == r["tab"])
    {
        return Ok("preserved_foreign_panes");
    }
    ensure!(
        panes.is_empty()
            || (r["cleanup"]["terminal_id"].is_string()
                && panes
                    .iter()
                    .all(|p| p["terminal_id"] == r["cleanup"]["terminal_id"])),
        "Терминал workspace сменился или его принадлежность неизвестна; нужна сверка"
    );
    // Close the workspace directly: closing its last tab can create a fresh
    // default shell, whose ownership a retry could no longer establish.
    c.herdr(
        &["workspace", "close", s(r, "workspace")],
        r["herdr_session"].as_str(),
    )?;
    match c.herdr(
        &["workspace", "get", s(r, "workspace")],
        r["herdr_session"].as_str(),
    ) {
        Err(e) if error_code(&e) == "workspace_not_found" => Ok("closed"),
        Err(e) => Err(e),
        Ok(_) => bail!("herdr не подтвердил закрытие workspace"),
    }
}
fn request_file(c: &Context, r: &Value) -> Result<PathBuf> {
    Ok(c.run_file(s(r, "id"))?
        .with_file_name("completion-request.json"))
}
fn queue_completion(c: &Context, a: &Value, r: &Value) -> Result<Value> {
    if a["status"] == "done" {
        git::require_removal_allowed(c, r)?;
    }
    let file = request_file(c, r)?;
    let token = uuid::Uuid::new_v4().simple().to_string();
    let mut request = json!({"token":token,"run":r["id"],"task":a["id"],"status":"pending","requested_at":now(),"by":a["by"],"note":a["note"],"target_status":a["status"],"commit_message":a["commit_message"]});
    c.save(&file, &request)?;
    let mut cmd = c.child();
    cmd.arg("_complete-request")
        .arg(s(r, "id"))
        .arg(&token)
        .current_dir(&c.root);
    for k in [
        "HERDR_PANE_ID",
        "HERDR_TAB_ID",
        "HERDR_WORKSPACE_ID",
        "HC_TERMINAL_ID",
    ] {
        cmd.env_remove(k);
    }
    match external::detach(&mut cmd, &file.with_extension("log")) {
        Ok(child) => {
            request["pid"] = json!(child);
            request["identity"] = json!(external::identity(child as i64));
            c.save(&file, &request)?;
        }
        Err(e) => {
            request["status"] = json!("failed");
            request["error"] = json!(e.to_string());
            request["finished_at"] = json!(now());
            c.save(&file, &request)?;
            return Err(e);
        }
    }
    Ok(
        json!({"task":a["id"],"run":r["id"],"status":"completion_requested","request":file,"next":"Итог сохранится в completion-request.json и state.json; при сбое повторите complete"}),
    )
}
pub fn complete_request(c: &Context, a: &Value) -> Result<Value> {
    let r = c.read(&c.run_file(s(a, "run"))?)?;
    let file = request_file(c, &r)?;
    let mut request = c.read(&file)?;
    ensure!(
        request["token"] == a["token"] && request["status"] == "pending",
        "Запрос завершения заменён или уже обработан"
    );
    request["status"] = json!("running");
    request["started_at"] = json!(now());
    c.save(&file, &request)?;
    let args = json!({"id":r["task"],"status":request["target_status"],"by":request["by"],"note":request["note"],"commit_message":request["commit_message"]});
    let result = (|| {
        c.current(&c.task(s(&r, "task"))?, s(a, "run"))?;
        complete_locked(c, &args)
    })();
    if let Err(e) = crate::completion_notice::outcome(c, &r, &args, &result) {
        eprintln!("Не удалось зарегистрировать исход закрытия: {e:#}");
        request["notification_error"] = json!(e.to_string());
    }
    match result {
        Ok(v) if !failure(&v) => request["status"] = json!("completed"),
        Ok(_) => {
            request["status"] = json!("failed");
            request["error"] = json!(
                "Завершение не выполнено; проверьте git_completion, cleanup и temporary_cleanup в state.json"
            );
        }
        Err(e) => {
            request["status"] = json!("failed");
            request["error"] = json!(e.to_string());
        }
    }
    request["finished_at"] = json!(now());
    c.save(&file, &request)?;
    Ok(request)
}
pub fn failure(v: &Value) -> bool {
    !v["error"].is_null()
        || v["action"] == "error"
        || v["action"] == "close_reviewers"
        || v["cleanup"]["status"] == "failed"
        || v["cleanup"]["desktop_layout_error"].is_string()
        || v["temporary_cleanup"]["status"] == "failed"
        || (v["status"] != "cancelled"
            && (v["git_completion"]["status"] == "failed"
                || v["worktree_cleanup"]["status"] == "failed"))
        || v.as_array().is_some_and(|a| a.iter().any(failure))
}
pub fn complete(c: &Context, a: &Value) -> Result<Value> {
    let t = c.task(s(a, "id"))?;
    let r = t["active_run"]
        .as_str()
        .map(|run| c.current(&t, run))
        .transpose()?;
    if let Some(r) = &r {
        let file = request_file(c, r)?;
        if file.exists() {
            let mut req = c.read(&file)?;
            if ["pending", "running"].contains(&s(&req, "status")) {
                if external::request_state(&req) != external::ProcessState::Absent {
                    ensure!(
                        a["status"] == req["target_status"] && a["by"] == req["by"],
                        "Уже выполняется другой запрос завершения"
                    );
                    return Ok(
                        json!({"task":a["id"],"status":"completion_requested","request":file}),
                    );
                }
                req["status"] = json!("interrupted");
                req["finished_at"] = json!(now());
                req["error"] =
                    json!("Процесс завершения исчез; повторный complete восстанавливает операцию");
                c.save(&file, &req)?;
            }
        }
    }
    let result = complete_locked(c, a);
    if let Some(r) = &r
        && let Err(e) = crate::completion_notice::outcome(c, r, a, &result)
    {
        eprintln!("Не удалось зарегистрировать исход закрытия: {e:#}");
    }
    if let Err(e) = &result
        && let Some(r) = &r
        && std::env::var("HERDR_PANE_ID").ok().as_deref() == r["pane"].as_str()
        && r["pane"].is_string()
    {
        let file = request_file(c, r)?;
        let previous = if file.exists() {
            c.read(&file)?
        } else {
            Value::Null
        };
        if r["worktree_cleanup"]["keep"] != true
            && previous["keep_worktree"] != true
            && !["pending", "running"].contains(&s(&previous, "status"))
            && let Err(save_error) = c.save(&file,&json!({"token":uuid::Uuid::new_v4().simple().to_string(),"run":r["id"],"task":a["id"],"status":"failed","target_status":a["status"],"by":a["by"],"note":a["note"],"commit_message":a["commit_message"],"requested_at":now(),"finished_at":now(),"error":e.to_string()})) {
                eprintln!("Не удалось сохранить ошибку закрытия: {save_error:#}");
        }
    }
    result
}
fn complete_locked(c: &Context, a: &Value) -> Result<Value> {
    let mut t = c.task(s(a, "id"))?;
    let mut r = t["active_run"]
        .as_str()
        .map(|run| c.current(&t, run))
        .transpose()?;
    let status = s(a, "status");
    ensure!(
        !["done", "cancelled"].contains(&s(&t, "status")) || t["status"] == status,
        "Задача уже завершена с другим статусом"
    );
    if status == "done" {
        ensure!(
            ["review", "done"].contains(&s(&t, "status")),
            "Сначала нужен результат в review; для отмены используйте --status cancelled"
        );
        ensure!(
            t["reviewer"] == a["by"],
            "Принимает назначенный reviewer: {}",
            s(&t, "reviewer")
        );
    }
    if let Some(r) = &r
        && !hc::enabled(r)
        && let (Some(saved), Some(selected)) = (r["herdr_session"].as_str(), c.session.as_deref())
    {
        ensure!(
            saved == selected,
            "Используйте сохранённую сессию запуска: {saved}"
        );
    }
    let pending_reviewers = crate::review::cleanup_reviewers(c, &t)?;
    if !pending_reviewers.is_empty() {
        return Ok(
            json!({"task":t["id"], "status":t["status"], "action":"close_reviewers", "reviewers":pending_reviewers, "next":"Проверьте принадлежность, закройте принадлежащих задаче subagent инструментом ведущего агента, сохраните подтверждение через review-release и повторите complete"}),
        );
    }
    // A confirmed cleanup is final. Herdr can reuse IDs after a restart;
    // probing or closing those IDs again could affect unrelated user work.
    if t["status"] == status
        && let Some(r) = &mut r
        && r["status"] == status
        && ["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
    {
        if hc::retry_desktop_cleanup(c, r) {
            c.update(r, &mut t)?;
        }
        return completion_result(c, &mut t, r.clone());
    }
    let mut tab = None;
    let terminal_id = r
        .as_ref()
        .map(|r| r["terminal_id"].clone())
        .unwrap_or(Value::Null);
    if let Some(r) = &r {
        ensure!(
            r["status"] != "launching" || !launcher_may_be_alive(r),
            "Подготовитель ещё работает; завершение повторите после подготовки запуска"
        );
        if !hc::enabled(r)
            && let (Some(saved), Some(selected)) =
                (r["herdr_session"].as_str(), c.session.as_deref())
        {
            ensure!(
                saved == selected,
                "Используйте сохранённую сессию запуска: {saved}"
            );
        }
        for other in c.runs()? {
            ensure!(
                r["tab"].is_null()
                    || other["id"] == r["id"]
                    || other["tab"] != r["tab"]
                    || other["workspace"] != r["workspace"]
                    || other["herdr_namespace"] != r["herdr_namespace"]
                    || ["done", "cancelled"].contains(&s(&other, "status"))
                    || (other["task"] == r["task"] && other["status"] == "interrupted"),
                "Таб используется другим незавершённым запуском: {}",
                s(&other, "id")
            );
        }
        if hc::enabled(r) {
            ensure!(
                !launcher_may_be_alive(r),
                "Подготовитель hc ещё выполняется"
            );
            let live = hc::closing_terminal(c, r)?;
            if live.as_ref().is_some_and(|v| {
                v["address"].as_str() == std::env::var("HC_TERMINAL_ID").ok().as_deref()
            }) {
                return queue_completion(c, a, r);
            }
        } else if !r["tab"].is_null() {
            tab = saved_tab(c, r)?;
            if let Some(tab) = &tab {
                if !r["repository_workspace"].is_null() {
                    let live = c.herdr(
                        &["workspace", "get", s(r, "workspace")],
                        r["herdr_session"].as_str(),
                    )?;
                    ensure!(
                        live["workspace"]["worktree"]["checkout_path"]
                            == r["repository_workspace"]["path"],
                        "Workspace больше не относится к worktree запуска"
                    );
                }
                ensure!(
                    tab["workspace_id"] == r["workspace"] && tab["tab_id"] == r["tab"],
                    "Таб не принадлежит сохранённому workspace"
                );
                let panes = c.herdr(
                    &["pane", "list", "--workspace", s(r, "workspace")],
                    r["herdr_session"].as_str(),
                )?;
                let members = panes["panes"]
                    .as_array()
                    .ok_or_else(|| anyhow!("Некорректный список panes"))?
                    .iter()
                    .filter(|p| p["tab_id"] == r["tab"])
                    .collect::<Vec<_>>();
                ensure!(
                    members.iter().any(|p| p["pane_id"] == r["pane"]),
                    "Сохранённая панель исполнителя отсутствует в табе; проверьте его вручную"
                );
                require_terminal(
                    r,
                    members.iter().find(|p| p["pane_id"] == r["pane"]).unwrap(),
                )?;
                if let Ok(caller) = std::env::var("HERDR_PANE_ID")
                    && members.iter().any(|p| p["pane_id"] == caller)
                {
                    ensure!(
                        r["pane"] == caller,
                        "Текущий агент находится в чужой панели закрываемого таба"
                    );
                    return queue_completion(c, a, r);
                }
                close_unregistered_reviewers(c, r, &members)?;
            } else {
                close_unregistered_reviewers(c, r, &[])?;
            }
        }
    }
    if status == "done"
        && let Some(r) = &r
    {
        ensure!(
            !active_recovery(r) || r["worktree_cleanup"].is_null(),
            "Публикация и удаление worktree имеют противоречивое состояние"
        );
    }
    if status == "done"
        && let Some(r) = &r
        && t["status"] == "review"
        && t["agent_review_policy"] == "auto"
        && !active_recovery(r)
        && (r["worktree_cleanup"].is_null()
            || r["worktree_cleanup"]["review_policy"] != t["agent_review_policy"])
    {
        crate::review::guard_publish(c, &t, r)?;
    }
    if status == "done"
        && let Some(r) = &r
        && r["worktree_cleanup"].is_null()
    {
        guard_recovered_candidate(c, &t, r)?;
    }

    if let Some(r) = &r
        && status == "done"
        && !r["worktree_cleanup"].is_null()
        && (t["agent_review_policy"] == "auto" || !r["accepted_review"].is_null())
    {
        if t["status"] == "done" {
            crate::review::verify_publication_binding(c, r)?;
        } else {
            crate::review::guard_acceptance(c, &t, r)?;
        }
    }
    if let Some(r) = &mut r
        && status == "done"
        && let Err(error) = git::complete_code(c, &mut t, r, a["commit_message"].as_str())
    {
        let mut result = json!({"task":t["id"],"status":t["status"],"next":"Код и таб сохранены; устраните причину и повторите complete"});
        result["error"] = json!(error.to_string());
        result["git_completion"] = r["git_completion"].clone();
        result["worktree_cleanup"] = r["worktree_cleanup"].clone();
        return Ok(result);
    }
    if t["status"] != status {
        if status == "done" {
            let r = r
                .as_mut()
                .ok_or_else(|| anyhow!("Нет запуска для приёмки"))?;
            core::accept(c, &mut t, r, s(a, "by"), s(a, "note"))?;
        } else {
            t["status"] = json!("cancelled");
            t["cancelled"] = json!({"note":a["note"],"at":now()});
            if let Some(r) = &mut r {
                r["status"] = json!("cancelled");
                git::cancel_cleanup(c, &mut t, r)?;
                c.update(r, &mut t)?;
            } else {
                t["updated_at"] = json!(now());
                c.save(&c.path("tasks", s(&t, "id"))?, &t)?;
            }
        }
    }
    let Some(r) = &mut r else {
        return Ok(json!({"task":t["id"],"status":t["status"],"cleanup":"no_run"}));
    };
    if let Err(error) = crate::run_temp::stop_task(c, &t) {
        r["temporary_cleanup"] = json!({
            "status":"failed",
            "error":format!("{error:#}"),
            "at":now(),
            "next":"Устраните причину и повторите complete",
        });
        c.update(r, &mut t)?;
        return Ok(completion_status(&t, r));
    }
    r["cleanup"] = json!({"tab":r["tab"],"pane":r["pane"],"terminal_id":terminal_id,"workspace":r["workspace"],"at":now(),"status":"pending"});
    c.update(r, &mut t)?;
    let cleanup = (|| {
        if hc::enabled(r) {
            return hc::close(c, r);
        }
        let workspace_status = cleanup_workspace(c, r)?;
        r["cleanup"]["workspace_status"] = json!(workspace_status);
        if workspace_status != "closed" && tab.is_some() {
            c.herdr(&["tab", "close", s(r, "tab")], r["herdr_session"].as_str())?;
            ensure!(
                saved_tab(c, r)?.is_none(),
                "herdr не подтвердил закрытие таба"
            );
        }
        Ok(())
    })();
    match cleanup {
        Ok(()) => {
            r["cleanup"]["status"] = json!(if r["tab"].is_null() {
                "no_tab"
            } else {
                "closed"
            })
        }
        Err(e) => {
            r["cleanup"]["status"] = json!("failed");
            r["cleanup"]["error"] = json!(e.to_string());
        }
    }
    c.update(r, &mut t)?;
    completion_result(c, &mut t, r.clone())
}

fn completion_result(c: &Context, t: &mut Value, mut r: Value) -> Result<Value> {
    if ["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
        && !["completed", "unsupported"].contains(&s(&r["temporary_cleanup"], "status"))
    {
        r["temporary_cleanup"] = crate::run_temp::cleanup_task(c, t)
            .unwrap_or_else(|e| json!({"status":"failed","error":format!("{e:#}"),"at":now()}));
        if r["temporary_cleanup"]["status"] == "failed" {
            r["temporary_cleanup"]["next"] =
                json!("Устраните причину в temporary_cleanup и повторите complete");
        }
        c.update(&mut r, t)?;
    }
    Ok(completion_status(t, &r))
}

fn completion_status(t: &Value, r: &Value) -> Value {
    json!({
        "task":t["id"],"run":r["id"],"status":t["status"],"cleanup":r["cleanup"],
        "git_completion":r["git_completion"],"worktree_cleanup":r["worktree_cleanup"],
        "temporary_cleanup":r["temporary_cleanup"],
    })
}

/// Publish only: no acceptance, reviewer cleanup, detached worker or tab closure.
pub fn publish(c: &Context, a: &Value) -> Result<Value> {
    let mut t = c.task(s(a, "id"))?;
    ensure!(t["status"] == "review", "Сначала нужен результат в review");
    ensure!(
        t["reviewer"] == a["by"],
        "Сохранение поручает назначенный reviewer"
    );
    let mut r = c.current(&t, s(&t, "active_run"))?;
    c.check_namespace(&r)?;
    if hc::enabled(&r) {
        hc::terminal(c, &r)?;
    } else if !r["tab"].is_null() && saved_tab(c, &r)?.is_some() {
        let panes = c.herdr(
            &["pane", "list", "--workspace", s(&r, "workspace")],
            r["herdr_session"].as_str(),
        )?;
        let pane = panes["panes"]
            .as_array()
            .and_then(|v| {
                v.iter()
                    .find(|p| p["pane_id"] == r["pane"] && p["tab_id"] == r["tab"])
            })
            .ok_or_else(|| anyhow!("Сохранённая панель отсутствует"))?;
        require_terminal(&r, pane)?;
    }
    if !active_recovery(&r) {
        crate::review::guard_publish(c, &t, &r)?;
    }
    guard_recovered_candidate(c, &t, &r)?;
    let before = crate::review::snapshot(c, &t, &r, None)?;
    ensure!(
        r["worktree_cleanup"].is_null(),
        "Удаление worktree уже началось; повторите complete"
    );
    git::publish_code(c, &mut t, &mut r, a["commit_message"].as_str())?;
    let after = crate::review::snapshot(c, &t, &r, None)?;
    if before["manifest"]["files"] == after["manifest"]["files"]
        && r["publication_review"]["id"].is_string()
        && r["publication_review"]["submission"] == r["result_revision"]
    {
        r["published_review_version"] = after["version"].clone();
        r["published_review"] = r["publication_review"].clone();
    } else {
        r.as_object_mut()
            .unwrap()
            .remove("published_review_version");
        r.as_object_mut().unwrap().remove("published_review");
    }
    c.update(&mut r, &mut t)?;
    Ok(
        json!({"task":t["id"],"run":r["id"],"status":t["status"],"git_completion":r["git_completion"]}),
    )
}

/// Reassign one failed, unpublished Git candidate; this never publishes code.
pub fn recover_publication(c: &Context, a: &Value) -> Result<Value> {
    let mut t = c.task(s(a, "id"))?;
    ensure!(
        t["status"] == "review" && t["reviewer"] == a["by"],
        "Требуется назначенный приёмщик и задача в review"
    );
    let mut r = c.current(&t, s(&t, "active_run"))?;
    ensure!(
        r["status"] == "review" && t["code"] == true,
        "Нужен кодовый результат в review"
    );
    let request = request_file(c, &r)?;
    if request.exists() {
        let pending = c.read(&request)?;
        ensure!(
            !["pending", "running"].contains(&s(&pending, "status")),
            "Исход фонового запроса завершения не подтверждён; нужна сверка"
        );
    }
    let frozen = crate::review::recovery_review(c, &t, &r, s(a, "review"))?;
    git::recover_candidate(c, &mut t, &mut r, a, &frozen)?;
    Ok(
        json!({"task":t["id"], "run":r["id"], "status":t["status"], "git_completion":r["git_completion"]}),
    )
}

fn active_recovery(r: &Value) -> bool {
    r["git_completion"]["status"] != "completed"
        && r["git_completion"]["recoveries"]
            .as_array()
            .is_some_and(|v| !v.is_empty())
}
fn guard_recovered_candidate(c: &Context, t: &Value, r: &Value) -> Result<()> {
    if !active_recovery(r) {
        return Ok(());
    }
    if let Some(last) = r["git_completion"]["recoveries"]
        .as_array()
        .and_then(|v| v.last())
    {
        ensure!(
            r["git_completion"]["attempts"]
                .as_array()
                .and_then(|v| v.last())
                .is_some_and(|v| v["status"] == "failed"),
            "Исход последней попытки не подтверждён; нужна сверка процесса Git"
        );
        for wt in r["worktrees"].as_array().into_iter().flatten() {
            git::validate_worktree(wt)?;
            git::validate_index_flags(Path::new(s(wt, "path")))?;
        }
        let frozen = crate::review::recovery_review_after_fast_forward(c, t, r, last)?;
        ensure!(
            frozen["version"] == last["version"],
            "Ревью восстановленного кандидата изменилось"
        );
    }
    Ok(())
}
