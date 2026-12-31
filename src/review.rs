mod changes;
mod preflight;
mod storage;

use crate::{
    args::{s, strings},
    config::Context,
    core, external,
    store::{self, key, now},
};
use anyhow::{Result, anyhow, bail, ensure};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
};
pub fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}
/// Python json.dumps(sort_keys=True, ensure_ascii=False), including separator spaces.
pub fn canonical(value: &Value) -> Vec<u8> {
    fn write(v: &Value, out: &mut String) {
        match v {
            Value::Array(a) => {
                out.push('[');
                for (i, v) in a.iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    write(v, out);
                }
                out.push(']');
            }
            Value::Object(o) => {
                out.push('{');
                let mut keys = o.keys().collect::<Vec<_>>();
                keys.sort();
                for (i, k) in keys.into_iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    out.push_str(&serde_json::to_string(k).unwrap());
                    out.push_str(": ");
                    write(&o[k], out);
                }
                out.push('}');
            }
            Value::Number(n) => {
                let raw = n.to_string();
                if raw.contains(['.', 'e', 'E']) {
                    let f = raw.parse::<f64>().unwrap();
                    out.push_str(&python_float(f));
                } else {
                    // Python decodes the integer token -0 as 0; float -0.0 keeps its sign.
                    out.push_str(if raw == "-0" { "0" } else { &raw });
                }
            }
            _ => out.push_str(&v.to_string()),
        }
    }
    let mut out = String::new();
    write(value, &mut out);
    out.into_bytes()
}
/// Python repr: shortest nearest decimal, ties to even; fixed for -4 <= exp < 16.
fn python_float(value: f64) -> String {
    if value.is_infinite() {
        return if value.is_sign_negative() {
            "-Infinity"
        } else {
            "Infinity"
        }
        .into();
    }
    if value == 0.0 {
        return if value.is_sign_negative() {
            "-0.0"
        } else {
            "0.0"
        }
        .into();
    }
    let mut buffer = ryu::Buffer::new();
    let repr = buffer.format_finite(value);
    let unsigned = repr.strip_prefix('-').unwrap_or(repr);
    let (mantissa, exponent) = unsigned
        .split_once('e')
        .map(|(m, e)| (m, e.parse::<i32>().unwrap()))
        .unwrap_or((unsigned, 0));
    let fraction = mantissa.split_once('.').map_or(0, |(_, f)| f.len() as i32);
    let mut digits = mantissa.replace('.', "").trim_start_matches('0').to_owned();
    let mut scale = exponent - fraction;
    while digits.ends_with('0') {
        digits.pop();
        scale += 1;
    }
    let exponent = digits.len() as i32 + scale - 1;
    let mut result = if (-4..16).contains(&exponent) {
        let point = digits.len() as i32 + scale;
        if point <= 0 {
            format!("0.{}{}", "0".repeat((-point) as usize), digits)
        } else if point >= digits.len() as i32 {
            format!("{}{}.0", digits, "0".repeat(point as usize - digits.len()))
        } else {
            let point = point as usize;
            format!("{}.{}", &digits[..point], &digits[point..])
        }
    } else {
        let mantissa = if digits.len() == 1 {
            digits
        } else {
            format!("{}.{}", &digits[..1], &digits[1..])
        };
        format!("{mantissa}e{exponent:+03}")
    };
    if value.is_sign_negative() {
        result.insert(0, '-');
    }
    result
}
fn absolute(path: &Path) -> Result<PathBuf> {
    Ok(if path.is_absolute() {
        path.into()
    } else {
        std::env::current_dir()?.join(path)
    })
}
fn capture(file: &Path, files: &mut Value, destination: Option<&Path>) -> Result<()> {
    let file = absolute(file)?;
    let name = file.to_string_lossy().to_string();
    if files.get(&name).is_some() {
        return Ok(());
    }
    let meta = fs::symlink_metadata(&file)?;
    let (kind, data) = if meta.file_type().is_symlink() {
        (
            "symlink",
            fs::read_link(&file)?
                .as_os_str()
                .as_encoded_bytes()
                .to_vec(),
        )
    } else {
        ensure!(meta.is_file(), "Неподдерживаемый артефакт: {name}");
        ("file", fs::read(&file)?)
    };
    let key = digest(name.as_bytes());
    files[&name] = json!({"sha256":digest(&data),"mode":meta.permissions().mode()&0o7777,"kind":kind,"blob":format!("blobs/{key}")});
    if let Some(dir) = destination {
        store::atomic(&dir.join("blobs").join(key), &data)?;
    }
    Ok(())
}
fn artifact(file: &Path, files: &mut Value, dest: Option<&Path>) -> Result<()> {
    let meta = fs::symlink_metadata(file)?;
    if meta.is_dir() && !meta.file_type().is_symlink() {
        let mut entries = fs::read_dir(file)?
            .map(|e| Ok(e?.path()))
            .collect::<Result<Vec<_>>>()?;
        entries.sort();
        for p in entries {
            artifact(&p, files, dest)?;
        }
    } else {
        capture(file, files, dest)?;
    }
    Ok(())
}
/// Compare storage locations, preserving the snapshot's final-symlink semantics.
/// Include future service files: a directory must not become stale when they appear.
pub fn validate_artifacts(c: &Context, r: &Value) -> Result<()> {
    let state = c.run_file(s(r, "id"))?;
    let dir = crate::config::location(state.parent().unwrap())?;
    for value in strings(&r["review_artifacts"]) {
        let path = crate::config::absolute(&value)?;
        let is_directory = match fs::symlink_metadata(&path) {
            Ok(meta) => meta.is_dir(),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
            Err(e) => return Err(e.into()),
        };
        let normalized = if is_directory {
            crate::config::location(&path)?
        } else if let Some(name) = path.file_name() {
            crate::config::location(path.parent().unwrap())?.join(name)
        } else {
            crate::config::location(&path)?
        };
        ensure!(
            normalized != c.root.join(storage::INDEX),
            "Индекс ревью изменяется при создании снимка. Передайте отдельную копию"
        );
        let temporary = c.root.join("workflow-temp");
        ensure!(
            !(normalized.starts_with(&temporary)
                || is_directory && temporary.starts_with(&normalized)),
            "Временные данные не могут быть артефактом ревью. Сохраните постоянный результат в runs"
        );
        for name in [
            "state.json",
            "launcher.log",
            "agent-review.json",
            "completion-request.json",
            "completion-request.log",
            "git-completion.json",
            "worktree-cleanup.json",
            "git-completion.md",
            "reviewer-pane-cleanup.json",
            "workflow-temp.json",
            "agent-review-error.json",
        ] {
            let service = dir.join(name);
            ensure!(
                normalized != service && !(is_directory && service.starts_with(&normalized)),
                "Артефакт ревью {} включает изменяемый служебный путь {} текущего run; сохраните отдельную неизменяемую копию и передайте её через --artifact",
                path.display(),
                service.display()
            );
        }
    }
    Ok(())
}
pub fn snapshot(c: &Context, t: &Value, r: &Value, destination: Option<&Path>) -> Result<Value> {
    collect_snapshot(c, t, r, destination, None, None)
}

pub fn check_submission(c: &Context, t: &Value, r: &Value, report: &str) -> Result<Value> {
    let enabled = t["agent_review_policy"] != "off";
    if enabled {
        let candidate = collect_snapshot(c, t, r, None, None, Some(report))?;
        preflight::check_inputs(c, r, &candidate, false, Some(report))?;
    }
    Ok(json!({"checked":"report","review_inputs_checked":enabled,"submitted":false}))
}

fn collect_snapshot(
    c: &Context,
    t: &Value,
    r: &Value,
    destination: Option<&Path>,
    bound: Option<&Value>,
    preview: Option<&str>,
) -> Result<Value> {
    let mut files = json!({});
    let dir = c.run_file(s(r, "id"))?.parent().unwrap().to_path_buf();
    capture(&dir.join("assignment.md"), &mut files, destination)?;
    let result = dir.join("result.md");
    if let Some(report) = preview {
        files[result.to_string_lossy().as_ref()] =
            json!({"kind":"file","sha256":digest(report.as_bytes())});
    } else {
        capture(&result, &mut files, destination)?;
    }
    if !r["initial_plan"].is_null() {
        let path = dir.join("plan.initial.md");
        capture(&path, &mut files, destination)?;
        let item = &files[path.to_string_lossy().as_ref()];
        ensure!(
            item["kind"] == "file" && item["sha256"] == r["initial_plan"]["sha256"],
            "Нарушена целостность plan.initial.md"
        );
    }
    let project = c.read(&c.path("projects", s(t, "project"))?)?;
    for value in strings(&r["review_artifacts"]) {
        if preview.is_some() && Path::new(&value) == result {
            continue;
        }
        if bound.is_some() && preflight::removed_input(r, Path::new(&value))? {
            continue;
        }
        artifact(Path::new(&value), &mut files, destination)?;
    }
    ensure!(
        t["code"] != true || r["worktrees"].as_array().is_some_and(|a| !a.is_empty()),
        "Для кодового результата отсутствуют worktree"
    );
    let mut repos = vec![];
    for item in r["worktrees"].as_array().into_iter().flatten() {
        let wt = Path::new(s(item, "path"));
        for parent in wt.ancestors() {
            if parent.join("AGENTS.md").is_file() {
                capture(&parent.join("AGENTS.md"), &mut files, destination)?;
            }
        }
        // Publication changes HEAD, base and diff. Reuse those fields only
        // for the bound repository. Rescan every surviving tree and artifact.
        if let Some(verified) = bound {
            let manifest = &verified["manifest"];
            let repo = &manifest["repositories"][repos.len()];
            ensure!(
                repo["path"] == item["path"] && repo["repository"] == item["repository"],
                "Состав рабочих деревьев изменился после ревью"
            );
            repos.push(repo.clone());
            if preflight::removed_input(r, wt)? {
                for (name, entry) in manifest["files"].as_object().unwrap() {
                    if Path::new(name).starts_with(wt) {
                        files[name] = entry.clone();
                    }
                }
                continue;
            }
        }
        let git = |args: &[&str]| -> Result<String> {
            let mut argv = vec!["git", "-C", s(item, "path")];
            argv.extend_from_slice(args);
            external::command(&argv)
        };
        let names = git(&[
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ])?;
        let mut names = names
            .split('\0')
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>();
        names.sort();
        names.dedup();
        for name in names {
            let file = wt.join(name);
            if fs::symlink_metadata(&file).is_ok() {
                capture(&file, &mut files, destination)?;
            }
        }
        if bound.is_none() {
            let head = git(&["rev-parse", "HEAD"])?.trim().to_string();
            let base = git(&[
                "merge-base",
                &head,
                item["main_branch"].as_str().unwrap_or("main"),
            ])?
            .trim()
            .to_string();
            repos.push(json!({"path":wt,"repository":item["repository"],"head":head,"base":base,"status":git(&["status","--porcelain=v1","--untracked-files=all"])? ,"diff":git(&["diff","--binary",&base,"--"])?}));
        }
    }
    for name in [
        "worker.md",
        "worker-operations.md",
        "worker-result.md",
        "planning.md",
        "agent-review.md",
    ] {
        let file = c.program.join("docs").join(name);
        if file.exists() {
            capture(&file, &mut files, destination)?;
        }
    }
    if let Some(folder) = r["cwd"].as_str().or(project["cwd"].as_str()) {
        for parent in Path::new(folder).ancestors() {
            for name in ["AGENTS.md", "CLAUDE.md"] {
                let file = parent.join(name);
                if file.is_file() {
                    capture(&file, &mut files, destination)?;
                }
            }
        }
    }
    let mut task = json!({});
    for k in ["id", "title", "goal", "acceptance", "code", "project"] {
        task[k] = t[k].clone();
    }
    core::copy_task_context(t, &mut task);
    let mut manifest = json!({"submission":r["result_revision"].as_u64().unwrap_or(0),"task":task,"files":files,"repositories":repos,"boundaries":"Git: tracked и untracked без ignored; внешнее состояние проверяется на момент наблюдения. No-code: только result.md и явно переданные --artifact; секреты не включать."});
    manifest["project"] = project;
    let mut frozen = json!({"version":digest(&canonical(&manifest))});
    frozen["manifest"] = manifest;
    Ok(frozen)
}
fn verify(c: &Context, a: &Value) -> Result<Value> {
    let file = Path::new(s(a, "snapshot"));
    let parent = file
        .parent()
        .ok_or_else(|| anyhow!("Нет каталога снимка"))?;
    ensure!(
        file.symlink_metadata()?.is_file() && fs::canonicalize(file)? == file,
        "Неверный путь снимка {}",
        file.display()
    );
    let frozen = c.read(file)?;
    ensure!(
        frozen["version"] == a["version"]
            && digest(&canonical(&frozen["manifest"])) == s(a, "version"),
        "Повреждён манифест снимка {}",
        file.display()
    );
    for item in frozen["manifest"]["files"]
        .as_object()
        .ok_or_else(|| anyhow!("Нет files"))?
        .values()
    {
        storage::read(parent, item)?;
    }
    Ok(frozen)
}
pub fn verify_publication_binding(c: &Context, r: &Value) -> Result<Value> {
    let binding = &r["accepted_review"];
    ensure!(
        binding["id"].is_string() && binding["submission"] == r["result_revision"],
        "Нет подтверждённой связи принятого результата с ревью (legacy)"
    );
    let data = load(c, r)?;
    let last = data["attempts"]
        .as_array()
        .and_then(|v| v.last())
        .ok_or_else(|| anyhow!("Нет принятого ревью"))?;
    ensure!(
        last["id"] == binding["id"]
            && last["version"] == binding["version"]
            && last["status"] == "passed",
        "Связь принятого ревью повреждена"
    );
    let accepted = verify(c, last)?;
    let saved = binding["publication"]["repositories"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет публикации"))?;
    let published = r["git_completion"]["repositories"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет публикации"))?;
    ensure!(
        r["git_completion"]["status"] == "completed"
            && saved.len() == published.len()
            && saved.iter().zip(published).all(|(a, b)| [
                "path",
                "repository",
                "commit",
                "main_commit",
                "remote_commit",
                "mode",
                "published"
            ]
            .iter()
            .all(|k| a[k] == b[k])),
        "Связь с публикацией повреждена"
    );
    Ok(accepted)
}

fn review_file(c: &Context, r: &Value) -> Result<PathBuf> {
    Ok(c.run_file(s(r, "id"))?.with_file_name("agent-review.json"))
}
fn load(c: &Context, r: &Value) -> Result<Value> {
    let file = review_file(c, r)?;
    if !file.exists() {
        return Ok(json!({"attempts":[]}));
    }
    let mut data = c.read(&file)?;
    if let Some(a) = data["attempts"].as_array_mut().and_then(|a| a.last_mut())
        && a["status"] == "running"
        && chrono::DateTime::parse_from_rfc3339(s(a, "deadline"))?.with_timezone(&chrono::Utc)
            <= chrono::Utc::now()
    {
        a["status"] = json!("failed");
        a["conclusion"] = json!("Истёк срок subagent; требуется новый запрос");
        a["finished_at"] = json!(now());
        c.save(&file, &data)?;
    }
    Ok(data)
}

// Shared with review-show: archived runs use the accepted publication binding,
// because their original worktree may have already been removed.
fn observed_snapshot(c: &Context, t: &Value, r: &Value) -> Result<(Value, bool)> {
    let archived = t["status"] == "done" && r["status"] == "done";
    let version = if archived {
        ensure!(
            t["accepted"]["by"].is_string() && t["accepted"]["by"] == t["reviewer"],
            "Нет подтверждённой приёмки"
        );
        verify_publication_binding(c, r)?
    } else {
        let mut current = snapshot(c, t, r, None)?;
        // An approval can appear outside the frozen set after a verdict.
        // Keep the historical version intact and explain why it cannot be used.
        if let Err(error) = preflight::check(c, r, &current) {
            current["evidence_error"] = json!(error.to_string());
        }
        current
    };
    Ok((version, archived))
}

// Failed/corrupted attempts may still be inspected and explicitly retried.
// A broken passed snapshot must never become eligible for reuse.
fn comparison(c: &Context, r: &Value, a: &Value, fresh: &Value) -> Result<Value> {
    match changes::compare(c, r, a, fresh) {
        Err(e) if a["status"] != "passed" => Ok(
            json!({"review":a["id"],"from":a["version"],"to":fresh["version"],"reasons":["technical_failure"],"error":e.to_string()}),
        ),
        result => result,
    }
}

fn attempt_stale(r: &Value, a: &Value, last: &Value, version: &Value, archived: bool) -> bool {
    *version != a["version"]
        && (archived
            || r["published_review_version"] != *version
            || r["published_review"]["id"] != a["id"]
            || r["published_review"]["version"] != a["version"]
            || r["published_review"]["submission"] != r["result_revision"]
            || last["id"] != a["id"])
}

// New attempts for pre-revision runs use submission zero. An unnumbered
// attempt itself is not evidence that it belongs to the current submission.
fn current_submission(r: &Value, a: &Value) -> bool {
    let revision = if r["result_revision"].is_null() {
        Some(0)
    } else {
        r["result_revision"].as_u64()
    };
    revision.is_some() && a["submission"].as_u64() == revision
}

// Distinguish an unrequested review from a failed request or an older submission.
fn latest_attempt<'a>(
    c: &Context,
    t: &Value,
    r: &Value,
    data: &'a Value,
) -> Result<Option<&'a Value>> {
    let attempts = data["attempts"]
        .as_array()
        .ok_or_else(|| anyhow!("Некорректный журнал ревью"))?;
    let last = attempts.last();
    let revision = r["result_revision"].as_u64();
    let current_attempt = last.is_some_and(|a| current_submission(r, a));
    if !current_attempt {
        let error_file = review_file(c, r)?.with_file_name("agent-review-error.json");
        if error_file.exists() {
            let error = c.read(&error_file)?;
            let error_revision = error["submission"].as_u64();
            if error_revision.is_none() || revision.is_none() {
                bail!(
                    "Ошибка запроса ревью не привязана к сдаче (legacy): {}",
                    s(&error, "error")
                );
            }
            if error_revision == revision {
                bail!(
                    "Не удалось запросить ревью текущей сдачи: {}",
                    s(&error, "error")
                );
            }
        }
        if last.is_some() {
            bail!(
                "Нет подтверждённой попытки ревью текущей сдачи; проверьте историю и result_revision (возможно legacy)"
            );
        }
        if r["status"] == "done" && t["agent_review_policy"] == "auto" {
            bail!("Нет данных принятого ревью (legacy)");
        }
        return Ok(None);
    }
    Ok(last)
}

/// Observe only the latest verdict without changing state or returning its history.
pub fn compact_status(c: &Context, t: &Value, r: &Value) -> Result<Value> {
    let file = review_file(c, r)?;
    let data = if file.exists() {
        c.read(&file)?
    } else {
        json!({"attempts": []})
    };
    let Some(a) = latest_attempt(c, t, r, &data)? else {
        return Ok(json!({"status":"not_requested"}));
    };
    let mut status = s(a, "status").to_owned();
    ensure!(
        [
            "pending",
            "running",
            "passed",
            "failed",
            "changes_requested"
        ]
        .contains(&status.as_str()),
        "Неизвестный статус ревью"
    );
    let timed_out = status == "running"
        && chrono::DateTime::parse_from_rfc3339(s(a, "deadline"))?.with_timezone(&chrono::Utc)
            <= chrono::Utc::now();
    if timed_out {
        status = "failed".to_owned();
    }
    if status == "passed" {
        verify(c, a)?;
    }
    let mut delta = Value::Null;
    let (stale, freshness_error) = match observed_snapshot(c, t, r) {
        Ok((fresh, archived)) => {
            delta = comparison(c, r, a, &fresh)?;
            (
                Some(
                    fresh["evidence_error"].is_string()
                        || (attempt_stale(r, a, a, &fresh["version"], archived)
                            && delta["transport_only"] != true),
                ),
                Value::Null,
            )
        }
        Err(e) if status == "passed" => return Err(e),
        Err(e) => (None, crate::core::bounded(&json!(e.to_string()))),
    };
    if status == "passed" && stale == Some(true) {
        status = "stale".to_owned();
    }
    let next = if t["status"] == "review"
        && r["status"] == "review"
        && (status == "failed" || (t["agent_review_policy"] == "auto" && stale == Some(false)))
    {
        let cycles = if status == "changes_requested" {
            task_automatic_returns(c, r, &data)?
        } else {
            0
        };
        let failed = json!({"status":"failed"});
        handoff(c, t, r, if timed_out { &failed } else { a }, cycles)["next"].clone()
    } else {
        Value::Null
    };
    let findings = a["result"]["findings"].as_array();
    let shown = findings
        .into_iter()
        .flatten()
        .take(3)
        .map(crate::core::bounded)
        .collect::<Vec<_>>();
    Ok(
        json!({"next":next,"status":status,"id":a["id"],"observed_at":a["finished_at"].as_str().or_else(|| a["created_at"].as_str()),"source":file,
            "error": if timed_out { json!("Истёк срок subagent; требуется новый запрос") } else if ["failed", "changes_requested"].contains(&status.as_str()) { crate::core::bounded(if a["conclusion"].is_string() { &a["conclusion"] } else { &a["result"]["conclusion"] }) } else { Value::Null },
            "changes":delta,"retry_reasons":a["retry"]["reasons"],"findings":shown,"findings_truncated":findings.is_some_and(|v| v.len() > 3),"stale":stale,"freshness_error":freshness_error}),
    )
}

const MAX_AUTOMATIC_RETURNS: usize = 5;
pub(super) const REQUEST_REVIEW: &str = "Запросить агентское ревью через review-request";

fn handoff(c: &Context, t: &Value, r: &Value, a: &Value, cycles: usize) -> Value {
    let states = (s(t, "status"), s(r, "status"));
    let continuation =
        !a["continuation_user_requested_at"].is_null() && a["feedback_target_run"] != r["id"];
    let action = match s(a, "status") {
        _ if matches!(states, ("cancelled", _) | (_, "cancelled")) => "cancelled",
        _ if matches!(states, ("blocked", _) | (_, "blocked")) => "answer_question",
        _ if r["status"] == "interrupted" || continuation => "check_continuation",
        "passed" if states == ("done", "done") && a["stale"] != true => "present_result",
        _ if !matches!(states, ("review" | "running", "review" | "running")) => "check_state",
        "failed" | "changes_requested" if !a["feedback_delivered"].is_null() => "continue_revision",
        "failed" | "changes_requested"
            if !a["feedback_started"].is_null() && states != ("running", "running") =>
        {
            "resume_feedback"
        }
        "failed" | "changes_requested" if !a["feedback_started"].is_null() => "deliver_feedback",
        _ if states != ("review", "review") => "check_state",
        "pending" | "passed" if a["stale"] == true => "refresh_review",
        "not_requested" => "request_review",
        "pending" => "run_independent_review",
        "running" => "wait_for_reviewer",
        "passed" if a["stale"] != true => "present_result",
        "changes_requested" if a["stale"] != true && cycles < MAX_AUTOMATIC_RETURNS => {
            "fix_findings"
        }
        "changes_requested" => "ask_user",
        _ => "report_review_failure",
    };
    json!({
        "ready_for_user": action == "present_result",
        "action": action,
        "instructions": c.program.join("docs/agent-review.md"),
        "automatic_returns_remaining": MAX_AUTOMATIC_RETURNS.saturating_sub(cycles),
        "next": match action {
            "request_review" => REQUEST_REVIEW,
            "cancelled" => "Задача отменена. Сверь сохранённые материалы и состояние очистки.",
            "answer_question" => "Сверь вопрос запуска в questions.json. После ответа заново проверь состояние ревью и доставку замечаний.",
            "check_continuation" => "Сверь checkpoint, поручение пользователя и запуск, которому адресовано продолжение. Не отправляй сообщение прежнему исполнителю.",
            "check_state" => "Сверь статусы задачи и запуска по полному run и docs/agent-review.md.",
            "resume_feedback" => "Повтори review-feedback для завершения подготовки возврата. Затем проверь доставку.",
            "continue_revision" => "Возврат доставлен. Сверь прогресс исходного исполнителя до повторного finish.",
            "deliver_feedback" => "Сверь сохранённый возврат и доставку исходному исполнителю. Подтверди review-feedback --delivered после доставки.",
            "refresh_review" => "Снимок устарел. Сверь комплект и обнови запрос через review-request до claim.",
            "wait_for_reviewer" => "Дождись назначенного проверяющего, не запускай второго.",
            "ask_user" if a["stale"] == true => "Замечания устарели. Для возврата нужно отдельное решение пользователя.",
            "ask_user" => "Исчерпаны пять автоматических возвратов. Сверь остаток явного разрешения. Если его нет, предложи один цикл, до согласованного числа циклов или остановку. Каждый разрешённый возврат учти через review-feedback --user-requested.",
            "fix_findings" => "Подготовь review-feedback, подтверди доставку, исправь замечания в том же запуске и повтори finish.",
            "present_result" => "Покажи результат и заключение. Complete выполняется только по поручению пользователя.",
            "report_review_failure" => "Сообщи об ошибке. Возобновление требует отдельного решения пользователя.",
            _ => "В текущем ходе закрепи pending, запусти свежий независимый subagent без истории переписки и сохрани заключение."
        }
    })
}

pub fn finish_handoff(c: &Context, t: &Value, r: &Value, a: &Value) -> Result<Value> {
    Ok(handoff(
        c,
        t,
        r,
        a,
        task_automatic_returns(c, r, &load(c, r)?)?,
    ))
}

fn task_automatic_returns(c: &Context, r: &Value, current: &Value) -> Result<usize> {
    let mut count = automatic_returns(current);
    for other in c.runs()? {
        if other["task"] == r["task"] && other["id"] != r["id"] {
            let file = review_file(c, &other)?;
            if file.try_exists()? {
                count += automatic_returns(&c.read(&file)?);
            }
        }
    }
    Ok(count)
}

fn automatic_returns(data: &Value) -> usize {
    data["attempts"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|a| {
            (!a["feedback_started"].is_null()
                || !a["feedback_delivered"].is_null()
                || !s(a, "feedback_message").is_empty())
                && a["feedback_user_requested"] != true
        })
        .count()
}

pub(crate) fn foreground_identity(c: &Context, r: &Value, pane: &str) -> Result<Value> {
    process_identity(c, r, pane, false)
}

// Legacy reviewer panes can contain a shell after the agent has exited.
pub(crate) fn process_identity(
    c: &Context,
    r: &Value,
    pane: &str,
    allow_shell: bool,
) -> Result<Value> {
    let info = c.herdr(
        &["pane", "process-info", "--pane", pane],
        r["herdr_session"].as_str(),
    )?;
    let process = &info["process_info"];
    let group = process["foreground_process_group_id"].as_i64().unwrap_or(0);
    let members = process["foreground_processes"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет списка foreground процессов"))?;
    ensure!(
        process["pane_id"] == pane
            && group > 0
            && (allow_shell || process["shell_pid"] != group)
            && members.iter().any(|p| p["pid"] == group),
        "Не подтверждён foreground процесс ревьюера"
    );
    let mut ids = members
        .iter()
        .map(|p| p["pid"].as_i64().unwrap_or(0))
        .collect::<Vec<_>>();
    ids.sort_unstable();
    ids.dedup();
    let processes = ids
        .into_iter()
        .map(|pid| {
            let identity = external::identity(pid)
                .ok_or_else(|| anyhow!("Не подтверждена идентичность foreground процесса"))?;
            Ok(json!({"pid":pid,"identity":identity}))
        })
        .collect::<Result<Vec<_>>>()?;
    Ok(json!({"group":group,"processes":processes}))
}

/// A new run must not silently discard the last unresolved verdict of an older run.
pub fn guard_prior_verdicts(c: &Context, r: &Value) -> Result<()> {
    for old in c.runs()? {
        if old["task"] != r["task"] || old["id"] == r["id"] {
            continue;
        }
        let data = load(c, &old)?;
        if let Some(a) = data["attempts"].as_array().and_then(|v| v.last())
            && ["changes_requested", "failed"].contains(&s(a, "status"))
            && a["feedback_started"].is_null()
            && a["feedback_delivered"].is_null()
            && s(a, "feedback_message").is_empty()
        {
            bail!(
                "Не обработано заключение {} запуска {}; нужно явное разрешение через review-feedback --run {} --id {} --user-requested",
                s(a, "id"),
                s(&old, "id"),
                s(&old, "id"),
                s(a, "id")
            );
        }
    }
    Ok(())
}

pub fn guard_restart(c: &Context, t: &Value) -> Result<()> {
    guard_prior_verdicts(c, &json!({"task": t["id"], "id": ""}))
}

pub fn request(c: &Context, t: &Value, r: &Value, user_requested: bool) -> Result<Value> {
    ensure!(
        t["agent_review_policy"] != "off",
        "Агентское ревью отключено для задачи"
    );
    ensure!(
        t["status"] == "review" && r["status"] == "review",
        "Ревью доступно после finish"
    );
    validate_artifacts(c, r)?;
    let mut data = load(c, r)?;
    let fresh = snapshot(c, t, r, None)?;
    preflight::check(c, r, &fresh)?;
    let mut retry = Value::Null;
    if let Some(last) = data["attempts"].as_array_mut().unwrap().last_mut() {
        ensure!(
            last["status"] != "failed" || user_requested || last["feedback_user_requested"] == true,
            "После failed нужен новый явный запрос пользователя: review-request --user-requested"
        );
        if last["status"] == "running" {
            return Ok(last.clone());
        }
        retry = comparison(c, r, last, &fresh)?;
        if retry["transport_only"] == true {
            if last["instruction_audit"].is_null() {
                last["instruction_audit"] = json!([]);
            }
            let audit = last["instruction_audit"]
                .as_array_mut()
                .ok_or_else(|| anyhow!("Повреждён аудит инструкций"))?;
            if !audit.contains(&retry) {
                audit.push(retry);
            }
            let response = last.clone();
            c.save(&review_file(c, r)?, &data)?;
            return Ok(response);
        }
        if last["status"] == "pending" {
            if last["version"] == fresh["version"] {
                return Ok(last.clone());
            }
            last["status"] = json!("failed");
            last["conclusion"] = json!("Снимок устарел до запуска");
            last["finished_at"] = json!(now());
        }
        ensure!(
            last["status"] != "changes_requested"
                || !last["feedback_started"].is_null()
                || last["version"] == fresh["version"],
            "Замечания не переданы на доработку; используйте review-feedback, при устаревшем снимке — с явным поручением пользователя"
        );
        if last["version"] == fresh["version"]
            && ["passed", "changes_requested"].contains(&s(last, "status"))
        {
            return Ok(last.clone());
        }
    }
    let id = key("review-");
    let dest = c
        .run_file(s(r, "id"))?
        .parent()
        .unwrap()
        .join("reviews")
        .join(&id);
    let frozen = snapshot(c, t, r, Some(&dest))?;
    preflight::check(c, r, &frozen)?;
    ensure!(
        frozen == fresh,
        "Результат изменился при создании снимка; повторите запрос"
    );
    c.save(&dest.join("snapshot.json"), &frozen)?;
    let packet = dest.join("packet.md");
    let history = if changes::prior_findings(data["attempts"].as_array().unwrap()).is_some() {
        "Открой --section changes и «Повторная проверка» в result.md. Если история недоступна, проверь весь текущий снимок с нуля."
    } else {
        ""
    };
    let packet_text = format!(
        r#"# Независимое ревью

`{} review-read --run {} --id {id}`. Сверь version и сохранённые правила проекта. В agent-review.md прочитай «Объём проверки», «Чтение снимка», «Состав пакета и проверки». {history}
Для распаковки снимка, сборки и тестов используй `{0} temp-exec --run {1} --slot {id} --scratch -- КОМАНДА`. Рабочий каталог команды — TMPDIR слота. Сохраняй в runs только итог проверки. Не размещай сборки и кэши в runs, reviews или reviewer-evidence.
Самостоятельно проверь task.goal, все task.acceptance, отчёт, изменения и соседние ветки. При сомнении открой полные правила снимка. Не правь материалы. При нехватке обязательных доказательств верни failed.

Верни JSON с version из entry, status (passed|changes_requested|failed), conclusion и списками строк findings, suggestions, evidence (непустой), limitations. passed допустим без обязательных замечаний и не означает complete, merge или push.
"#,
        crate::lifecycle::entry_command(c),
        s(r, "id")
    );
    store::atomic(&packet, packet_text.as_bytes())?;
    let a = json!({"id":id,"retry":retry,"version":frozen["version"],"status":"pending","created_at":now(),"packet":packet,"snapshot":dest.join("snapshot.json"),"submission":r["result_revision"].as_u64().unwrap_or(0),"request_user_requested":user_requested});
    data["attempts"].as_array_mut().unwrap().push(a.clone());
    c.save(&review_file(c, r)?, &data)?;
    #[cfg(target_os = "linux")]
    if let Err(e) = storage::record(c, &dest, &frozen) {
        eprintln!("Снимок сохранён, индекс блоков ревью не обновлён: {e:#}");
    }
    Ok(a)
}
fn read_section(c: &Context, a: &Value, prior: &[Value], args: &Value) -> Result<Value> {
    let frozen = verify(c, a)?;
    let m = &frozen["manifest"];
    match s(args, "section") {
        "changes" => Ok(changes::review_guide(c, prior, &frozen)),
        "manifest" => Ok(frozen),
        "files" => Ok(m["files"].clone()),
        "diff" => {
            let index = args["repository"].as_u64().unwrap_or(u64::MAX) as usize;
            Ok(m["repositories"]
                .as_array()
                .and_then(|v| v.get(index))
                .ok_or_else(|| anyhow!("Нет такого репозитория в снимке"))?
                .clone())
        }
        "blob" => {
            let path = s(args, "path");
            let item = m["files"].get(path).ok_or_else(|| {
                anyhow!("Укажите --path из раздела files (исходный абсолютный путь)")
            })?;
            let dir = Path::new(s(a, "snapshot")).parent().unwrap();
            let stored = dir.join(s(item, "blob"));
            let content = String::from_utf8(storage::read(dir, item)?).ok();
            let mut out = item.clone();
            core::extend(
                &mut out,
                json!({"path":path,"content":content,"stored_path":stored}),
            );
            Ok(out)
        }
        _ => {
            let important = m["files"]
                .as_object()
                .unwrap()
                .iter()
                .filter(|(name, _)| {
                    Path::new(name)
                        .file_name()
                        .and_then(|s| s.to_str())
                        .is_some_and(|n| {
                            [
                                "assignment.md",
                                "plan.initial.md",
                                "user-decisions.md",
                                "result.md",
                                "AGENTS.md",
                                "CLAUDE.md",
                                "worker.md",
                                "worker-operations.md",
                                "worker-result.md",
                                "planning.md",
                                "agent-review.md",
                            ]
                            .contains(&n)
                        })
                })
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect::<serde_json::Map<_, _>>();
            let repos = m["repositories"]
                .as_array()
                .unwrap()
                .iter()
                .map(|r| {
                    let mut r = r.clone();
                    r.as_object_mut().unwrap().remove("diff");
                    r
                })
                .collect::<Vec<_>>();
            let mut entry = json!({"version":frozen["version"],"boundaries":m["boundaries"],"submission":m["submission"],"file_count":m["files"].as_object().unwrap().len(),"sections":["files","diff","blob","manifest","changes"],"snapshot":a["snapshot"]});
            entry["task"] = m["task"].clone();
            entry["files"] = Value::Object(important);
            entry["repositories"] = Value::Array(repos);
            Ok(entry)
        }
    }
}
pub fn handle(c: &Context, name: &str, args: &Value) -> Result<Value> {
    if name == "review-storage" {
        return storage::compact(c, args["apply"] == true);
    }
    let mut r = c.read(&c.run_file(s(args, "run"))?)?;
    let mut t = c.task(s(&r, "task"))?;
    if name == "review-release" {
        ensure!(
            !s(args, "evidence").trim().is_empty(),
            "Нужно доказательство закрытия ревьюера"
        );
        let mut history = load(c, &r)?;
        let a = history["attempts"]
            .as_array_mut()
            .and_then(|v| v.iter_mut().find(|a| a["id"] == args["id"]))
            .ok_or_else(|| anyhow!("Нет такой попытки ревью"))?;
        let unresolved_creation = a["terminal_intent"]["status"] == "creating"
            && a["owner"].is_null()
            && s(a, "actor").is_empty()
            && s(args, "actor").is_empty();
        ensure!(
            (a["actor"] == args["actor"] && !s(a, "actor").is_empty()) || unresolved_creation,
            "Не совпадает actor ревьюера"
        );
        ensure!(
            a["owner"]["kind"] != "terminal",
            "Терминального ревьюера закрывает complete после проверки Herdr"
        );
        if a["reviewer_cleanup"]["status"] != "closed" {
            a["reviewer_cleanup"] =
                json!({"status":"closed", "at":now(), "evidence":args["evidence"]});
        }
        if a["status"] == "running" {
            a["status"] = json!("failed");
            a["conclusion"] = json!("Ревьюер закрыт до заключения");
            a["finished_at"] = json!(now());
        }
        let result = a.clone();
        c.save(&review_file(c, &r)?, &history)?;
        return Ok(result);
    }
    let prior_run = t["active_run"] != r["id"];
    let interrupted_current =
        t["active_run"] == r["id"] && t["status"] == "ready" && r["status"] == "interrupted";
    if (prior_run || interrupted_current)
        && name == "review-feedback"
        && args["user_requested"] == true
    {
        ensure!(
            args["delivered"] != true,
            "Сначала зафиксируйте разрешение отдельно от подтверждения доставки"
        );
        let active = c.current(&t, s(&t, "active_run"))?;
        ensure!(
            (prior_run && active["status"] == "running") || interrupted_current,
            "Нет доступного запуска для продолжения"
        );
        let mut history = load(c, &r)?;
        let a = history["attempts"]
            .as_array_mut()
            .and_then(|v| v.last_mut())
            .ok_or_else(|| anyhow!("Нет заключения прежнего запуска"))?;
        ensure!(
            a["id"] == args["id"] && ["changes_requested", "failed"].contains(&s(a, "status")),
            "Нужно последнее незавершённое заключение прежнего запуска"
        );
        if a["continuation_user_requested_at"].is_null() {
            a["continuation_user_requested_at"] = json!(now());
        }
        if a["feedback_started"].is_null() {
            let prepared =
                !s(a, "feedback_message").is_empty() || !a["feedback_delivered"].is_null();
            a["feedback_started"] = json!(now());
            if !prepared {
                a["feedback_user_requested"] = json!(true);
            }
            a["feedback_target_run"] = if prior_run {
                active["id"].clone()
            } else {
                Value::Null
            };
            let target = if prior_run {
                "текущем"
            } else {
                "следующем"
            };
            if !prepared {
                a["feedback_message"] = json!(format!(
                    "{}: Продолжи по явному поручению пользователя в {target} запуске. Замечания: {}",
                    s(&t, "id"),
                    strings(&a["result"]["findings"]).join("; ")
                ));
            }
        }
        let result = a.clone();
        c.save(&review_file(c, &r)?, &history)?;
        return Ok(result);
    }
    // An explicit historical read never expires a lease or changes the current run.
    let historical = prior_run && name == "review-read" && args["id"].is_string();
    if !historical {
        c.current(&t, s(args, "run"))?;
    }
    if name == "review-request" {
        if !args["artifact"].is_null() {
            ensure!(
                t["status"] == "review" && t["agent_review_policy"] != "off",
                "Добавление артефактов доступно для разрешённого ревью"
            );
            let mut artifacts = strings(&r["review_artifacts"]);
            for p in strings(&args["artifact"]) {
                let p = crate::config::absolute(p)?.to_string_lossy().to_string();
                if !artifacts.contains(&p) {
                    artifacts.push(p);
                }
            }
            r["review_artifacts"] = json!(artifacts);
            validate_artifacts(c, &r)?;
            c.update(&mut r, &mut t)?;
        }
        return request(c, &t, &r, args["user_requested"] == true);
    }
    let mut data = if historical {
        ensure!(r["id"] == args["run"], "Неверный ID запуска");
        c.read(&review_file(c, &r)?)?
    } else {
        load(c, &r)?
    };
    if name == "review-show" {
        let mut view = data.clone();
        if args["latest"] == true {
            view["attempts"] = Value::Array(
                data["attempts"]
                    .as_array()
                    .unwrap()
                    .last()
                    .cloned()
                    .into_iter()
                    .collect(),
            );
        }
        let (fresh, archived) = observed_snapshot(c, &t, &r)?;
        for a in view["attempts"].as_array_mut().unwrap() {
            if a["status"] == "passed" {
                verify(c, a)?;
            }
            a["changes"] = comparison(c, &r, a, &fresh)?;
            a["stale"] = json!(
                fresh["evidence_error"].is_string()
                    || (a["changes"]["transport_only"] != true
                        && attempt_stale(
                            &r,
                            a,
                            data["attempts"]
                                .as_array()
                                .and_then(|v| v.last())
                                .unwrap_or(&Value::Null),
                            &fresh["version"],
                            archived
                        ))
            );
        }
        if t["agent_review_policy"] == "auto" {
            let not_requested = json!({"status":"not_requested"});
            let latest = match latest_attempt(c, &t, &r, &view) {
                Ok(Some(a)) => a,
                Ok(None) => &not_requested,
                Err(_) => &Value::Null,
            };
            view["handoff"] = handoff(c, &t, &r, latest, task_automatic_returns(c, &r, &data)?);
        }
        return Ok(view);
    }
    let attempts = data["attempts"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет attempts"))?;
    ensure!(!attempts.is_empty(), "Нет запроса ревью");
    let mut index = attempts.len() - 1;
    if name == "review-read" {
        if let Some(id) = args["id"].as_str() {
            index = attempts
                .iter()
                .position(|a| a["id"] == id)
                .ok_or_else(|| anyhow!("Нет такой попытки ревью"))?;
        }
        return read_section(c, &attempts[index], &attempts[..index], args);
    }
    if name == "review-feedback" && args["delivered"] == true {
        index = attempts
            .iter()
            .position(|a| a["id"] == args["id"])
            .unwrap_or(index);
    }
    let mut a = attempts[index].clone();
    ensure!(a["id"] == args["id"], "Ответ относится к другой попытке");
    if ["review-claim", "review-conclude"].contains(&name) {
        ensure!(
            t["status"] == "review" && r["status"] == "review",
            "Результат уже не ожидает ревью"
        );
    }
    match name {
        "review-terminal-create" => {
            ensure!(
                !crate::hc::enabled(&r),
                "Для hc используйте независимый subagent"
            );
            ensure!(
                a["status"] == "pending",
                "Терминал можно создать только для ожидающего ревью"
            );
            ensure!(
                a["owner"].is_null() && a["terminal_intent"].is_null(),
                "Терминал уже создан или исход создания неизвестен; нужна сверка"
            );
            ensure!(
                !r["herdr_namespace"].is_null()
                    && !s(&r, "pane").is_empty()
                    && !s(&r, "terminal_id").is_empty(),
                "Не подтверждён терминал исполнителя"
            );
            c.check_namespace(&r)?;
            let list = c.herdr(
                &["pane", "list", "--workspace", s(&r, "workspace")],
                r["herdr_session"].as_str(),
            )?;
            ensure!(
                list["panes"].as_array().is_some_and(|v| v
                    .iter()
                    .any(|p| p["pane_id"] == r["pane"]
                        && p["terminal_id"] == r["terminal_id"]
                        && p["tab_id"] == r["tab"])),
                "Терминал исполнителя не подтверждён"
            );
            a["terminal_intent"] = json!({"at":now(), "status":"creating"});
            data["attempts"][index] = a.clone();
            c.save(&review_file(c, &r)?, &data)?;
            let split = c.herdr(
                &[
                    "pane",
                    "split",
                    "--pane",
                    s(&r, "pane"),
                    "--direction",
                    "right",
                    "--cwd",
                    s(&r, "cwd"),
                    "--no-focus",
                ],
                r["herdr_session"].as_str(),
            )?;
            let p = &split["pane"];
            ensure!(
                !s(p, "pane_id").is_empty()
                    && !s(p, "terminal_id").is_empty()
                    && p["pane_id"] != r["pane"],
                "Herdr не подтвердил идентификаторы новой панели; нужна сверка"
            );
            a["owner"] = json!({"kind":"terminal", "run":r["id"], "namespace":r["herdr_namespace"], "workspace":r["workspace"], "tab":r["tab"], "pane":p["pane_id"], "terminal_id":p["terminal_id"]});
            a["terminal_intent"]["status"] = json!("created");
        }
        "review-claim" => {
            if a["status"] == "running" && a["actor"] == args["actor"] {
                return Ok(a);
            }
            ensure!(a["status"] == "pending", "Попытка уже занята или завершена");
            let fresh = snapshot(c, &t, &r, None)?;
            preflight::check(c, &r, &fresh)?;
            if fresh["version"] != a["version"] {
                a["status"] = json!("failed");
                a["conclusion"] = json!("Снимок устарел до запуска");
                data["attempts"][index] = a;
                c.save(&review_file(c, &r)?, &data)?;
                bail!("Снимок устарел до запуска");
            }
            if let Err(e) = verify(c, &a) {
                a["status"] = json!("failed");
                a["conclusion"] = json!(e.to_string());
                a["finished_at"] = json!(now());
                data["attempts"][index] = a;
                c.save(&review_file(c, &r)?, &data)?;
                bail!("Снимок повреждён: {e}");
            }
            a["status"] = json!("running");
            a["actor"] = args["actor"].clone();
            a["owner"] = if let Some(pane) = args["pane"].as_str() {
                ensure!(
                    a["terminal_intent"]["status"] == "created"
                        && a["owner"]["pane"] == pane
                        && a["owner"]["run"] == r["id"],
                    "Принадлежность pane не подтверждена созданием для этой попытки"
                );
                ensure!(
                    !r["herdr_namespace"].is_null() && pane != s(&r, "pane"),
                    "Не подтверждён namespace или pane совпадает с исполнителем"
                );
                c.check_namespace(&r)?;
                let list = c.herdr(
                    &["pane", "list", "--workspace", s(&r, "workspace")],
                    r["herdr_session"].as_str(),
                )?;
                let p = list["panes"]
                    .as_array()
                    .and_then(|v| v.iter().find(|p| p["pane_id"] == pane))
                    .ok_or_else(|| anyhow!("Pane ревьюера не найден в workspace запуска"))?;
                ensure!(
                    !s(p, "terminal_id").is_empty() && !s(p, "tab_id").is_empty(),
                    "Нет идентификатора терминала или таба ревьюера"
                );
                for other in c.runs()? {
                    ensure!(
                        other["id"] == r["id"]
                            || other["herdr_namespace"] != r["herdr_namespace"]
                            || other["pane"] != pane
                            || ["done", "cancelled"].contains(&s(&other, "status")),
                        "Pane принадлежит другому запуску"
                    );
                }
                ensure!(
                    a["owner"]["terminal_id"] == p["terminal_id"]
                        && a["owner"]["tab"] == p["tab_id"],
                    "Терминал ревьюера изменился после создания"
                );
                let live = c.herdr(
                    &["agent", "get", s(args, "actor")],
                    r["herdr_session"].as_str(),
                )?;
                let agent = &live["agent"];
                ensure!(
                    agent["name"] == args["actor"]
                        && agent["pane_id"] == pane
                        && agent["terminal_id"] == p["terminal_id"]
                        && agent["tab_id"] == p["tab_id"]
                        && !s(&agent["agent_session"], "value").is_empty(),
                    "Herdr не подтвердил идентичность агента в терминале ревьюера"
                );
                let mut owner = a["owner"].clone();
                owner["agent_session"] = agent["agent_session"].clone();
                owner["foreground"] = foreground_identity(c, &r, pane)?;
                owner
            } else {
                ensure!(
                    a["owner"].is_null(),
                    "Для созданного терминала укажите --pane"
                );
                json!({"kind":"subagent", "run":r["id"], "actor":args["actor"]})
            };
            a["started_at"] = json!(now());
            a["deadline"] = json!(
                (chrono::Utc::now()
                    + chrono::Duration::seconds(args["lease"].as_i64().unwrap_or(900)))
                .to_rfc3339()
            );
        }
        "review-conclude" => {
            ensure!(
                a["status"] == "running" && a["actor"] == args["actor"],
                "Нет активной аренды этого subagent"
            );
            if let Err(e) = verify(c, &a) {
                a["status"] = json!("failed");
                a["conclusion"] = json!(e.to_string());
                a["finished_at"] = json!(now());
                data["attempts"][index] = a;
                c.save(&review_file(c, &r)?, &data)?;
                bail!("Снимок повреждён: {e}");
            }
            let result = store::raw(Path::new(s(args, "result")))?;
            ensure!(
                result["version"] == a["version"],
                "Ответ не привязан к версии снимка"
            );
            ensure!(
                ["passed", "changes_requested", "failed"].contains(&s(&result, "status")),
                "Некорректный статус"
            );
            for k in ["findings", "suggestions", "evidence", "limitations"] {
                ensure!(
                    result[k]
                        .as_array()
                        .is_some_and(|v| v.iter().all(Value::is_string)),
                    "Ожидается список строк: {k}"
                );
            }
            ensure!(
                !s(&result, "conclusion").trim().is_empty()
                    && !result["evidence"].as_array().unwrap().is_empty(),
                "Нужны заключение и доказательства"
            );
            ensure!(
                result["status"] != "passed" || result["findings"].as_array().unwrap().is_empty(),
                "passed несовместим с обязательными замечаниями"
            );
            ensure!(
                result["status"] != "changes_requested"
                    || !result["findings"].as_array().unwrap().is_empty(),
                "Нужны конкретные замечания"
            );
            let stale = snapshot(c, &t, &r, None)
                .and_then(|v| {
                    preflight::check(c, &r, &v)?;
                    Ok(v)
                })
                .ok()
                .is_none_or(|v| v["version"] != a["version"]);
            a["status"] = if stale {
                json!("failed")
            } else {
                result["status"].clone()
            };
            a["result"] = result;
            a["finished_at"] = json!(now());
            if stale {
                a["conclusion"] = json!("Результат изменён во время ревью; заключение устарело");
            }
        }
        "review-feedback" => return feedback(c, &mut t, &mut r, data, index, a, args),
        _ => bail!("Неизвестная команда ревью"),
    }
    data["attempts"][index] = a.clone();
    c.save(&review_file(c, &r)?, &data)?;
    if name == "review-conclude" && t["agent_review_policy"] == "auto" {
        a["handoff"] = handoff(c, &t, &r, &a, task_automatic_returns(c, &r, &data)?);
        let title = match s(&a["handoff"], "action") {
            "present_result" => Some("Готово к приёмке"),
            "report_review_failure" => Some("Сбой агентского ревью"),
            "ask_user" => Some("Исчерпан лимит доработок"),
            _ => None,
        };
        if let Some(title) = title {
            core::notification(
                c,
                &format!("{title}: {}", s(&t, "title")),
                &a["result"].to_string(),
                Some(&r),
            )?;
        }
    }
    Ok(a)
}

/// Close only terminal reviewers created and identified by this program. A subagent
/// belongs to its spawning agent, so return an explicit handoff instead of guessing.
pub fn cleanup_reviewers(c: &Context, t: &Value) -> Result<Vec<Value>> {
    let all_runs = c.runs()?;
    let runs = all_runs
        .iter()
        .filter(|r| r["task"] == t["id"])
        .collect::<Vec<_>>();
    let mut pending = Vec::new();
    for r in &runs {
        let data = load(c, r)?;
        for a in data["attempts"].as_array().into_iter().flatten() {
            if a["reviewer_cleanup"]["status"] == "closed" {
                continue;
            }
            if a["terminal_intent"]["status"] == "creating" {
                pending.push(json!({"run":r["id"],"id":a["id"],"reason":"Исход создания терминала неизвестен; нужна сверка"}));
            } else if a["terminal_intent"]["status"] == "created"
                && a["owner"]["kind"] != "terminal"
            {
                pending.push(json!({"run":r["id"],"id":a["id"],"reason":"Запись терминала повреждена; нужна сверка"}));
            } else if !s(a, "actor").is_empty() && a["owner"]["kind"] != "terminal" {
                let known = a["owner"]["kind"] == "subagent"
                    && a["owner"]["run"] == r["id"]
                    && a["owner"]["actor"] == a["actor"];
                pending.push(json!({"run":r["id"],"id":a["id"],"actor":a["actor"],"reason":if known {"Ведущий агент должен проверить и остановить своего subagent, затем записать review-release"} else {"Принадлежность ревьюера неизвестна; нужна сверка до закрытия"}}));
            }
        }
    }
    if !pending.is_empty() {
        return Ok(pending);
    }
    for r in &runs {
        let mut data = load(c, r)?;
        let len = data["attempts"].as_array().map_or(0, Vec::len);
        for i in 0..len {
            let a = data["attempts"][i].clone();
            if a["reviewer_cleanup"]["status"] == "closed" || a["owner"]["kind"] != "terminal" {
                continue;
            }
            let owner = &a["owner"];
            ensure!(
                owner["run"] == r["id"]
                    && owner["namespace"] == r["herdr_namespace"]
                    && owner["workspace"] == r["workspace"]
                    && owner["pane"] != r["pane"]
                    && !s(owner, "terminal_id").is_empty(),
                "Не подтверждена принадлежность терминала ревьюера"
            );
            if let (Some(saved), Some(selected)) =
                (r["herdr_session"].as_str(), c.session.as_deref())
            {
                ensure!(
                    saved == selected,
                    "Используйте сохранённую сессию ревьюера: {saved}"
                );
            }
            c.check_namespace(r)?;
            for other in &all_runs {
                ensure!(
                    other["id"] == r["id"]
                        || other["herdr_namespace"] != r["herdr_namespace"]
                        || other["pane"] != owner["pane"]
                        || ["done", "cancelled"].contains(&s(other, "status")),
                    "Pane ревьюера используется другим запуском"
                );
            }
            let listed = c.herdr(
                &["pane", "list", "--workspace", s(owner, "workspace")],
                r["herdr_session"].as_str(),
            );
            let panes = match listed {
                Ok(v) => v["panes"]
                    .as_array()
                    .cloned()
                    .ok_or_else(|| anyhow!("Некорректный список pane ревьюера"))?,
                Err(e) if external::error_code(&e) == "workspace_not_found" => Vec::new(),
                Err(e) => return Err(e),
            };
            if let Some(p) = panes.iter().find(|p| p["pane_id"] == owner["pane"]) {
                ensure!(
                    std::env::var("HERDR_PANE_ID").ok().as_deref() != Some(s(owner, "pane")),
                    "Нельзя закрыть панель, из которой выполняется complete; повторите из другой панели"
                );
                ensure!(
                    p["terminal_id"] == owner["terminal_id"] && p["tab_id"] == owner["tab"],
                    "Терминал ревьюера изменился; чужая панель сохранена"
                );
                ensure!(
                    !s(&owner["agent_session"], "value").is_empty() && !s(&a, "actor").is_empty(),
                    "Агент в созданной панели не был подтверждён; нужна сверка"
                );
                let live = c
                    .herdr(
                        &["agent", "get", s(&a, "actor")],
                        r["herdr_session"].as_str(),
                    )
                    .map_err(|e| {
                        anyhow!("Не удалось подтвердить агента ревьюера; панель сохранена: {e}")
                    })?;
                let agent = &live["agent"];
                ensure!(
                    agent["name"] == a["actor"]
                        && agent["pane_id"] == owner["pane"]
                        && agent["terminal_id"] == owner["terminal_id"]
                        && agent["tab_id"] == owner["tab"]
                        && agent["agent_session"] == owner["agent_session"],
                    "Агент в панели ревьюера изменился; чужая работа сохранена"
                );
                ensure!(
                    !owner["foreground"].is_null()
                        && foreground_identity(c, r, s(owner, "pane"))? == owner["foreground"],
                    "Foreground процесс ревьюера изменился; чужая работа сохранена"
                );
                c.herdr(
                    &["pane", "close", s(owner, "pane")],
                    r["herdr_session"].as_str(),
                )?;
                let verify = c.herdr(
                    &["pane", "list", "--workspace", s(owner, "workspace")],
                    r["herdr_session"].as_str(),
                );
                match verify {
                    Ok(v) => ensure!(
                        v["panes"]
                            .as_array()
                            .is_some_and(|v| v.iter().all(|p| p["pane_id"] != owner["pane"])),
                        "Herdr не подтвердил закрытие ревьюера"
                    ),
                    Err(e) if external::error_code(&e) == "workspace_not_found" => (),
                    Err(e) => return Err(e),
                }
            }
            let all = c.herdr(&["pane", "list"], r["herdr_session"].as_str())?;
            ensure!(
                all["panes"]
                    .as_array()
                    .is_some_and(|v| v.iter().all(|p| p["terminal_id"] != owner["terminal_id"])),
                "Терминал ревьюера ещё существует или перемещён; нужна сверка"
            );
            data["attempts"][i]["reviewer_cleanup"] =
                json!({"status":"closed","at":now(),"terminal_id":owner["terminal_id"]});
            if a["status"] == "running" {
                data["attempts"][i]["status"] = json!("failed");
                data["attempts"][i]["conclusion"] = json!("Ревьюер закрыт до заключения");
                data["attempts"][i]["finished_at"] = json!(now());
            }
            c.save(&review_file(c, r)?, &data)?;
        }
    }
    Ok(Vec::new())
}
fn feedback(
    c: &Context,
    t: &mut Value,
    r: &mut Value,
    mut data: Value,
    index: usize,
    mut a: Value,
    args: &Value,
) -> Result<Value> {
    if !a["feedback_delivered"].is_null() {
        return Ok(a);
    }
    let legacy = !s(&a, "feedback_message").is_empty()
        && a["feedback_started"].is_null()
        && a["status"] == "changes_requested";
    ensure!(
        args["delivered"] != true || !a["feedback_started"].is_null() || legacy,
        "Сначала подготовьте возврат через review-feedback"
    );
    if a["feedback_started"].is_null() {
        let findings = strings(&a["result"]["findings"]);
        ensure!(
            (!findings.is_empty() && a["status"] == "changes_requested")
                || (args["user_requested"] == true && a["status"] == "failed"),
            "Нужны замечания; failed возобновляется только по поручению пользователя"
        );
        if args["user_requested"] != true && !legacy {
            ensure!(
                snapshot(c, t, r, None)?["version"] == a["version"],
                "Нужны актуальные замечания"
            );
        }
        let count = task_automatic_returns(c, r, &data)?;
        ensure!(
            count < MAX_AUTOMATIC_RETURNS || args["user_requested"] == true || legacy,
            "Исчерпаны пять автоматических возвратов на задачу. Дальше требуется явное поручение пользователя (--user-requested)"
        );
        ensure!(
            t["status"] == "review" && r["status"] == "review",
            "Задача уже не в review"
        );
        a["feedback_started"] = json!(now());
        if !legacy {
            a["feedback_user_requested"] = args["user_requested"].clone();
        }
        if s(&a, "feedback_message").is_empty() {
            let details = if findings.is_empty() {
                let reason = if s(&a, "conclusion").is_empty() {
                    s(&a["result"], "conclusion")
                } else {
                    s(&a, "conclusion")
                };
                format!(
                    "Устрани техническую причину failed и повтори независимое ревью. Причина: {reason}"
                )
            } else {
                findings.join("\n")
            };
            a["feedback_message"] = json!(format!(
                "{}: Исправь только замечания в исходном объёме assignment.md. Спорные требования передай пользователю. Затем finish в том же запуске.\n{}",
                s(t, "id"),
                details
            ));
        }
        a["delivery_required"] = json!(
            "Отправь feedback_message исходному живому исполнителю, затем подтверди --delivered. При сбое доставки повтори её или обратись к пользователю; второй исполнитель не создаётся."
        );
        if legacy {
            a["feedback_migrated"] = json!(true);
            a["submission"] = json!(r["result_revision"].as_u64().unwrap_or(0));
        }
        data["attempts"][index] = a.clone();
        c.save(&review_file(c, r)?, &data)?;
    }
    if r["result_revision"].as_u64().unwrap_or(0) == a["submission"].as_u64().unwrap_or(0) {
        ensure!(
            ["review", "running"].contains(&s(t, "status"))
                && ["review", "running"].contains(&s(r, "status")),
            "Нельзя возобновить этот запуск"
        );
        if r["feedback_attempt"] != a["id"] || r["status"] != "running" || t["status"] != "running"
        {
            r["feedback_attempt"] = a["id"].clone();
            r["status"] = json!("running");
            t["status"] = json!("running");
            c.update(r, t)?;
        }
    }
    if args["delivered"] == true {
        a["feedback_delivered"] = json!(now());
        data["attempts"][index] = a.clone();
        c.save(&review_file(c, r)?, &data)?;
    }
    Ok(a)
}

fn publication_retry_matches(
    c: &Context,
    r: &Value,
    last: &Value,
    current: &Value,
) -> Result<bool> {
    Ok(
        if last["status"] == "passed"
            && r["publication_review"]["id"] == last["id"]
            && r["publication_review"]["version"] == last["version"]
            && r["publication_review"]["submission"] == r["result_revision"]
        {
            let frozen = verify(c, last)?;
            let old_repos = frozen["manifest"]["repositories"].as_array();
            let new_repos = current["manifest"]["repositories"].as_array();
            frozen["manifest"]["files"] == current["manifest"]["files"]
                && frozen["manifest"]["task"] == current["manifest"]["task"]
                && frozen["manifest"]["project"] == current["manifest"]["project"]
                && old_repos.zip(new_repos).is_some_and(|(old, new)| {
                    old.len() == new.len()
                        && old.iter().zip(new).all(|(before, after)| {
                            let item =
                                r["git_completion"]["repositories"]
                                    .as_array()
                                    .and_then(|items| {
                                        items.iter().find(|i| i["path"] == before["path"])
                                    });
                            let committed = item.and_then(|i| i["commit"].as_str());
                            before["path"] == after["path"]
                                && before["repository"] == after["repository"]
                                && if let Some(commit) = committed {
                                    after["head"] == commit && after["status"] == ""
                                } else {
                                    ["head", "base", "status", "diff"]
                                        .iter()
                                        .all(|k| before[k] == after[k])
                                }
                        })
                })
        } else {
            false
        },
    )
}

fn publication_snapshot(c: &Context, t: &Value, r: &Value) -> Result<Value> {
    let current = snapshot(c, t, r, None)?;
    preflight::check(c, r, &current)?;
    Ok(current)
}

pub fn guard_acceptance(c: &Context, t: &Value, r: &Value) -> Result<()> {
    if !r["accepted_review"].is_null() {
        let verified = verify_publication_binding(c, r)?;
        let current = collect_snapshot(c, t, r, None, Some(&verified), None)?;
        preflight::check_bound(c, r, &current)?;
        if current["version"] != verified["version"] {
            let data = load(c, r)?;
            let last = data["attempts"]
                .as_array()
                .and_then(|v| v.last())
                .ok_or_else(|| anyhow!("Нет принятого ревью"))?;
            ensure!(
                last["id"] == r["accepted_review"]["id"]
                    && changes::compare(c, r, last, &current)?["transport_only"] == true,
                "До завершения очистки результат изменился; требуется актуальное ревью"
            );
        }
        Ok(())
    } else {
        guard_publish(c, t, r)
    }
}

pub fn guard_publish(c: &Context, t: &Value, r: &Value) -> Result<()> {
    if t["agent_review_policy"] != "auto" {
        return Ok(());
    }
    let data = load(c, r)?;
    let last = data["attempts"]
        .as_array()
        .and_then(|v| v.last())
        .unwrap_or(&Value::Null);
    if last["status"] == "passed" {
        verify(c, last)?;
    }
    let current = publication_snapshot(c, t, r)?;
    let version = &current["version"];
    let retry = publication_retry_matches(c, r, last, &current)?;
    ensure!(
        last["status"] == "passed"
            && (last["version"] == *version
                || changes::compare(c, r, last, &current)?["transport_only"] == true
                || (r["published_review_version"] == *version
                    && r["published_review"]["id"] == last["id"]
                    && r["published_review"]["version"] == last["version"]
                    && r["published_review"]["submission"] == r["result_revision"])
                || retry),
        "Нужно актуальное passed агентское ревью перед сохранением"
    );
    Ok(())
}

/// Require a current, intact passed snapshot without the publication shortcut.
pub fn recovery_review(c: &Context, t: &Value, r: &Value, id: &str) -> Result<Value> {
    let data = load(c, r)?;
    let last = data["attempts"]
        .as_array()
        .and_then(|v| v.last())
        .ok_or_else(|| anyhow!("Нет агентского ревью"))?;
    ensure!(
        last["id"] == id && last["status"] == "passed",
        "Требуется последнее passed ревью"
    );
    let frozen = verify(c, last)?;
    ensure!(
        publication_snapshot(c, t, r)?["version"] == last["version"],
        "Ревью устарело"
    );
    Ok(frozen)
}

/// Permit the known fast-forward made by this recovery when a later push failed.
pub fn recovery_review_after_fast_forward(
    c: &Context,
    t: &Value,
    r: &Value,
    recovery: &Value,
) -> Result<Value> {
    let data = load(c, r)?;
    let last = data["attempts"]
        .as_array()
        .and_then(|v| v.last())
        .ok_or_else(|| anyhow!("Нет агентского ревью"))?;
    ensure!(
        last["id"] == recovery["review"]
            && last["status"] == "passed"
            && last["version"] == recovery["version"],
        "Требуется последнее passed ревью"
    );
    let frozen = verify(c, last)?;
    let mut current = publication_snapshot(c, t, r)?;
    if current["version"] == last["version"] {
        return Ok(frozen);
    }
    let original = frozen["manifest"]["repositories"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет репозиториев снимка"))?;
    let repos = current["manifest"]["repositories"]
        .as_array_mut()
        .ok_or_else(|| anyhow!("Нет текущих репозиториев"))?;
    let items = r["git_completion"]["repositories"]
        .as_array()
        .ok_or_else(|| anyhow!("Нет журнала репозиториев"))?;
    ensure!(
        original.len() == repos.len(),
        "Состав репозиториев изменился"
    );
    let mut matched = 0;
    for (now, before) in repos.iter_mut().zip(original) {
        if now["base"] == before["base"] {
            continue;
        }
        let candidates: Vec<_> = items
            .iter()
            .filter(|v| v["repository"] == before["repository"] && v["path"] == before["path"])
            .collect();
        ensure!(
            candidates.len() == 1,
            "Репозиторий не соответствует журналу"
        );
        let item = candidates[0];
        let worktrees: Vec<_> = r["worktrees"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|v| {
                v["repository"] == item["repository"]
                    && v["path"] == item["path"]
                    && v["branch"] == item["branch"]
                    && v["main_branch"] == item["main_branch"]
            })
            .collect();
        ensure!(
            worktrees.len() == 1
                && item["mode"] == "merge_main"
                && item["commit"] == before["head"]
                && now["head"] == before["head"]
                && now["base"] == before["head"]
                && s(before, "status").trim().is_empty()
                && s(now, "status").trim().is_empty(),
            "Нельзя подтвердить fast-forward после ревью"
        );
        let repo = Path::new(s(item, "repository"));
        let head = crate::git::git(
            repo,
            &[
                "rev-parse",
                "--verify",
                &format!("refs/heads/{}", s(item, "main_branch")),
            ],
            false,
        )?;
        ensure!(
            head == s(before, "head"),
            "Основная ветка изменилась после проверки"
        );
        if item["repository"] == recovery["previous"]["repository"] {
            ensure!(
                item["commit"] == recovery["commit"] && before["base"] == recovery["target_head"],
                "Не подтверждён кандидат восстановления"
            );
        }
        now["base"] = before["base"].clone();
        now["diff"] = before["diff"].clone();
        matched += 1;
    }
    ensure!(
        matched > 0 && current["manifest"] == frozen["manifest"],
        "Ревью устарело или состояние неоднозначно"
    );
    Ok(frozen)
}

pub fn prepare_publication(c: &Context, t: &mut Value, r: &mut Value) -> Result<()> {
    let data = load(c, r)?;
    let a = data["attempts"].as_array().and_then(|v| v.last());
    if let Some(a) = a.filter(|a| a["status"] == "passed") {
        let current = publication_snapshot(c, t, r)?;
        let already_prepared = publication_retry_matches(c, r, a, &current)?;
        if current["version"] == a["version"]
            || changes::compare(c, r, a, &current)?["transport_only"] == true
            || already_prepared
            || t["agent_review_policy"] == "auto"
        {
            verify(c, a)?;
            r["publication_review"] =
                json!({"id":a["id"],"version":a["version"],"submission":r["result_revision"]});
            c.update(r, t)?;
        } else if t["agent_review_policy"] != "auto" && !r["publication_review"].is_null() {
            r.as_object_mut().unwrap().remove("publication_review");
            c.update(r, t)?;
        }
    } else if t["agent_review_policy"] != "auto" && !r["publication_review"].is_null() {
        r.as_object_mut().unwrap().remove("publication_review");
        c.update(r, t)?;
    }
    Ok(())
}

// Persist the reviewed content and publication together before removing its checkout.
pub fn bind_publication(c: &Context, t: &Value, r: &mut Value) -> Result<()> {
    if t["agent_review_policy"] != "auto" && r["publication_review"].is_null() {
        return Ok(());
    }
    let data = load(c, r)?;
    let a = data["attempts"]
        .as_array()
        .and_then(|v| v.last())
        .ok_or_else(|| anyhow!("Нет принятого ревью"))?;
    ensure!(a["status"] == "passed", "Нет passed ревью");
    ensure!(
        r["publication_review"]["id"] == a["id"]
            && r["publication_review"]["version"] == a["version"]
            && r["publication_review"]["submission"] == r["result_revision"],
        "Связь ревью с публикацией утрачена"
    );
    let frozen = verify(c, a)?;
    let current = publication_snapshot(c, t, r)?;
    let delta = changes::compare(c, r, a, &current)?;
    ensure!(
        (frozen["manifest"]["files"] == current["manifest"]["files"]
            || delta["transport_only"] == true)
            && frozen["manifest"]["task"] == current["manifest"]["task"]
            && frozen["manifest"]["project"] == current["manifest"]["project"]
            && frozen["manifest"]["submission"] == current["manifest"]["submission"],
        "Результат изменился при публикации; требуется новое ревью"
    );
    ensure!(
        r["git_completion"]["status"] == "completed",
        "Публикация не подтверждена"
    );
    r["accepted_review"] = json!({"id":a["id"],"version":a["version"],"submission":r["result_revision"],"publication":r["git_completion"]});
    if delta["transport_only"] == true {
        r["accepted_review"]["instruction_audit"] = delta;
    }
    Ok(())
}
