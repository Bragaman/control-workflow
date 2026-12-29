use super::*;
use std::collections::BTreeSet;

pub(super) fn prior_findings(prior: &[Value]) -> Option<&Value> {
    prior.iter().rev().find(|a| {
        a["status"] == "changes_requested"
            || (a["status"] == "failed"
                && !a["feedback_started"].is_null()
                && a["result"]["findings"]
                    .as_array()
                    .is_some_and(|v| !v.is_empty()))
    })
}

// Navigation only. Unlike freshness checks, compare two frozen submissions,
// including every path and mode change, without consulting the live tree.
pub(super) fn review_guide(c: &Context, prior: &[Value], current: &Value) -> Value {
    let mut guide = json!({"version":current["version"], "available":false});
    let Some(previous) = prior_findings(prior) else {
        guide["reason"] = json!("no_prior_findings");
        return guide;
    };
    guide["previous_id"] = previous["id"].clone();
    guide["previous_version"] = previous["version"].clone();
    guide["findings"] = previous["result"]["findings"].clone();
    guide["evidence"] = previous["result"]["evidence"].clone();
    let Ok(snapshot) = verify(c, previous) else {
        guide["reason"] = json!("previous_snapshot_unavailable");
        return guide;
    };
    let old = &snapshot["manifest"];
    let new = &current["manifest"];
    let mut files = json!({});
    for path in old["files"]
        .as_object()
        .unwrap()
        .keys()
        .chain(new["files"].as_object().unwrap().keys())
        .collect::<BTreeSet<_>>()
    {
        let before = &old["files"][path];
        let after = &new["files"][path];
        if before != after {
            files[path] = json!(if before.is_null() {
                "added"
            } else if after.is_null() {
                "removed"
            } else {
                "modified"
            });
        }
    }
    guide["available"] = json!(true);
    guide["files"] = files;
    guide["changed_sections"] = json!(
        [
            "task",
            "project",
            "repositories",
            "boundaries",
            "submission"
        ]
        .into_iter()
        .filter(|k| old[*k] != new[*k])
        .collect::<Vec<_>>()
    );
    guide
}

// A closed set of transport templates. Never infer irrelevance from the
// heading, a bag of words or the presence of a command in an arbitrary rule.
fn transport_only(before: &str, after: &str, scope: &str) -> bool {
    let relevant = |words: &[&str]| words.iter().any(|w| scope.contains(w));
    if relevant(&["agents.md", "workflow", "регламент"]) {
        return false;
    }
    let normalize = |text: &str| text.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut remaining = after.to_string();
    if !relevant(&["браузер", "browser", "playwright"])
        && !before.contains("## Браузер\n")
        && let Some((head, body)) = after.split_once("## Браузер\n\n")
        && (head.is_empty() || head.ends_with("\n\n"))
        && let Some((route, tail)) = body.split_once("\n\n")
        && matches!(
            normalize(route).as_str(),
            "Сначала используй Playwright MCP."
                | "Для задач, требующих работы в браузере, сначала используй Playwright MCP. Встроенный браузер используй, если Playwright MCP недоступен или задача требует работы в конкретной уже открытой вкладке встроенного браузера."
        )
    {
        remaining = format!("{head}{tail}");
        if remaining == before {
            return true;
        }
    }
    if relevant(&["herdr", "hc-codex", "терминал", "сокет", "complete"]) {
        return false;
    }
    let a: Vec<_> = before.split_inclusive('\n').collect();
    let b: Vec<_> = remaining.split_inclusive('\n').collect();
    let prefix = a.iter().zip(&b).take_while(|(x, y)| x == y).count();
    let (a, b) = (&a[prefix..], &b[prefix..]);
    let suffix = a
        .iter()
        .rev()
        .zip(b.iter().rev())
        .take_while(|(x, y)| x == y)
        .count();
    let changed = |v: &[&str]| normalize(&v[..v.len() - suffix].concat());
    changed(a)
        == concat!(
            "Вне Herdr проверь имя сессии через `herdr session list`. ",
            "Из основного checkout выполни `./bin/control-workflow --herdr-session NAME open TASK_ID`. ",
            "При запрете сокета повтори ту же команду с разрешением вне песочницы."
        )
        && changed(b)
            == concat!(
                "Для адаптера `hc-codex` вызывай `open` без `--herdr-session`. ",
                "Из песочницы Codex запрашивай выполнение вне неё для `open`, `complete` и других команд, которым нужен локальный сокет `hc`. ",
                "В обычном терминале запускай их под владельцем сессии. ",
                "Для адаптера `herdr-codex` вне Herdr проверь имя сессии через `herdr session list` и передай `--herdr-session NAME`. ",
                "При запрете сокета повтори вызов вне песочницы."
            )
}

fn read_verified(path: &Path, item: &Value) -> Result<String> {
    let data = fs::read_to_string(path)?;
    ensure!(
        digest(data.as_bytes()) == item["sha256"],
        "Файл изменился при сравнении снимков"
    );
    Ok(data)
}

fn routing(
    c: &Context,
    r: &Value,
    a: &Value,
    old: &Value,
    new: &Value,
    name: &str,
) -> Result<bool> {
    let path = Path::new(name);
    let from = &old["files"][name];
    let to = &new["files"][name];
    if r["task_kind"] != "research"
        || a["status"] != "passed"
        || new["task"]["code"] != false
        || !new["repositories"].as_array().is_some_and(Vec::is_empty)
        || path.file_name().is_none_or(|n| n != "AGENTS.md")
        || from["kind"] != "file"
        || to["kind"] != "file"
        || from["mode"] != to["mode"]
        || strings(&r["review_artifacts"])
            .iter()
            .any(|p| path.starts_with(p))
    {
        return Ok(false);
    }
    let result = c.run_file(s(r, "id"))?.with_file_name("result.md");
    let report = read_verified(&result, &new["files"][result.to_string_lossy().as_ref()])?;
    let mut task = new["task"].to_string().to_lowercase();
    if !r["initial_plan"].is_null() {
        let path = result.with_file_name("plan.initial.md");
        let plan = read_verified(&path, &new["files"][path.to_string_lossy().as_ref()])?;
        task.push_str(&plan.to_lowercase());
    }
    if ["инструкц", "sandbox", "песочниц", "разрешен", "доступ"]
        .iter()
        .any(|w| task.contains(w))
    {
        return Ok(false);
    }
    let scope = format!("{task} {}", report.to_lowercase());
    let stored = Path::new(s(a, "snapshot"))
        .parent()
        .unwrap()
        .join(s(from, "blob"));
    Ok(transport_only(
        &read_verified(&stored, from)?,
        &read_verified(path, to)?,
        &scope,
    ))
}

fn deployment(text: &str) -> Vec<&str> {
    text.lines()
        .filter(|line| {
            let line = line.trim_start_matches([' ', '-', '*']).to_lowercase();
            ["staging", "production", "deployment evidence:"]
                .iter()
                .any(|label| line.starts_with(label))
        })
        .collect()
}

// The complete canonical manifest and blobs remain immutable. Only a strictly
// isolated external transport change can leave an existing verdict applicable.
pub(super) fn compare(c: &Context, r: &Value, a: &Value, fresh: &Value) -> Result<Value> {
    let mut changes = BTreeSet::new();
    let mut files = vec![];
    let mut count = 0;
    let mut ignored = false;
    if a["version"] != fresh["version"] {
        let previous = verify(c, a)?;
        let old = &previous["manifest"];
        let new = &fresh["manifest"];
        let dir = c.run_file(s(r, "id"))?.parent().unwrap().to_path_buf();
        if old["repositories"] != new["repositories"] {
            changes.insert("code");
        }
        if old["task"] != new["task"] || old["project"] != new["project"] {
            changes.insert("criteria");
        }
        if old["submission"] != new["submission"] {
            changes.insert("submission");
        }
        if old["boundaries"] != new["boundaries"] {
            changes.insert("instructions");
        }
        let paths = old["files"]
            .as_object()
            .unwrap()
            .keys()
            .chain(new["files"].as_object().unwrap().keys())
            .collect::<BTreeSet<_>>();
        let mut single = None;
        for name in paths {
            let from = &old["files"][name];
            let to = &new["files"][name];
            if from == to {
                continue;
            }
            count += 1;
            single = Some(name);
            let path = Path::new(name);
            let category = if path == dir.join("result.md") {
                if from["kind"] == "file" && to["kind"] == "file" {
                    let stored = Path::new(s(a, "snapshot"))
                        .parent()
                        .unwrap()
                        .join(s(from, "blob"));
                    if let Ok(current) = read_verified(path, to)
                        && deployment(&read_verified(&stored, from)?) != deployment(&current)
                    {
                        changes.insert("deployment");
                    }
                }
                "result"
            } else if path == dir.join("assignment.md") || path == dir.join("plan.initial.md") {
                "criteria"
            } else if new["repositories"]
                .as_array()
                .unwrap()
                .iter()
                .any(|repo| path.starts_with(s(repo, "path")))
            {
                "code"
            } else if path.starts_with(c.program.join("docs"))
                || path
                    .file_name()
                    .is_some_and(|v| v == "AGENTS.md" || v == "CLAUDE.md")
            {
                "instructions"
            } else {
                if path.file_stem().and_then(|v| v.to_str()).is_some_and(|v| {
                    ["deploy", "staging", "production"]
                        .iter()
                        .any(|p| v.starts_with(p))
                }) {
                    changes.insert("deployment");
                }
                "evidence"
            };
            changes.insert(category);
            if files.len() < 12 {
                files.push(
                    json!({"path":name,"kind":category,"from":from["sha256"],"to":to["sha256"]}),
                );
            }
        }
        if count == 1 && changes.len() == 1 && changes.contains("instructions") {
            let name = single.unwrap();
            let mut adjusted = old.clone();
            adjusted["files"][name] = new["files"][name].clone();
            ignored = adjusted == *new && routing(c, r, a, old, new, name).unwrap_or(false);
        }
        if changes.is_empty() {
            changes.insert("unknown");
        }
    }
    if fresh["evidence_error"].is_string() {
        ignored = false;
        changes.insert("evidence");
    }
    if a["status"] == "failed" {
        changes.insert("technical_failure");
    }
    Ok(
        json!({"review":a["id"],"from":a["version"],"to":fresh["version"],"reasons":changes,
        "files":files,"changed_files":count,"transport_only":ignored,"evidence_error":fresh["evidence_error"]}),
    )
}
