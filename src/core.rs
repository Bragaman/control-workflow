use crate::{
    args::{s, strings, subset},
    config::{Context, location},
    external, git, lifecycle, review,
    store::{self, key, now},
};
use anyhow::{Result, bail, ensure};
use serde_json::{Value, json};
use std::{fs, io::Write, path::Path};

// Shared, observational context; null means that the run did not record it.
pub fn run_context(r: &Value) -> Value {
    let confirmed = r["agent_start_completed"] == true
        || r["worker_start_confirmed"] == true
        || ["running", "blocked", "review", "done"].contains(&s(r, "status"));
    json!({
        "machine": r["herdr_namespace"]["machine"],
        "herdr_session": r["herdr_session"],
        "cwd": r["cwd"],
        "stage": r["status"],
        "last_action": r["progress"],
        "startup_error_kind": if r["startup_error"].is_null() { Value::Null } else if confirmed { json!("historical") } else { json!("current") },
        "current_startup_error": if confirmed { Value::Null } else { r["startup_error"].clone() },
        "historical_startup_error": if confirmed { r["startup_error"].clone() } else { Value::Null },
        "session_capture_status": if !r["agent_session"].is_null() { "captured" } else if r["capabilities"]["session_id_capture"] == true { "unconfirmed" } else { "unsupported" },
    })
}
pub fn profile(c: &Context, t: &Value) -> Result<Value> {
    profile_for_run(c, t, None)
}
pub fn profile_for_run(c: &Context, t: &Value, explicit: Option<&str>) -> Result<Value> {
    let title = crate::casefold::fold(s(t, "title"));
    let title = title.split("по результатам").next().unwrap_or(&title);
    let kind = t["task_kind"].as_str().unwrap_or_else(|| {
        if ["исслед", "эксперимент", "research", "experiment"]
            .iter()
            .any(|w| title.contains(w))
        {
            "research"
        } else if ["план", "архитектур", "planning", "design"]
            .iter()
            .any(|w| title.contains(w))
        {
            "planning"
        } else if ["рассуж", "анализ", "оценить", "reasoning", "analysis"]
            .iter()
            .any(|w| title.contains(w))
        {
            "reasoning"
        } else {
            "implementation"
        }
    });
    let complexity = t["complexity"].as_str().unwrap_or("normal");
    ensure!(
        ["implementation", "research", "reasoning", "planning"].contains(&kind)
            && ["normal", "complex"].contains(&complexity),
        "Неизвестный тип или сложность задачи"
    );
    crate::policy::resolve(c, t, kind, complexity, explicit)
}
pub fn extend(v: &mut Value, extra: Value) {
    v.as_object_mut()
        .unwrap()
        .extend(extra.as_object().unwrap().clone());
}
pub(crate) fn copy_task_context(from: &Value, to: &mut Value) {
    for key in ["request", "assumptions", "expected_result"] {
        if let Some(text) = from[key].as_str() {
            if text.trim().is_empty() {
                to.as_object_mut().unwrap().remove(key);
            } else {
                to[key] = json!(text);
            }
        }
    }
}
fn task_response(t: Value, compact: bool) -> Value {
    if !compact {
        return t;
    }
    let mut v = subset(
        &t,
        &[
            "id",
            "project",
            "title",
            "status",
            "code",
            "active_run",
            "task_kind",
            "complexity",
            "model",
            "reasoning_effort",
            "profile",
            "model_selection",
            "reviewer",
            "agent_review_policy",
            "git_mode",
        ],
    );
    v["details"] = json!(format!("show tasks {}", s(&t, "id")));
    v
}
fn result_state(report: &str) -> Option<String> {
    let (heading, body) = report.trim_start().split_once('\n')?;
    if heading.trim_end() != "## Состояние результата" {
        return None;
    }
    let section = body
        .lines()
        .take_while(|line| {
            let line = line.trim_start();
            let rest = line.trim_start_matches('#');
            let level = line.len() - rest.len();
            !(1..=6).contains(&level) || !rest.starts_with([' ', '\t'])
        })
        .collect::<Vec<_>>()
        .join("\n");
    (!section.trim().is_empty()).then(|| section.trim().to_owned())
}
pub(crate) fn result_summary(c: &Context, r: &Value) -> Result<Value> {
    let dir = c.run_file(s(r, "id"))?.parent().unwrap().to_path_buf();
    let task = c.task(s(r, "task"))?;
    let acceptance = if task["active_run"] == r["id"] {
        task["accepted"].clone()
    } else {
        Value::Null
    };
    let mut summary = json!({"development_result":null,"acceptance":acceptance,
        "git_publication":r["git_completion"],"worktree_cleanup":r["worktree_cleanup"],"deployment":"см. текущую сводку или отчёт; автоматически не определено",
        "checks":"см. текущую сводку или отчёт и свидетельства"});
    let result = dir.join("result.md");
    if result.is_file() {
        summary["development_result"] = json!(result);
        // A worker's statement at submission time, never authoritative review or Git state.
        if let Ok(contents) = fs::read_to_string(&result)
            && let Some(section) = result_state(&contents)
        {
            let mut chars = section.chars();
            summary["reported_at_submission"] =
                json!(chars.by_ref().take(4000).collect::<String>());
            summary["reported_at_submission_truncated"] = json!(chars.next().is_some());
        }
    }
    let report = dir.join("report.md");
    if report.is_file() {
        let contents = fs::read_to_string(&report)?;
        let section = contents
            .rfind("\n## ")
            .map(|i| &contents[i + 1..])
            .unwrap_or(&contents);
        let excerpt: String = section.chars().take(4000).collect();
        summary["report"] = json!(report);
        summary["latest_report_section"] = json!(excerpt);
        summary["latest_report_section_truncated"] = json!(section.chars().count() > 4000);
    }
    let current = dir.join("current-result.md");
    if current.is_file() {
        let contents = fs::read_to_string(&current)?;
        summary["current_result"] = json!(current);
        summary["current_result_text"] = json!(contents.chars().take(4000).collect::<String>());
        summary["current_result_truncated"] = json!(contents.chars().count() > 4000);
    }
    Ok(summary)
}

pub(crate) fn bounded(v: &Value) -> Value {
    v.as_str()
        .map(|s| {
            let text: String = s.chars().take(500).collect();
            if s.chars().count() > 500 {
                json!(format!("{text}…"))
            } else {
                json!(text)
            }
        })
        .unwrap_or(Value::Null)
}

/// A bounded observation of structured state. Reports remain available in the full run.
pub(crate) fn compact_summary(c: &Context, r: &Value) -> Result<Value> {
    let t = c.task(s(r, "task"))?;
    let current = t["active_run"] == r["id"];
    let status = s(r, "status");
    let cancelled = current && status == "cancelled" && t["status"] == "cancelled";
    let review = if !current && ["review", "done", "cancelled"].contains(&status) {
        json!({"status":"unknown","error":"Задача уже связана с другим запуском; актуальность прежнего ревью требует отдельной проверки"})
    } else if ["review", "done", "cancelled"].contains(&status) {
        review::compact_status(c, &t, r)
            .unwrap_or_else(|e| json!({"status":"unknown","error":bounded(&json!(e.to_string()))}))
    } else {
        json!({"status":"not_started"})
    };
    let acceptance = if !current {
        "unknown"
    } else if status == "done"
        && t["status"] == "done"
        && t["accepted"]["by"].is_string()
        && t["accepted"]["by"] == t["reviewer"]
    {
        "accepted"
    } else if status == "cancelled" {
        "cancelled"
    } else {
        "not_accepted"
    };
    let publication_recorded = if r["git_completion"].is_null() {
        "not_started"
    } else {
        r["git_completion"]["status"].as_str().unwrap_or("unknown")
    };
    let publication = if cancelled && publication_recorded == "failed" {
        "cancelled"
    } else {
        publication_recorded
    };
    let cleanup = if r["worktree_cleanup"].is_null() {
        "not_started"
    } else {
        r["worktree_cleanup"]["status"]
            .as_str()
            .unwrap_or("unknown")
    };
    let mut blockers = Vec::new();
    if status == "blocked" {
        let file = c.run_file(s(r, "id"))?.with_file_name("questions.json");
        let detail = match c.read(&file) {
            Ok(question) if question["question"].is_string() => bounded(&question["question"]),
            Ok(_) => json!("Текст вопроса отсутствует; проверьте questions.json"),
            Err(e) => bounded(&json!(format!("Вопрос недоступен: {e}"))),
        };
        blockers.push(json!({"source":"questions.json","status":"blocked","detail":detail}));
    }
    let startup = run_context(r);
    if !startup["current_startup_error"].is_null() {
        blockers.push(json!({"source":"startup_error","status":"failed","detail":bounded(&startup["current_startup_error"])}));
    }
    if status == "launching" && r["launcher_status"] == "unknown" {
        blockers.push(json!({"source":"launcher_status","status":"unknown","detail":"Видимость подготовителя неизвестна; исполнитель отдельно не подтверждён"}));
    }
    if ["launch_failed", "interrupted"].contains(&status) {
        blockers.push(json!({"source":"state.json","status":status,"detail":bounded(&r["error"])}));
    }
    if !r["error"].is_null() && !["launch_failed", "interrupted"].contains(&status) {
        blockers
            .push(json!({"source":"state.json","status":"error","detail":bounded(&r["error"])}));
    }
    for (name, item) in [
        ("git_completion", &r["git_completion"]),
        ("worktree_cleanup", &r["worktree_cleanup"]),
        ("cleanup", &r["cleanup"]),
        ("temporary_cleanup", &r["temporary_cleanup"]),
    ] {
        let state = s(item, "status");
        if !(name == "temporary_cleanup" && r["completion_reconciled"] == true)
            && ["pending", "running", "failed"].contains(&state)
            && !(name == "git_completion" && cancelled && state == "failed")
        {
            blockers.push(json!({"source":name,"status":state,"detail":bounded(&json!(crate::completion_notice::stage_error(item)))}));
        }
    }
    if [
        "pending",
        "running",
        "failed",
        "changes_requested",
        "stale",
        "unknown",
    ]
    .contains(&s(&review, "status"))
    {
        blockers.push(json!({"source":"agent-review.json","status":review["status"],"detail":review["error"],"findings":review["findings"],"findings_truncated":review["findings_truncated"],"stale":review["stale"]}));
    }
    if !review["freshness_error"].is_null() {
        blockers.push(json!({"source":"agent-review.json","status":"unknown","detail":review["freshness_error"]}));
    }
    let request_file = c
        .run_file(s(r, "id"))?
        .with_file_name("completion-request.json");
    let request_record = if request_file.exists() {
        match c.read(&request_file) {
            Ok(v) => v,
            Err(e) => {
                blockers.push(json!({"source":"completion-request.json","status":"unknown","detail":bounded(&json!(e.to_string()))}));
                Value::Null
            }
        }
    } else {
        Value::Null
    };
    let request = &request_record;
    if ["pending", "running", "failed"].contains(&s(request, "status")) {
        // A completed cleanup of the same target supersedes a failed request.
        let resolved = r["completion_reconciled"] == true
            || request["status"] == "failed"
                && current
                && t["status"] == status
                && request["target_status"] == status
                && ["done", "cancelled"].contains(&status)
                && ["closed", "no_tab"].contains(&s(&r["cleanup"], "status"));
        if !resolved {
            blockers.push(json!({"source":"completion-request.json","status":request["status"],"detail":bounded(&request["error"]),"process_alive":r["completion_process_alive"]}));
        }
    }
    let cancelled_inflight_publication =
        cancelled && ["pending", "running"].contains(&publication_recorded);
    let next = if status == "blocked" {
        "Ответить на вопрос запуска"
    } else if ["launch_failed", "interrupted"].contains(&status) {
        "Сверить исполнителя и восстановить запуск по docs/recovery.md"
    } else if cancelled_inflight_publication {
        "Сверить исход прерванной публикации и возможные изменения"
    } else if ["pending", "running", "failed"].contains(&publication) {
        "Разобрать или завершить публикацию по полному состоянию запуска"
    } else if ["pending", "running", "failed"].contains(&cleanup) {
        "Разобрать или завершить очистку worktree по полному состоянию запуска"
    } else if status == "review"
        && review["stale"] == true
        && review["status"] == "changes_requested"
    {
        "Согласовать с пользователем возврат по устаревшим замечаниям через review-feedback --user-requested"
    } else if status == "review" && review["stale"] == true {
        "Сверить состояние ревьюера и подготовить актуальное ревью"
    } else if !blockers.is_empty() {
        "Разобрать действующее препятствие по подробностям запуска"
    } else if status == "review"
        && review["status"] == "not_requested"
        && t["agent_review_policy"] == "auto"
    {
        "Запросить агентское ревью"
    } else if status == "review" {
        "Передать результат назначенному приёмщику"
    } else if status == "done" {
        "Приёмка завершена; установка и работающий процесс требуют отдельного подтверждения"
    } else if status == "cancelled" {
        "Работа отменена; проверить сохранённые артефакты"
    } else if status == "running" {
        "Проверить исполнителя и его прогресс"
    } else {
        "Сверить состояние подготовки и исполнителя"
    };
    Ok(
        json!({"development":{"status":status,"result_ready":(["review", "done"].contains(&status)),"executor":"unknown"},"review":review,
        "acceptance":{"status":acceptance,"at":if acceptance == "accepted" { &t["accepted"]["at"] } else { &Value::Null }},
        "publication":{"status":publication,"current":"unknown","source":"git_completion (без проверки удалённой стороны)","limitation":if cancelled && ["failed", "pending", "running"].contains(&publication_recorded) { Some("Отмена не откатывает возможную частичную публикацию; см. полный журнал") } else { None }},
        "cleanup":{"status":cleanup,"terminal_status":r["cleanup"]["status"],"reconciled":r["completion_reconciled"]},"installation":{"status":"unknown"},"running_process":{"status":"unknown"},
        "blockers":blockers,"next_step":next,"observation":{"at":now(),"state_updated_at":r["updated_at"],"task_status":t["status"],"current_run":current,"source":"state.json, task и agent-review.json; локальная проверка актуальности снимка"},
        "details":{"run":format!("run {}",s(r,"id")),"review":format!("review-show --run {} --latest",s(r,"id")),"directory":c.run_file(s(r,"id"))?.parent()}}),
    )
}
/// Executes one command. Multi-step lifecycle operations own their lock scopes.
pub fn execute(c: &Context, name: &str, a: &Value) -> Result<Value> {
    crate::args::validate(name, a)?;
    match name {
        "temp-sweep" => crate::run_temp::sweep(c),
        name if name.starts_with("schedule-") => crate::schedule::handle(c, name, a),
        "start" => {
            let _lock = c.lock()?;
            lifecycle::start(
                c,
                s(a, "id"),
                false,
                false,
                a["profile"].as_str(),
                a["executor"].as_str(),
            )
        }
        "open" => lifecycle::open(c, a),
        "restore" => crate::restore::restore(c, a),
        "_hc-exec" => crate::restore::exec(c, a),
        "_launch" => lifecycle::launch(c, s(a, "run")),
        "plan" => lifecycle::plan(c, a),
        "mcp" => bail!("mcp — отдельный транспорт"),
        "install" | "package" => crate::shipping::install(c, a, name == "package"),
        "update" => crate::shipping::update(c, a["version"].as_str(), a["check"] == true),
        "doctor" => crate::shipping::doctor(c),
        "skills" => crate::shipping::skills(c, s(a, "destination"), s(a, "action")),
        "_complete-request" => {
            let _lock = c.lock()?;
            lifecycle::complete_request(c, a)
        }
        "git-publish" => {
            let _lock = c.lock()?;
            lifecycle::publish(c, a)
        }
        "complete" => {
            let _lock = c.lock()?;
            lifecycle::complete(c, a)
        }
        "recover-publication" => {
            let _lock = c.lock()?;
            lifecycle::recover_publication(c, a)
        }
        name if name.starts_with("review-") => {
            let _lock = c.lock()?;
            review::handle(c, name, a)
        }
        _ => {
            let _lock = if [
                "environment",
                "projects",
                "tasks",
                "show",
                "run",
                "memory-list",
                "notifications",
            ]
            .contains(&name)
            {
                None
            } else {
                Some(c.lock()?)
            };
            execute_simple(c, name, a)
        }
    }
}
fn replace_dependency(c: &Context, t: &mut Value, pair: &str) -> Result<()> {
    ensure!(
        matches!(s(t, "status"), "backlog" | "ready") && t["active_run"].is_null(),
        "Заменить зависимость можно только в очереди без активного запуска"
    );
    let (old, new) = pair
        .split_once('=')
        .ok_or_else(|| anyhow::anyhow!("Укажите --replace-dependency OLD=NEW"))?;
    store::ident(old)?;
    store::ident(new)?;
    let mut deps: Vec<String> = serde_json::from_value(t["depends"].clone())?;
    ensure!(
        deps.iter().filter(|d| *d == old).count() == 1 && !deps.iter().any(|d| d == new),
        "Ожидается одна зависимость {old} и ни одной {new}"
    );
    let mut pending = vec![new.to_owned()];
    let mut seen = std::collections::HashSet::new();
    while let Some(dep) = pending.pop() {
        ensure!(dep != s(t, "id"), "Циклическая зависимость через {new}");
        if seen.insert(dep.clone()) {
            pending.extend(strings(&c.task(&dep)?["depends"]));
        }
    }
    for dep in &mut deps {
        if dep == old {
            *dep = new.to_owned();
        }
    }
    t["depends"] = json!(deps);
    Ok(())
}

fn execute_simple(c: &Context, name: &str, a: &Value) -> Result<Value> {
    let id = s(a, "id");
    match name {
        "environment" => Ok(
            json!({"build":crate::shipping::build_info(),"program_root":c.program,"state_root":c.root,"bindings_root":c.bindings,"config":c.config,"model_policy":c.settings["model_policy_origin"],"model_policy_enabled":c.settings["model_policy_enabled"],"model_profiles":c.settings["resolved_model_policy"],"adapter":c.settings["adapter"],"git_mode":c.settings["git_mode"],"documents":(["worker.md","planning.md","git-policy.md","recovery.md"].into_iter().map(|n|(n,c.program.join("docs").join(n))).collect::<std::collections::BTreeMap<_,_>>())}),
        ),
        "project-create" => {
            ensure!(id != "shared", "ID shared зарезервирован для общей памяти");
            let file = c.path("projects", id)?;
            ensure!(!file.exists(), "Проект с таким ID уже существует");
            ensure!(
                !c.rows("projects")?
                    .iter()
                    .any(|p| crate::casefold::fold(s(p, "name"))
                        == crate::casefold::fold(s(a, "name"))),
                "Проект с таким названием уже существует"
            );
            let p = json!({"id":id,"name":a["name"],"description":a["description"],"repositories":[],"workspace":null,"created_at":now()});
            c.save(&file, &p)?;
            Ok(p)
        }
        "project-set" => {
            let file = c.path("projects", id)?;
            let mut p = c.read(&file)?;
            for k in ["name", "description"] {
                if !a[k].is_null() {
                    p[k] = a[k].clone();
                }
            }
            if !a["repo"].is_null() {
                let mut repos = vec![];
                for path in strings(&a["repo"]) {
                    let r = location(path)?;
                    let top =
                        location(git::git(&r, &["rev-parse", "--show-toplevel"], false)?.trim())?;
                    ensure!(top == r, "Укажите корень репозитория: {}", top.display());
                    if !repos.contains(&r) {
                        repos.push(r);
                    }
                }
                p["repositories"] = json!(repos);
            }
            if !a["cwd"].is_null() {
                let cwd = location(s(a, "cwd"))?;
                ensure!(cwd.is_dir(), "Не найден рабочий каталог: {}", cwd.display());
                p["cwd"] = json!(cwd);
            }
            if !a["workspace"].is_null() {
                let ns = c.namespace(None)?;
                let live = c.herdr(
                    &["workspace", "get", s(a, "workspace")],
                    ns["session"].as_str(),
                )?;
                p["workspace"] = live["workspace"]["workspace_id"].clone();
                p["workspace_namespace"] = ns;
            }
            if a["clear_workspace"] == true {
                p["workspace"] = Value::Null;
                p["workspace_namespace"] = Value::Null;
            }
            c.save(&file, &p)?;
            Ok(p)
        }
        "task-create" => {
            c.read(&c.path("projects", s(a, "project"))?)?;
            let file = c.path("tasks", id)?;
            ensure!(!file.exists(), "Такая задача уже существует");
            for dep in strings(&a["depends"]) {
                ensure!(dep != id, "Задача не может зависеть от себя");
                c.task(&dep)?;
            }
            let mut t = json!({"id":id,"project":a["project"],"title":a["title"],"goal":a["goal"],"acceptance":a["acceptance"],"status":"backlog","code":a["code"],"repositories":a["repo"],"depends":a["depends"],"reviewer":"user","git_mode":a["git_mode"].as_str().unwrap_or(s(&c.settings,"git_mode")),"agent_review_policy":a["agent_review_policy"],"active_run":null,"runs":[],"created_at":now(),"updated_at":now(),"task_kind":a["task_kind"],"complexity":a["complexity"],"profile":a["profile"],"profile_source":"task"});
            copy_task_context(a, &mut t);
            if a["profile"] == "auto" {
                t["profile"] = Value::Null;
                t["profile_source"] = json!("rule");
            }
            let p = profile(c, &t)?;
            extend(&mut t, p);
            c.save(&file, &t)?;
            Ok(task_response(t, a["compact"] == true))
        }
        "task-set" => {
            let mut t = c.task(id)?;
            if let Some(pair) = a["replace_dependency"].as_str() {
                ensure!(
                    a.as_object().unwrap().iter().all(|(k, v)| v.is_null()
                        || matches!(k.as_str(), "id" | "compact" | "replace_dependency")),
                    "Замену зависимости выполняйте отдельно от остальных изменений"
                );
                // Legacy records must keep their original model and profile fields.
                replace_dependency(c, &mut t, pair)?;
                t["updated_at"] = json!(now());
                c.save(&c.path("tasks", id)?, &t)?;
                return Ok(task_response(t, a["compact"] == true));
            }
            let was_review = t["status"] == "review";
            ensure!(
                !["running", "blocked"].contains(&s(&t, "status")),
                "Для текущего запуска используйте progress/block/answer/interrupt"
            );
            copy_task_context(a, &mut t);
            for k in [
                "title",
                "goal",
                "acceptance",
                "reviewer",
                "git_mode",
                "agent_review_policy",
                "code",
                "task_kind",
                "complexity",
                "status",
            ] {
                if !a[k].is_null() {
                    t[k] = a[k].clone();
                }
            }
            if !a["repo"].is_null() {
                t["repositories"] = json!(
                    strings(&a["repo"])
                        .iter()
                        .map(location)
                        .collect::<Result<Vec<_>>>()?
                );
            }
            if let Some(name) = a["profile"].as_str() {
                t["profile"] = if name == "auto" {
                    Value::Null
                } else {
                    json!(name)
                };
                t["profile_source"] = json!("task");
            }
            let p = profile(c, &t)?;
            extend(&mut t, p);
            if was_review && t["status"] != "review" {
                let mut r = c.current(&t, s(&t, "active_run"))?;
                ensure!(
                    r["status"] == "review" && r["task"] == id,
                    "Статусы task/run расходятся; сначала сверьте текущий запуск"
                );
                r["status"] = json!(if t["status"] == "cancelled" {
                    "cancelled"
                } else {
                    "interrupted"
                });
                r["interruption"] = json!(format!("task-set: review -> {}", s(&t, "status")));
                c.update(&mut r, &mut t)?;
            } else {
                t["updated_at"] = json!(now());
                c.save(&c.path("tasks", id)?, &t)?;
            }
            Ok(task_response(t, a["compact"] == true))
        }
        "projects" | "tasks" => {
            let mut rows = c.rows(name)?;
            if name == "tasks" {
                rows.retain(|t| {
                    (a["project"].is_null() || t["project"] == a["project"])
                        && (a["status"].is_null() || t["status"] == a["status"])
                });
                for t in &mut rows {
                    crate::completion_notice::attach(c, t);
                }
                rows.retain(|t| {
                    a["all"] == true
                        || !["done", "cancelled"].contains(&s(t, "status"))
                        || !t["completion_problem"].is_null()
                });
                Ok(Value::Array(
                    rows.iter()
                        .map(|t| {
                            subset(
                                t,
                                &[
                                    "id",
                                    "project",
                                    "title",
                                    "status",
                                    "active_run",
                                    "completion_problem",
                                ],
                            )
                        })
                        .collect::<Vec<_>>(),
                ))
            } else {
                Ok(Value::Array(
                    rows.iter()
                        .map(|p| subset(p, &["id", "name", "description", "workspace"]))
                        .collect::<Vec<_>>(),
                ))
            }
        }
        "show" => {
            let mut value = c.read(&c.path(s(a, "kind"), id)?)?;
            if a["kind"] == "tasks" {
                crate::completion_notice::attach(c, &mut value);
            }
            Ok(value)
        }
        "run" => {
            let mut r = c.read(&c.run_file(id)?)?;
            if crate::freehand::enabled(&r) {
                let _lock = c.lock()?;
                r = c.read(&c.run_file(id)?)?;
                crate::freehand::reconcile(c, &mut r)?;
                r["freehand"] = crate::freehand::inspect(&r);
            }
            if r["status"] == "launching"
                && external::launcher_state(&r) == external::ProcessState::Absent
                && r["agent_start_intent"] != true
                && r["startup_confirmation_pending"] != true
            {
                let _lock = c.lock()?;
                r = c.read(&c.run_file(id)?)?;
                lifecycle::reconcile_launcher(c, &mut r)?;
            }
            let mut task = c.task(s(&r, "task"))?;
            if task["active_run"] == r["id"] {
                crate::completion_notice::attach(c, &mut task);
                r["completion_reconciled"] = task["completion_reconciled"].clone();
                if !task["completion_problem"].is_null() {
                    r["completion_problem"] = task["completion_problem"].clone();
                }
            }
            if !r["git_completion"].is_null() && a["compact"] != true {
                r["git_publication_current"] =
                    json!(crate::git::publication_current(&r).unwrap_or(false));
            }
            let f = c.run_file(id)?.with_file_name("completion-request.json");
            if f.exists() {
                let req = c.read(&f)?;
                r["completion_process_alive"] = json!(external::request_alive(&req));
                r["completion_process_status"] = json!(external::request_state(&req).as_str());
                r["completion_request"] = req;
            }
            if crate::hc::enabled(&r) {
                r["hc"] = crate::hc::inspect(c, &r);
            }
            let launcher = external::launcher_state(&r);
            r["launcher_alive"] = json!(launcher.alive());
            r["launcher_status"] = json!(launcher.as_str());
            if !r["worktree_intent"].is_null() {
                r["worktree_mutation_status"] =
                    json!(external::worktree_mutation_state(&r).as_str());
            }
            if r["status"] == "launching" && launcher != external::ProcessState::Alive {
                r["launcher_diagnostic"] = json!(if launcher == external::ProcessState::Unknown {
                    "Видимость launcher неизвестна; отсутствие PID не доказывает остановку. Повторный запуск запрещён до сверки"
                } else {
                    "launcher завершился; исход agent start неизвестен. Сверьте исполнителя и assignment через open/recover-start, не повторяйте start/prompt"
                });
            }
            let updated = chrono::DateTime::parse_from_rfc3339(s(&r, "updated_at"))?;
            r["seconds_since_update"] =
                json!((chrono::Utc::now() - updated.with_timezone(&chrono::Utc)).num_seconds());
            r["note"] = json!(
                "launcher_alive относится только к подготовителю; null означает неизвестную видимость, false требует доказанного отсутствия. Исполнитель проверяется отдельно"
            );
            if a["compact"] == true {
                let mut v = subset(
                    &r,
                    &[
                        "id",
                        "task",
                        "status",
                        "updated_at",
                        "pane",
                        "tab",
                        "launcher_alive",
                        "launcher_status",
                        "worktree_mutation_status",
                        "agent_session",
                        "capabilities",
                        "hc",
                        "freehand",
                        "adapter",
                        "launcher_diagnostic",
                        "seconds_since_update",
                        "completion_process_alive",
                        "completion_process_status",
                        "completion_problem",
                        "error",
                        "note",
                    ],
                );
                extend(&mut v, run_context(&r));
                v["last_action"] = if r["status"] == "running" {
                    bounded(&r["progress"])
                } else {
                    Value::Null
                };
                for field in [
                    "error",
                    "current_startup_error",
                    "historical_startup_error",
                    "launcher_diagnostic",
                ] {
                    if !v[field].is_null() {
                        v[field] = bounded(&v[field]);
                    }
                }
                v["result_summary"] = compact_summary(c, &r)?;
                v["details"] = json!(format!("run {id}"));
                v["files"] = json!({});
                for n in [
                    "progress.md",
                    "questions.json",
                    "result.md",
                    "checkpoint.md",
                ] {
                    let f = c.run_file(id)?.with_file_name(n);
                    if f.exists() {
                        v["files"][n] = json!(f);
                    }
                }
                Ok(v)
            } else {
                let context = run_context(&r);
                extend(&mut r, context);
                if ["review", "done", "cancelled"].contains(&s(&r, "status")) {
                    r["result_summary"] = result_summary(c, &r)?;
                }
                Ok(r)
            }
        }
        "progress" | "block" | "finish" | "recover-start" | "recover-review" | "recover-layout" => {
            worker(c, name, a)
        }
        "answer" => {
            let mut t = c.task(id)?;
            ensure!(t["status"] == "blocked", "Задача не заблокирована");
            let mut r = c.current(&t, s(&t, "active_run"))?;
            ensure!(
                r["status"] != "launch_failed",
                "После ошибки запуска используйте interrupt с объяснением; проверьте созданную панель перед повтором"
            );
            let f = c.run_file(s(&r, "id"))?.with_file_name("questions.json");
            let mut q = c.read(&f)?;
            q["answer"] = a["text"].clone();
            q["answered_at"] = json!(now());
            c.save(&f, &q)?;
            r["status"] = json!("running");
            t["status"] = json!("running");
            c.update(&mut r, &mut t)?;
            Ok(
                json!({"task":id,"run":r["id"],"status":"running","pane":r["pane"],"questions":f,"next":"Продолжите текущий ход исполнителя в сохранённой панели, прочитав questions.json и checkpoint"}),
            )
        }
        "interrupt" => {
            let mut t = c.task(id)?;
            ensure!(
                ["running", "blocked"].contains(&s(&t, "status")),
                "Нет активной/заблокированной работы"
            );
            let mut r = c.current(&t, s(&t, "active_run"))?;
            ensure!(
                r["status"] != "launching" || !external::launcher_may_be_alive(&r),
                "Подготовитель ещё работает"
            );
            r["status"] = json!("interrupted");
            r["interruption"] = a["reason"].clone();
            t["status"] = json!("ready");
            c.update(&mut r, &mut t)?;
            Ok(
                json!({"task":id,"status":"ready","warning":"Процесс исполнителя не остановлен. Перед повторным запуском убедитесь, что прежний исполнитель прекратил работу"}),
            )
        }
        "accept" => {
            let mut t = c.task(id)?;
            let mut r = c.current(&t, s(&t, "active_run"))?;
            accept(c, &mut t, &mut r, s(a, "by"), s(a, "note"))?;
            Ok(t)
        }
        "memory-add" => {
            let project = s(a, "project");
            if project != "shared" {
                c.read(&c.path("projects", project)?)?;
            }
            if let Some(run) = a["run"].as_str() {
                let r = c.read(&c.run_file(run)?)?;
                c.current(&c.task(s(&r, "task"))?, run)?;
                ensure!(
                    project == "shared" || r["project"] == project,
                    "Проект не совпадает с запуском"
                );
            }
            let content = if let Some(file) = a["file"].as_str() {
                fs::read_to_string(file)?
            } else {
                s(a, "text").into()
            };
            let file = memory_write(
                c,
                project,
                s(a, "title"),
                &content,
                s(a, "kind"),
                a["run"].as_str(),
                a["file"].as_str().map(Path::new),
            )?;
            Ok(json!({"file":file}))
        }
        "memory-list" => {
            let project = store::ident(s(a, "project"))?;
            let mut projects = vec!["shared"];
            if project != "shared" {
                projects.push(project);
            }
            let query = crate::casefold::fold(s(a, "query"));
            let mut rows = vec![];
            for p in projects {
                for f in store::json_files(&c.root.join("memory").join(p))? {
                    let m = c.read(&f)?;
                    if query.is_empty()
                        || crate::casefold::fold(&format!(
                            "{} {}",
                            s(&m, "title"),
                            fs::read_to_string(c.root.join(s(&m, "file")))?
                        ))
                        .contains(&query)
                    {
                        rows.push(m);
                    }
                }
            }
            if let Some(limit) = a["limit"].as_u64() {
                rows.sort_by(|a, b| {
                    (s(b, "created_at"), s(b, "id")).cmp(&(s(a, "created_at"), s(a, "id")))
                });
                let offset = a["offset"].as_u64().unwrap_or(0);
                let total = rows.len() as u64;
                let items = rows
                    .into_iter()
                    .skip(offset as usize)
                    .take(limit as usize)
                    .collect::<Vec<_>>();
                let mut result = json!({"total":total,"next_offset":if offset.saturating_add(limit)<total{Some(offset+limit)}else{None}});
                result["items"] = Value::Array(items);
                Ok(result)
            } else {
                Ok(Value::Array(rows))
            }
        }
        "notifications" => Ok(Value::Array(
            store::json_files(&c.root.join("notifications"))?
                .iter()
                .map(|f| {
                    let mut v = c.read(f)?;
                    v["id"] = json!(f.file_stem().unwrap().to_string_lossy());
                    Ok(v)
                })
                .collect::<Result<Vec<Value>>>()?
                .into_iter()
                .filter(|v| v["acknowledged"].is_null() || v["acknowledged"] == false)
                .filter(|v| v["kind"] != "completion_failure" || v["active"] == true)
                .collect::<Vec<_>>(),
        )),
        "notice-ack" => {
            let file = c.path("notifications", id)?;
            let mut n = c.read(&file)?;
            n["acknowledged"] = json!(now());
            c.save(&file, &n)?;
            Ok(n)
        }
        "materialize-bindings" => {
            let mut n = 0;
            for k in ["projects", "tasks"] {
                for f in store::json_files(&c.root.join(k))? {
                    store::save_raw(&f, &c.read(&f)?)?;
                    n += 1;
                }
            }
            Ok(json!({"records":n,"state_root":c.root,"bindings_preserved":true}))
        }
        _ => bail!("Неизвестная команда: {name}"),
    }
}
pub(crate) fn confirm_worker_start(r: &mut Value) {
    // A worker signal confirms work, without validating the Herdr terminal.
    r.as_object_mut()
        .unwrap()
        .remove("startup_confirmation_pending");
    if r["agent_start_completed"] != true {
        r["worker_start_confirmed"] = json!(true);
    }
}

fn worker(c: &Context, name: &str, a: &Value) -> Result<Value> {
    let run = s(a, "run");
    let mut r = c.read(&c.run_file(run)?)?;
    let mut t = c.task(s(&r, "task"))?;
    c.current(&t, run)?;
    let dir = c.run_file(run)?.parent().unwrap().to_path_buf();
    if name == "recover-layout" {
        return lifecycle::recover_layout(c, &mut r, &mut t, a);
    }
    if name == "recover-review" {
        ensure!(
            r["id"] == run && r["task"] == t["id"],
            "Запуск не соответствует задаче"
        );
        ensure!(
            r["status"] == "review" && ["ready", "review"].contains(&s(&t, "status")),
            "Восстановление review доступно только для task=ready/review и run=review"
        );
        ensure!(
            !external::launcher_may_be_alive(&r),
            "Подготовитель ещё работает"
        );
        let result_file = dir.join("result.md");
        let report = fs::read_to_string(&result_file)?;
        ensure!(!report.trim().is_empty(), "Сохранённый результат пуст");
        let recovery_file = dir.join("review-recovery.json");
        if t["status"] == "ready" {
            if !recovery_file.exists() {
                c.save(
                    &recovery_file,
                    &json!({
                        "run":run, "task":t["id"], "previous_task_status":t["status"],
                        "run_status":r["status"], "result_revision":r["result_revision"],
                        "result_sha256":review::digest(report.as_bytes()), "recovered_at":now()
                    }),
                )?;
            }
            t["status"] = json!("review");
            t["updated_at"] = json!(now());
            c.save(&c.path("tasks", s(&t, "id"))?, &t)?;
        }
        return Ok(json!({"run":run,"task":t["id"],"status":"review","result":result_file}));
    }
    if name == "recover-start" {
        ensure!(
            ["launch_failed", "interrupted"].contains(&s(&r, "status")),
            "Восстановление старта доступно только для launch_failed/interrupted"
        );
        review::guard_restart(c, &t)?;
        ensure!(
            !external::launcher_may_be_alive(&r),
            "Подготовитель ещё работает"
        );
        ensure!(
            lifecycle::agent_state(c, &r)? == "confirmed",
            "Терминал не подтверждает исполнителя с заданием этого запуска"
        );
        lifecycle::mark_recovered(c, &mut r, &mut t)?;
        return Ok(json!({"run":run,"status":"running","pane":r["pane"]}));
    }
    ensure!(
        ["launching", "running"].contains(&s(&r, "status"))
            || (name == "finish" && r["status"] == "launch_failed"),
        "Запуск не выполняется"
    );
    crate::restore::capture_session(&mut r);
    match name {
        "progress" => {
            let mut f = fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(dir.join("progress.md"))?;
            writeln!(f, "\n- {}: {}", now(), s(a, "text"))?;
            r["progress"] = a["text"].clone();
            if r["status"] == "running"
                || r["agent_start_intent"] == true
                || r["startup_confirmation_pending"] == true
            {
                // Until the start command returns, keep the launcher guards active.
                if r["status"] == "launching"
                    && (r["startup_confirmation_pending"] == true
                        || !external::launcher_may_be_alive(&r))
                {
                    r["status"] = json!("running");
                    t["status"] = json!("running");
                }
                confirm_worker_start(&mut r);
            }
            c.update(&mut r, &mut t)?;
            Ok(json!({"run":run,"progress":a["text"]}))
        }
        "block" => {
            let checkpoint = dir.join("checkpoint.md");
            store::atomic(&checkpoint, format!("{}\n", s(a, "checkpoint")).as_bytes())?;
            c.save(&dir.join("questions.json"),&json!({"question":a["question"],"checkpoint":a["checkpoint"],"checkpoint_path":checkpoint,"answer":null,"created_at":now()}))?;
            r["checkpoint"] = json!(checkpoint);
            r["status"] = json!("blocked");
            t["status"] = json!("blocked");
            confirm_worker_start(&mut r);
            c.update(&mut r, &mut t)?;
            let event = notification(
                c,
                &format!("Нужен ответ: {}", s(&t, "title")),
                s(a, "question"),
                Some(&r),
            )?;
            Ok(json!({"run":run,"status":"blocked","notification":event}))
        }
        "finish" => {
            review::guard_prior_verdicts(c, &r)?;
            let source = Path::new(s(a, "report"));
            let report = fs::read_to_string(source)?;
            ensure!(
                result_state(&report).is_some(),
                "Отчёт должен начинаться разделом «## Состояние результата» с непустым содержимым до следующего раздела. Исправьте --report и повторите finish; предыдущий результат сохранён"
            );
            let result_file = dir.join("result.md");
            let report = relocate(&report, source, &result_file)?;
            store::atomic(&result_file, report.as_bytes())?;
            memory_write(
                c,
                s(&t, "project"),
                &format!("{}: выполненная работа", s(&t, "title")),
                &report,
                "work",
                Some(run),
                Some(&result_file),
            )?;
            if !a["artifact"].is_null() {
                r["review_artifacts"] = json!(
                    strings(&a["artifact"])
                        .iter()
                        .map(crate::config::absolute)
                        .collect::<Result<Vec<_>>>()?
                );
            }
            if let Some(file) = a["decisions"].as_str() {
                let text = fs::read_to_string(file)?;
                if !text.trim().is_empty() {
                    if t["agent_review_policy"] != "off" {
                        let mut artifacts = strings(&r["review_artifacts"]);
                        let path = crate::config::absolute(file)?
                            .to_string_lossy()
                            .into_owned();
                        ensure!(
                            fs::symlink_metadata(&path)?.is_file(),
                            "Для --decisions нужен обычный файл"
                        );
                        if !artifacts.contains(&path) {
                            artifacts.push(path);
                        }
                        r["review_artifacts"] = json!(artifacts);
                    }
                    memory_write(
                        c,
                        s(&t, "project"),
                        &format!("{}: решения", s(&t, "title")),
                        &text,
                        "decision",
                        Some(run),
                        Some(Path::new(file)),
                    )?;
                }
            }
            if r["status"] == "launch_failed"
                && let Some(error) = r.as_object_mut().unwrap().remove("error")
                && r["startup_error"].is_null()
            {
                r["startup_error"] = error;
            }
            r["status"] = json!("review");
            t["status"] = json!("review");
            confirm_worker_start(&mut r);
            r["result_revision"] = json!(r["result_revision"].as_u64().unwrap_or(0) + 1);
            review::validate_artifacts(c, &r)?;
            c.update(&mut r, &mut t)?;
            let mut agent_review = Value::Null;
            if t["agent_review_policy"] == "auto" {
                agent_review = match review::request(c, &t, &r, false) {
                    Ok(v) => v,
                    Err(e) => {
                        let v = json!({"status":"failed","error":e.to_string(),"submission":r["result_revision"],"at":now()});
                        c.save(&dir.join("agent-review-error.json"), &v)?;
                        v
                    }
                };
            }
            let mut result = json!({"task":t["id"],"status":"review"});
            if t["agent_review_policy"] == "auto" {
                result["handoff"] = review::finish_handoff(c, &r, &agent_review)?;
                if agent_review["status"] == "failed" {
                    notification(
                        c,
                        &format!("Сбой агентского ревью: {}", s(&t, "title")),
                        &agent_review.to_string(),
                        Some(&r),
                    )?;
                }
            } else {
                notification(
                    c,
                    &format!("Готово к приёмке: {}", s(&t, "title")),
                    &result_file.to_string_lossy(),
                    Some(&r),
                )?;
            }
            result["agent_review"] = agent_review;
            Ok(result)
        }
        _ => unreachable!(),
    }
}
pub fn accept(c: &Context, t: &mut Value, r: &mut Value, by: &str, note: &str) -> Result<()> {
    ensure!(
        t["status"] == "review",
        "Приёмка доступна только для review"
    );
    ensure!(
        t["reviewer"] == by,
        "Принимает назначенный reviewer: {}",
        s(t, "reviewer")
    );
    review::guard_acceptance(c, t, r)?;
    t["status"] = json!("done");
    r["status"] = json!("done");
    t["accepted"] = json!({"by":by,"note":note,"at":now()});
    c.update(r, t)
}
pub fn notification(c: &Context, title: &str, body: &str, r: Option<&Value>) -> Result<Value> {
    let mut n = json!({"title":title,"body":body,"created_at":now(),"delivered":false,"run":r.map(|v|&v["id"])});
    if r.is_some_and(|r| crate::hc::enabled(r) || crate::freehand::enabled(r)) {
        n["channel"] = json!("workflow");
        c.save(&c.path("notifications", &key("notice-"))?, &n)?;
        return Ok(n);
    }
    let send = (|| {
        if let Some(r) = r {
            c.check_namespace(r)?;
        }
        c.herdr(
            &[
                "notification",
                "show",
                title,
                "--body",
                body,
                "--sound",
                "request",
            ],
            r.and_then(|v| v["herdr_session"].as_str()),
        )
    })();
    match send {
        Ok(_) => n["delivered"] = json!(true),
        Err(e) => n["error"] = json!(e.to_string()),
    }
    c.save(&c.path("notifications", &key("notice-"))?, &n)?;
    Ok(n)
}
pub fn memory_write(
    c: &Context,
    project: &str,
    title: &str,
    content: &str,
    kind: &str,
    run: Option<&str>,
    source: Option<&Path>,
) -> Result<String> {
    let id = key("mem-");
    let dir = c.root.join("memory").join(store::ident(project)?);
    let file = dir.join(format!("{id}.md"));
    let content = if let Some(source) = source {
        relocate(content, source, &file)?
    } else {
        content.into()
    };
    store::atomic(&file, format!("# {title}\n\n{content}\n").as_bytes())?;
    c.save(&dir.join(format!("{id}.json")),&json!({"id":id,"project":project,"title":title,"kind":kind,"run":run,"created_at":now(),"file":file.strip_prefix(&c.root)?}))?;
    Ok(file.to_string_lossy().into())
}
pub(crate) fn has_uri_scheme(path: &str) -> bool {
    // A colon denotes a URI scheme only after an initial ASCII scheme name.
    // Colons later in a relative path (attachments/result:2026.txt) are filenames.
    path.split_once(':').is_some_and(|(scheme, _)| {
        scheme
            .as_bytes()
            .first()
            .is_some_and(u8::is_ascii_alphabetic)
            && scheme
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"+.-".contains(&b))
    })
}

/// Relocate Markdown links, preserving code fences, inline code and URL suffixes.
pub fn relocate(text: &str, source: &Path, destination: &Path) -> Result<String> {
    let source = location(source)?;
    let destination = location(destination)?;
    if source.parent() == destination.parent() {
        return Ok(text.into());
    }
    map_markdown_links(text, |v| {
        let angled = v.starts_with('<') && v.ends_with('>');
        let raw = if angled { &v[1..v.len() - 1] } else { v };
        let cut = raw.find(['?', '#']).unwrap_or(raw.len());
        let path = &raw[..cut];
        if path.is_empty() || path.starts_with('/') || has_uri_scheme(path) {
            return v.into();
        }
        let decoded = percent_encoding::percent_decode_str(path).decode_utf8_lossy();
        let Ok(resolved) = location(source.parent().unwrap().join(decoded.as_ref())) else {
            return v.into();
        };
        let relative = pathdiff::diff_paths(resolved, destination.parent().unwrap()).unwrap();
        let encoded = relative
            .to_string_lossy()
            .bytes()
            .map(|b| {
                if b.is_ascii_alphanumeric() || b"/.-_~".contains(&b) {
                    (b as char).to_string()
                } else {
                    format!("%{b:02X}")
                }
            })
            .collect::<String>();
        let result = format!("{encoded}{}", &raw[cut..]);
        if angled {
            format!("<{result}>")
        } else {
            result
        }
    })
}

pub(crate) fn map_markdown_links(
    text: &str,
    mut target: impl FnMut(&str) -> String,
) -> Result<String> {
    let starts = regex::Regex::new(r"(\]\([ \t]*|^ {0,3}\[[^\]\n]+\]:[ \t]*)")?;
    let code = regex::Regex::new(r"\x60[^\x60\n]*\x60")?;
    let mut replace = |chunk: &str| {
        let mut out = String::new();
        let mut pos = 0;
        for start in starts.find_iter(chunk) {
            if start.start() < pos {
                continue;
            }
            let rest = &chunk[start.end()..];
            let end = if rest.starts_with('<') {
                rest.find('>').map(|n| n + 1)
            } else {
                // Markdown permits balanced parentheses inside a destination.
                let mut depth = 0;
                let mut escaped = false;
                let boundary = rest.find(|ch: char| {
                    if escaped {
                        escaped = false;
                        return false;
                    }
                    match ch {
                        '\\' => escaped = true,
                        '(' => depth += 1,
                        ')' if depth > 0 => depth -= 1,
                        ')' => return true,
                        _ => return ch.is_whitespace(),
                    }
                    false
                });
                boundary.or(Some(rest.len()))
            };
            if let Some(len) = end.filter(|len| *len > 0) {
                out.push_str(&chunk[pos..start.end()]);
                out.push_str(&target(&rest[..len]));
                pos = start.end() + len;
            }
        }
        out.push_str(&chunk[pos..]);
        out
    };
    let mut out = String::new();
    let mut fence: Option<&str> = None;
    for line in text.split_inclusive('\n') {
        let trim = line.trim_start();
        let marker = if trim.starts_with("```") {
            Some("```")
        } else if trim.starts_with("~~~") {
            Some("~~~")
        } else {
            None
        };
        if let Some(m) = marker {
            if fence == Some(m) {
                fence = None;
            } else if fence.is_none() {
                fence = Some(m);
            }
            out.push_str(line);
            continue;
        }
        if fence.is_some() {
            out.push_str(line);
            continue;
        }
        let mut pos = 0;
        for m in code.find_iter(line) {
            out.push_str(&replace(&line[pos..m.start()]));
            out.push_str(m.as_str());
            pos = m.end();
        }
        out.push_str(&replace(&line[pos..]));
    }
    Ok(out)
}
