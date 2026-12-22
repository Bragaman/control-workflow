//! Completion problems use the existing notice store, with one record per run.
//! Reconciliation observes saved stages and process identity; it never retries work.
use crate::{args::s, config::Context, external, store::now};
use anyhow::Result;
use serde_json::{Value, json};

const STAGES: [&str; 4] = [
    "git_completion",
    "worktree_cleanup",
    "cleanup",
    "temporary_cleanup",
];

fn file(c: &Context, r: &Value) -> Result<std::path::PathBuf> {
    c.path(
        "notifications",
        &format!("notice-completion-{}", s(r, "id")),
    )
}

fn stages(r: &Value) -> Value {
    STAGES
        .iter()
        .map(|name| ((*name).to_owned(), r[*name]["status"].clone()))
        .collect()
}

pub(crate) fn stage_error(phase: &Value) -> String {
    let mut details = Vec::new();
    if let Some(error) = phase["error"].as_str() {
        details.push(error.to_owned());
    }
    for item in phase["items"].as_array().into_iter().flatten() {
        if item["status"] == "failed" {
            details.push(format!(
                "{}: {}",
                s(item, "run"),
                item["error"].as_str().unwrap_or("причина не сохранена")
            ));
        }
    }
    if details.is_empty() {
        details.push("причина не сохранена; требуется сверка этапа".into());
    }
    details.join("; ")
}

fn errors(t: &Value, r: &Value) -> Vec<String> {
    let mut errors = STAGES
        .iter()
        .filter(|name| {
            r[**name]["status"] == "failed"
                && !(t["status"] == "cancelled" && **name == "git_completion")
        })
        .map(|name| format!("{name}: {}", stage_error(&r[*name])))
        .collect::<Vec<_>>();
    if let Some(error) = r["cleanup"]["desktop_layout_error"].as_str() {
        errors.push(format!("cleanup.desktop_layout: {error}"));
    }
    errors
}

fn finished(t: &Value, r: &Value) -> bool {
    ["done", "cancelled"].contains(&s(t, "status"))
        && r["cleanup"]["desktop_layout_error"].is_null()
        && ["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
        && ["completed", "unsupported"].contains(&s(&r["temporary_cleanup"], "status"))
        && STAGES.iter().all(|name| {
            !["failed", "pending", "running"].contains(&s(&r[*name], "status"))
                || (t["status"] == "cancelled" && *name == "git_completion")
        })
}

fn owns_request(request: &Value, t: &Value, r: &Value) -> bool {
    request.is_object()
        && (request["run"].is_null() || request["run"] == r["id"])
        && (request["task"].is_null() || request["task"] == t["id"])
}

fn target(v: &Value) -> Option<&str> {
    v.as_str().filter(|s| ["done", "cancelled"].contains(s))
}

fn save_problem(
    c: &Context,
    t: &Value,
    r: &Value,
    error: &str,
    command_target: Option<&str>,
) -> Result<Value> {
    let path = file(c, r)?;
    let mut notice = if path.exists() {
        c.read(&path)?
    } else {
        json!({"created_at":now()})
    };
    let request_path = c
        .run_file(s(r, "id"))?
        .with_file_name("completion-request.json");
    let request = if request_path.exists() {
        c.read(&request_path)?
    } else {
        Value::Null
    };
    let request_intent = if owns_request(&request, t, r) {
        json!({"token":request["token"],"target_status":request["target_status"]})
    } else {
        Value::Null
    };
    // Keep a failed synchronous command's intent over an older request. A new
    // request (including changed legacy intent) supersedes that saved command.
    let saved_target = if request_intent.is_null() || notice["request_intent"] == request_intent {
        target(&notice["target_status"])
    } else {
        None
    };
    let target_status = command_target
        .filter(|s| ["done", "cancelled"].contains(s))
        .or(saved_target)
        .or_else(|| target(&request_intent["target_status"]))
        .or_else(|| target(&t["status"]))
        .map(str::to_owned);
    notice["target_status"] = json!(target_status);
    notice["request_intent"] = request_intent;
    notice["kind"] = json!("completion_failure");
    notice["active"] = json!(true);
    notice["resolved_at"] = Value::Null;
    notice["task"] = t["id"].clone();
    notice["run"] = r["id"].clone();
    notice["title"] = json!(format!("Не завершено закрытие: {}", s(t, "id")));
    notice["error"] = json!(error.chars().take(2000).collect::<String>());
    notice["stages"] = stages(r);
    notice["next"] = json!(match target_status {
        Some(status) => format!(
            "Проверьте причину и принадлежность ресурсов {}. После устранения повторите complete {} --status {} --by {} по сохранённому поручению; просмотр ничего не повторяет",
            s(t, "id"),
            s(t, "id"),
            status,
            s(t, "reviewer")
        ),
        None => format!(
            "Цель закрытия {} неизвестна. Сверьте исходное поручение и completion-request.json, затем повторите complete {} с подтверждёнными --status и --by; просмотр ничего не повторяет",
            s(t, "id"),
            s(t, "id")
        ),
    });
    notice["body"] = json!(format!(
        "{}: {}. {}",
        s(t, "id"),
        s(&notice, "error"),
        s(&notice, "next")
    ));
    notice["channel"] = json!("workflow");
    notice["delivered"] = json!(false);
    c.save(&path, &notice)?;
    Ok(notice)
}

fn resolve(c: &Context, r: &Value) -> Result<()> {
    let path = file(c, r)?;
    if path.exists() {
        let mut notice = c.read(&path)?;
        if notice["active"] == true {
            notice["active"] = json!(false);
            notice["resolved_at"] = json!(now());
            c.save(&path, &notice)?;
        }
    }
    Ok(())
}

/// Called under the operation lock. Notice failures must not replace its result.
pub(crate) fn outcome(
    c: &Context,
    original: &Value,
    a: &Value,
    result: &Result<Value>,
) -> Result<()> {
    let t = c.task(s(original, "task"))?;
    if t["active_run"] != original["id"] {
        return Ok(());
    }
    let r = c.current(&t, s(original, "id"))?;
    match result {
        Err(e) => {
            save_problem(c, &t, &r, &format!("{e:#}"), a["status"].as_str())?;
        }
        Ok(v) if crate::lifecycle::failure(v) => {
            let error = if v["error"].is_string() {
                s(v, "error").to_owned()
            } else {
                errors(&t, &r).join("; ")
            };
            save_problem(
                c,
                &t,
                &r,
                if error.is_empty() {
                    "Остались незавершённые действия; см. результат complete"
                } else {
                    &error
                },
                a["status"].as_str(),
            )?;
        }
        Ok(v) if v["status"] != "completion_requested" => resolve(c, &r)?,
        _ => {}
    }
    Ok(())
}

fn active(c: &Context, r: &Value) -> Result<Option<Value>> {
    let path = file(c, r)?;
    if path.exists() {
        let notice = c.read(&path)?;
        if notice["active"] == true {
            return Ok(Some(notice));
        }
    }
    Ok(None)
}

/// Never wait for Git/cleanup while showing status. Reconcile only with the lock.
pub(crate) fn for_task(c: &Context, task: &str) -> Result<(Option<Value>, bool)> {
    let lock = c.try_lock()?;
    let t = c.task(task)?;
    let Some(run) = t["active_run"].as_str() else {
        return Ok((None, false));
    };
    let mut r = c.current(&t, run)?;
    if lock.is_none() {
        return active(c, &r).map(|notice| (notice, false));
    }
    let request_path = c.run_file(run)?.with_file_name("completion-request.json");
    let mut request_error = None;
    let mut request_live = false;
    let mut later_close = false;
    if request_path.exists() {
        let mut req = c.read(&request_path)?;
        // The current run's path binds legacy records; explicit mismatches are foreign.
        if owns_request(&req, &t, &r) {
            if ["pending", "running"].contains(&s(&req, "status"))
                && external::request_state(&req) == external::ProcessState::Absent
            {
                req["status"] = json!("interrupted");
                req["finished_at"] = json!(now());
                req["error"] = json!(
                    "Подтверждена остановка процесса фонового завершения; проверьте сохранённые этапы перед повтором complete"
                );
                c.save(&request_path, &req)?;
            }
            request_live = ["pending", "running"].contains(&s(&req, "status"));
            if ["failed", "interrupted"].contains(&s(&req, "status")) {
                request_error = Some(format!("completion-request: {}", req["error"]));
                later_close = chrono::DateTime::parse_from_rfc3339(s(&r["cleanup"], "at"))
                    .ok()
                    .zip(chrono::DateTime::parse_from_rfc3339(s(&req, "finished_at")).ok())
                    .is_some_and(|(closed, failed)| closed > failed);
            }
        }
    }
    // This is an observed view only. Never rewrite historical stages or requests.
    let mut observation_error = None;
    if !request_live
        && ["done", "cancelled"].contains(&s(&t, "status"))
        && ["closed", "no_tab"].contains(&s(&r["cleanup"], "status"))
        && ((r["temporary_cleanup"].is_null() && later_close)
            || (r["temporary_cleanup"]["status"] == "failed"
                && r["temporary_cleanup"]["items"].is_array()))
    {
        match crate::run_temp::task_data_absent(c, &t, &r["temporary_cleanup"]) {
            Ok(true) => r["temporary_cleanup"] = json!({"status":"completed"}),
            Ok(false) => observation_error = Some("Временные данные ещё существуют; нужен явный повтор complete после проверки владельца".to_owned()),
            Err(e) => observation_error = Some(format!("Отсутствие временных данных не подтверждено: {e:#}")),
        }
    }
    let mut errors = errors(&t, &r);
    if let Some(error) = observation_error {
        errors.push(error);
    }
    if !finished(&t, &r)
        && let Some(error) = request_error
    {
        errors.push(error);
    }
    if !errors.is_empty() {
        return save_problem(c, &t, &r, &errors.join("; "), None)
            .map(|notice| (Some(notice), false));
    }
    if !request_live && finished(&t, &r) {
        resolve(c, &r)?;
        return Ok((None, true));
    }
    if let Some(notice) = active(c, &r)? {
        return save_problem(c, &t, &r, s(&notice, "error"), None)
            .map(|notice| (Some(notice), false));
    }
    Ok((None, false))
}

pub(crate) fn attach(c: &Context, t: &mut Value) {
    match for_task(c, s(t, "id")) {
        Ok((notice, confirmed)) => {
            if let Some(notice) = notice {
                t["completion_problem"] = notice;
            }
            t["completion_reconciled"] = json!(confirmed);
        }
        Err(e) => {
            t["completion_problem"] = json!({"task":t["id"],"error":format!("Не удалось сверить закрытие: {e:#}"),"next":"Проверьте доступ к состоянию и уведомлениям; просмотр не повторяет завершение"})
        }
    }
}
