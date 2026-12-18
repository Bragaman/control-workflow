//! Explicit restoration of the saved Workflow set; no host startup service.
use crate::{
    args::{s, strings},
    config::Context,
    external, hc,
};
use anyhow::{Result, ensure};
use serde_json::{Value, json};
use std::{os::unix::process::CommandExt, path::Path, process::Command};

fn entry(c: &Context) -> Vec<String> {
    let mut argv = vec![
        std::env::current_exe()
            .unwrap()
            .to_string_lossy()
            .into_owned(),
        "--state-root".into(),
        c.root.to_string_lossy().into_owned(),
        "--bindings-root".into(),
        c.bindings.to_string_lossy().into_owned(),
        "--program-root".into(),
        c.program.to_string_lossy().into_owned(),
    ];
    if let Some(config) = &c.config {
        argv.extend(["--config".into(), config.to_string_lossy().into_owned()]);
    }
    argv
}

/// Run each terminal program under an inherited flock, including context shells.
pub(crate) fn prepare_worker(c: &Context, r: &mut Value, argv: Vec<String>) -> Result<Vec<String>> {
    let owner = uuid::Uuid::new_v4().simple().to_string();
    r["hc_owner"] = json!(owner);
    r["hc_worker_argv"] = json!(argv);
    r["hc_worker"] = json!({"lease":c.run_file(s(r,"id"))?.with_file_name(format!("hc-{owner}.lock")),"identity":null,"launch_identity":external::identity(std::process::id() as i64)});
    let mut cmd = entry(c);
    cmd.extend([
        "_hc-exec".into(),
        "--run".into(),
        s(r, "id").into(),
        "--owner".into(),
        owner,
    ]);
    Ok(cmd)
}

pub fn exec(c: &Context, a: &Value) -> Result<Value> {
    let lease;
    let mut command;
    {
        let _lock = c.lock()?;
        let mut r = c.read(&c.run_file(s(a, "run"))?)?;
        let t = c.task(s(&r, "task"))?;
        c.current(&t, s(a, "run"))?;
        ensure!(
            r["adapter"] == hc::ADAPTER
                && r["hc_owner"] == a["owner"]
                && !["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
                && (r["restore_mode"] == "idle"
                    || ["launching", "running"].contains(&s(&r, "status"))),
            "Старт исполнителя больше не разрешён"
        );
        let argv = strings(&r["hc_worker_argv"]);
        ensure!(!argv.is_empty(), "Нет команды исполнителя");
        lease = external::ProcessLease::create(Path::new(s(&r["hc_worker"], "lease")))?;
        r["hc_worker"]["identity"] = json!(external::identity(std::process::id() as i64));
        c.save(&c.run_file(s(a, "run"))?, &r)?;
        command = Command::new(&argv[0]);
        command
            .args(&argv[1..])
            .current_dir(s(&r, "cwd"))
            .env("CONTROL_WORKFLOW_RUN_ID", s(&r, "id"))
            .env("CONTROL_WORKFLOW_OWNER", s(&r, "hc_owner"));
        for key in [
            "CODEX_THREAD_ID",
            "HERDR_ENV",
            "HERDR_SOCKET_PATH",
            "HERDR_PANE_ID",
            "HERDR_TAB_ID",
            "HERDR_WORKSPACE_ID",
        ] {
            command.env_remove(key);
        }
        lease.inherit(&mut command);
    }
    Err(command.exec().into())
}

/// Capture only an actual worker signal bound to this run and launch token.
/// Never infer a thread by title, latest-session or the caller's unrelated ID.
pub(crate) fn capture_session(r: &mut Value) {
    let Ok(thread) = std::env::var("CODEX_THREAD_ID") else {
        return;
    };
    if r["adapter"] == hc::ADAPTER
        && std::env::var("CONTROL_WORKFLOW_RUN_ID").ok().as_deref() == r["id"].as_str()
        && std::env::var("CONTROL_WORKFLOW_OWNER").ok().as_deref() == r["hc_owner"].as_str()
        && uuid::Uuid::parse_str(&thread).is_ok()
    {
        r["agent_session"] =
            json!({"agent":"codex","kind":"id","source":"workflow:codex-worker","value":thread});
    }
}

fn boot_changed(r: &Value) -> bool {
    let saved = if r["hc_worker"].is_object() {
        // A new generation cannot inherit an old launcher's proof of exit.
        if r["hc_worker"]["identity"].is_object() {
            &r["hc_worker"]["identity"]
        } else {
            &r["hc_worker"]["launch_identity"]
        }
    } else {
        &r["worker_identity"]
    };
    external::identity(std::process::id() as i64).is_some_and(|current| {
        !s(saved, "boot_id").is_empty()
            && !s(&current, "boot_id").is_empty()
            && saved["boot_id"] != current["boot_id"]
    })
}

fn worker_absent(r: &Value) -> bool {
    // A different boot proves every old local process and pending request gone.
    boot_changed(r)
        || r["hc_worker"]["lease"].as_str().is_some_and(|path| {
            external::lease_state(Path::new(path)) == external::ProcessState::Absent
        })
}

fn selected(r: &Value) -> bool {
    r["adapter"] == hc::ADAPTER
        && r["restore_open"] != false
        && !["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
        && r["agent_start_intent"] == true
}

fn restore_one(c: &Context, t: &mut Value, r: &mut Value, fresh: bool) -> Result<Value> {
    ensure!(
        r["state_root"]
            .as_str()
            .is_none_or(|root| Path::new(root) == c.root),
        "Запись принадлежит другому state-root; используйте исходный экземпляр"
    );
    ensure!(
        r["herdr_namespace"]["machine"] == external::machine_id()?
            && r["herdr_namespace"]["uid"] == unsafe { libc::getuid() },
        "Запуск принадлежит другой машине или пользователю"
    );
    ensure!(
        external::launcher_state(r) == external::ProcessState::Absent,
        "Подготовитель работает или его видимость неизвестна; повторите после сверки launcher"
    );
    let after_reboot = boot_changed(r);
    let ns = hc::namespace(c, s(r, "herdr_session"))?;
    if ns == r["herdr_namespace"] {
        let record = hc::terminal_record(c, r, after_reboot)?;
        if let Some(v) = record.as_ref().filter(|v| v["state"] == "live") {
            ensure!(
                !fresh || r["restore_mode"] != "idle",
                "Сначала выйдите из вкладки контекста командой exit, затем повторите restore TASK --fresh"
            );
            hc::confirm(r, v)?;
            hc::recover(c, r)?;
            r["restore_pending"] = json!(false);
            c.update(r, t)?;
            return Ok(json!({"action":"existing","hc":hc::client(c,r,Some(v))}));
        }
        if r["restore_pending"] == true
            && let Some(v) = &record
        {
            hc::confirm(r, v)?;
            r["restore_pending"] = json!(false);
            c.update(r, t)?;
        }
        let resume_failed = r["restore_mode"] == "resume"
            && record
                .as_ref()
                .and_then(|v| v["exit_code"].as_i64())
                .is_some_and(|code| (1..128).contains(&code));
        ensure!(
            fresh || !resume_failed,
            "Возобновлённый Codex завершился с ошибкой. Проверьте экран терминала/вход в Codex; для продолжения по checkpoint: restore TASK --fresh"
        );
        ensure!(
            r["restore_pending"] != true || after_reboot,
            "Исход terminal.run неизвестен; автоматический повтор запрещён. Проверьте core и journal запуска"
        );
    }
    ensure!(
        worker_absent(r),
        "Отсутствие прежнего исполнителя не доказано. Смена core или совпадение PID недостаточны; проверьте hc_worker/boot identity"
    );
    ensure!(
        Path::new(s(r, "cwd")).is_dir(),
        "Рабочий каталог утрачен; восстановите каталог из checkpoint, файлы не изменены"
    );
    let run_dir = c.run_file(s(r, "id"))?.parent().unwrap().to_path_buf();
    let working = ["running", "launching"].contains(&s(t, "status"))
        && ["running", "launching"].contains(&s(r, "status"));
    if working {
        crate::review::guard_restart(c, t)?;
    }
    let session = &r["agent_session"];
    let resume = working
        && !fresh
        && session["source"] == "workflow:codex-worker"
        && session["agent"] == "codex"
        && session["kind"] == "id"
        && uuid::Uuid::parse_str(s(session, "value")).is_ok();
    let mode = if resume {
        "resume"
    } else if working && fresh {
        "checkpoint"
    } else {
        "idle"
    };
    let previous = json!({"namespace":r["herdr_namespace"],"pane":r["pane"],"created_ms":r["hc_created_ms"],"owner":r["hc_owner"],"workspace":r["workspace"],"tab":r["tab"]});
    let mut argv;
    if resume || (working && fresh) {
        if fresh {
            // A new conversation must not retain the old thread before its
            // first worker signal captures the actual new ID.
            r["agent_session"] = Value::Null;
        }
        let assignment = run_dir.join("assignment.md");
        ensure!(
            assignment.is_file(),
            "Отсутствует assignment.md; сначала восстановите контекст запуска"
        );
        let cwd = s(r, "cwd").to_owned();
        argv = external::agent_args(c, r, t, Path::new(&cwd), &assignment);
        let prompt = format!(
            "{}: Продолжи сохранённое задание {}. Сначала прочитай checkpoint.md, plan.md, progress.md и questions.json в {} (если есть), сверь состояние задачи; сохрани файлы и исходный plan.initial.md.",
            s(t, "id"),
            assignment.display(),
            run_dir.display()
        );
        *argv.last_mut().unwrap() = prompt;
        if resume {
            let id = s(&r["agent_session"], "value").to_owned();
            argv.insert(0, "resume".into());
            argv.insert(argv.len() - 1, id);
        }
        argv.insert(0, "--no-daemon".into());
        argv.insert(0, "codex".into());
        // Clear inherited legacy hooks and the controller's unrelated thread.
        let mut clean: Vec<String> = [
            "env",
            "-u",
            "HERDR_ENV",
            "-u",
            "HERDR_SOCKET_PATH",
            "-u",
            "HERDR_PANE_ID",
            "-u",
            "HERDR_TAB_ID",
            "-u",
            "HERDR_WORKSPACE_ID",
            "-u",
            "CODEX_THREAD_ID",
        ]
        .into_iter()
        .map(str::to_owned)
        .collect();
        clean.extend(argv);
        argv = clean;
    } else {
        // UI restoration never submits work for blocked/review/terminal statuses.
        argv = vec![
            "/bin/sh".into(),
            "-c".into(),
            "printf '%s\\n' \"$1\"; exec /bin/sh -i".into(),
            "workflow".into(),
            format!(
                "{}: статус {}. Контекст: {}. {}",
                s(t, "id"),
                s(t, "status"),
                run_dir.display(),
                if working {
                    "ID сессии Codex не сохранён. Для явного продолжения по checkpoint: exit, затем restore TASK --fresh"
                } else {
                    "Работа автоматически не запускается."
                }
            ),
        ];
    }
    // Every terminal gets its own generation, even when it only displays context.
    let argv = prepare_worker(c, r, argv)?;
    // Intent is durable before RPC. Retry reconciles it without resubmitting.
    r["restore_previous"] = previous;
    r["herdr_namespace"] = ns;
    r["pane"] = Value::Null;
    r["terminal_id"] = Value::Null;
    r["hc_created_ms"] = Value::Null;
    r["hc_name"] = json!(format!("cp-{}", &s(r, "hc_owner")[..28]));
    r["launch_argv"] = json!(argv);
    r["restore_mode"] = json!(mode);
    r["restore_pending"] = json!(true);
    r["restore_open"] = json!(true);
    c.update(r, t)?;
    hc::restore_terminal(c, t, r)?;
    Ok(
        json!({"action":"restored","mode":mode,"hc":hc::inspect(c,r),"diagnostic":if working && !resume && !fresh {Some("ID сессии не сохранён; открыта вкладка контекста. Для продолжения по checkpoint: exit в этой вкладке, затем restore TASK --fresh")} else {None}}),
    )
}

pub fn restore(c: &Context, a: &Value) -> Result<Value> {
    ensure!(
        a["fresh"] != true || (!strings(&a["ids"]).is_empty() && a["list"] != true),
        "--fresh требует явного TASK и несовместим с --list"
    );
    ensure!(
        strings(&a["forget"]).is_empty()
            || (strings(&a["ids"]).is_empty() && a["list"] != true && a["fresh"] != true),
        "--forget используется отдельно от восстановления и --list"
    );
    let requested = strings(&a["ids"]);
    let forget = strings(&a["forget"]);
    let _lock = c.lock()?;
    let mut results = Vec::new();
    // Read each task separately: a corrupt or missing run must not hide other tasks.
    for path in crate::store::json_files(&c.root.join("tasks"))? {
        let id = path
            .file_stem()
            .and_then(|v| v.to_str())
            .unwrap_or("")
            .to_owned();
        if (!requested.is_empty() && !requested.contains(&id))
            || (!forget.is_empty() && !forget.contains(&id))
        {
            continue;
        }
        let mut t = match c.read(&path) {
            Ok(t) => t,
            Err(e) => {
                results.push(json!({"task":id,"action":"error","error":e.to_string()}));
                continue;
            }
        };
        let result = (|| -> Result<Option<Value>> {
            ensure!(t["id"] == id, "ID задачи не совпадает с именем записи");
            let Some(run) = t["active_run"].as_str() else {
                return Ok(None);
            };
            let mut r = c.read(&c.run_file(run)?)?;
            ensure!(
                r["id"] == run && r["task"] == id,
                "Нарушена связь задача–запуск"
            );
            if !forget.is_empty() {
                ensure!(
                    r["adapter"] == hc::ADAPTER,
                    "--forget доступен для hc-codex"
                );
                r["restore_open"] = json!(false);
                c.update(&mut r, &mut t)?;
                return Ok(Some(json!({"action":"forgotten","run":r["id"]})));
            }
            if !selected(&r) {
                return Ok(None);
            }
            let mut v = json!({"run":r["id"],"status":t["status"],"run_status":r["status"],"cwd":r["cwd"],"agent_session":r["agent_session"],"space":r["workspace"],"tab":r["tab"],"legacy":r["restore_open"].is_null()});
            if a["list"] == true {
                v["action"] = json!("saved");
            } else {
                let outcome = restore_one(c, &mut t, &mut r, a["fresh"] == true)?;
                v.as_object_mut()
                    .unwrap()
                    .extend(outcome.as_object().unwrap().clone());
            }
            Ok(Some(v))
        })();
        match result {
            Ok(Some(mut v)) => {v["task"]=json!(id);results.push(v);}
            Ok(None) => {}
            Err(e) => results.push(json!({"task":id,"run":t["active_run"],"action":"error","error":e.to_string(),"error_code":external::error_code(&e),"next_action":hc::retry(c,"restore")})),
        }
    }
    for id in requested.iter().chain(forget.iter()) {
        if !results.iter().any(|r| r["task"] == *id) {
            results.push(json!({"task":id,"action":"error","error":"Задача не найдена или не входит в сохранённый набор hc-codex"}));
        }
    }
    Ok(json!(results))
}
