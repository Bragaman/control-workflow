//! Explicit, headless Microsoft FreeHand launches. Credentials belong to FreeHand.
use crate::{args::s, config::Context, external, store};
use anyhow::{Context as _, Result, ensure};
use serde_json::{Value, json};
use std::{
    fs,
    path::Path,
    process::{Command, Stdio},
};

pub const ADAPTER: &str = "freehand";

pub fn selected(r: &Value) -> bool {
    enabled(r) || r["adapter"] == crate::hc::FREEHAND
}

// Only the local headless process uses a lease. hc owns the interactive terminal.
pub fn enabled(r: &Value) -> bool {
    r["adapter"] == ADAPTER
}

pub fn validate(profile: &Value) -> Result<()> {
    ensure!(
        s(profile, "model").starts_with("gpt-"),
        "FreeHand первого этапа требует явную GPT-модель профиля для OpenAI; выберите --profile NAME (model=default не поддерживается)"
    );
    ensure!(
        ["low", "medium", "high", "xhigh", "max"].contains(&s(profile, "reasoning_effort")),
        "FreeHand не поддерживает effort {}; выберите совместимый --profile NAME; автоматической подмены нет",
        s(profile, "reasoning_effort")
    );
    Ok(())
}

pub fn process_state(r: &Value) -> external::ProcessState {
    if r["agent_start_intent"] != true
        || r["freehand_spawn_rejected"] == true
        || !r["freehand_exit"].is_null()
    {
        return external::ProcessState::Absent;
    }
    r["freehand_lease"]
        .as_str()
        .map(|p| external::lease_state(Path::new(p)))
        .unwrap_or(external::ProcessState::Unknown)
}

pub fn inspect(r: &Value) -> Value {
    json!({"process_status": process_state(r).as_str(), "pid": r["freehand_pid"],
        "log": r["freehand_log"], "exit": r["freehand_exit"],
        "diagnostic": "Headless FreeHand: вывод в freehand.log; авторизация через freehand login. Отсутствующий или недоступный lease означает unknown и запрещает повтор"})
}

/// Called under the state lock. An unlocked inherited lease proves process exit,
/// even if the supervisor died before recording wait's result.
pub fn reconcile(c: &Context, r: &mut Value) -> Result<()> {
    if !enabled(r)
        || !["running", "launching"].contains(&s(r, "status"))
        || external::launcher_state(r) != external::ProcessState::Absent
    {
        return Ok(());
    }
    c.check_namespace(r)?;
    if process_state(r) != external::ProcessState::Absent {
        return Ok(());
    }
    let mut t = c.task(s(r, "task"))?;
    if t["active_run"] != r["id"] {
        return Ok(());
    }
    r["status"] = json!("interrupted");
    r["error"] = json!(
        "Процессы FreeHand и launcher отсутствуют; итог выполнения не записан. Прочитайте freehand.log и checkpoint перед новым open"
    );
    t["status"] = json!("blocked");
    c.update(r, &mut t)
}

pub fn argv(
    c: &Context,
    r: &Value,
    t: &Value,
    cwd: &Path,
    assignment: &Path,
) -> Result<Vec<String>> {
    let interactive = r["adapter"] == crate::hc::FREEHAND;
    let executable = c.machine["freehand_executable"]
        .as_str()
        .unwrap_or("freehand");
    let program = if interactive {
        // hc may have inherited a different PATH from the workflow client.
        use std::os::unix::fs::PermissionsExt;
        let path = crate::shipping::which(executable)
            .filter(|p| p.metadata().is_ok_and(|m| m.permissions().mode() & 0o111 != 0))
            .with_context(|| format!("Не найден исполняемый Microsoft FreeHand ({executable}). Установите freehand-ai, выполните freehand login или задайте freehand_executable в runtime.json"))?;
        std::path::absolute(path)?.to_string_lossy().into_owned()
    } else {
        executable.to_owned()
    };
    let mut args = vec![
        program,
        "--provider".into(),
        "openai-responses".into(),
        "--model".into(),
        s(r, "model").into(),
        "--effort".into(),
        s(r, "reasoning_effort").into(),
    ];
    let ending = if interactive {
        "Покажи результат в этом терминале. При вопросе сохрани block и checkpoint и дождись ответа."
    } else {
        args.push("-p".into());
        "При вопросе сохрани block и checkpoint и закончи ход. Итоговый ответ сохраняется в freehand.log."
    };
    args.push(format!("{}: Прочитай задание {}, рабочий план {} и контракт {} (один раз для той же версии в текущем окне). До действий прочитай описание проекта и его местные правила, а также AGENTS.md рабочего каталога {}. Выполни задание, сохраняй прогресс и результат штатной командой панели из assignment. {ending}",
        s(t,"id"), assignment.display(), assignment.with_file_name("plan.md").display(), c.program.join("docs/worker.md").display(), cwd.display()));
    Ok(args)
}

pub fn launch(c: &Context, id: &str, cwd: &Path) -> Result<Value> {
    let mut child;
    {
        let _lock = c.lock()?;
        let mut t = c.task(s(&c.read(&c.run_file(id)?)?, "task"))?;
        let mut r = c.current(&t, id)?;
        ensure!(
            r["status"] == "launching" && r["agent_start_intent"].is_null(),
            "Старт FreeHand уже начат или остановлен"
        );
        validate(&r)?;
        let dir = c.run_file(id)?.parent().unwrap().to_path_buf();
        let assignment = dir.join("assignment.md");
        store::atomic(
            &assignment,
            crate::lifecycle::assignment_text(c, &r, &t)?.as_bytes(),
        )?;
        let argv = argv(c, &r, &t, cwd, &assignment)?;
        let executable = &argv[0];
        let lease = external::ProcessLease::create(&dir.join("freehand.lock"))?;
        let log = fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(dir.join("freehand.log"))?;
        r["cwd"] = json!(cwd);
        r["launch_argv"] = json!(argv);
        r["freehand_lease"] = json!(dir.join("freehand.lock"));
        r["freehand_log"] = json!(dir.join("freehand.log"));
        r["agent_start_intent"] = json!(true);
        c.update(&mut r, &mut t)?;
        let mut cmd = Command::new(executable);
        cmd.args(&argv[1..])
            .current_dir(cwd)
            .stdin(Stdio::null())
            .stdout(log.try_clone()?)
            .stderr(log);
        for key in [
            "HERDR_ENV",
            "HERDR_SOCKET_PATH",
            "HERDR_PANE_ID",
            "HERDR_TAB_ID",
            "HERDR_WORKSPACE_ID",
            "CODEX_THREAD_ID",
        ] {
            cmd.env_remove(key);
        }
        lease.inherit(&mut cmd);
        child = match cmd.spawn() {
            Ok(child) => child,
            Err(error) => {
                r["freehand_spawn_rejected"] = json!(true);
                r["error"] = json!(format!(
                    "Не удалось запустить Microsoft FreeHand ({executable}): {error}. Установите freehand-ai и выполните freehand login на машине исполнителя; путь задаётся runtime.json/freehand_executable"
                ));
                r["status"] = json!("launch_failed");
                t["status"] = json!("blocked");
                c.update(&mut r, &mut t)?;
                anyhow::bail!("{}", s(&r, "error"));
            }
        };
        r["freehand_pid"] = json!(child.id());
        r["freehand_identity"] = json!(external::identity(child.id() as i64));
        r["agent_start_completed"] = json!(true);
        r["status"] = json!("running");
        c.update(&mut r, &mut t)?;
    }
    // The launcher supervises one headless turn; the child owns a separate lease
    // so killing this launcher cannot permit a duplicate worker.
    let status = child
        .wait()
        .context("Не удалось получить исход FreeHand; повтор запрещён до проверки process lease")?;
    let _lock = c.lock()?;
    let mut r = c.read(&c.run_file(id)?)?;
    let mut t = c.task(s(&r, "task"))?;
    r["freehand_exit"] =
        json!({"code": status.code(), "success": status.success(), "at": store::now()});
    if t["active_run"] == r["id"] && ["running", "launching"].contains(&s(&r, "status")) {
        r["status"] = json!(if status.success() {
            "interrupted"
        } else {
            "launch_failed"
        });
        r["error"] = json!(format!(
            "FreeHand завершился ({status}); {}. Смотрите freehand.log: {}. Проверьте freehand status и при необходимости выполните freehand login; секреты не передавайте панели",
            if status.success() {
                "результат через finish не сдан"
            } else {
                "ошибка CLI или провайдера"
            },
            s(&r, "freehand_log")
        ));
        t["status"] = json!("blocked");
    }
    // A worker's block/finish or the operator's interrupt is authoritative.
    if t["active_run"] == r["id"] {
        c.update(&mut r, &mut t)?;
    } else {
        c.save(&c.run_file(id)?, &r)?;
    }
    Ok(json!({"run":id,"status":r["status"],"freehand":inspect(&r)}))
}
