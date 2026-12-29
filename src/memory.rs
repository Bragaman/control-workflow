//! Append-only memory. Links and submission groups are resolved at read time.
use crate::{
    args::{s, subset},
    casefold::fold,
    config::Context,
    core::relocate,
    store,
};
use anyhow::{Result, ensure};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
};

fn fact(m: &Value) -> bool {
    matches!(s(m, "kind"), "decision" | "knowledge")
}

fn project_dir(c: &Context, project: &str) -> Result<PathBuf> {
    let dir = c.root.join("memory").join(store::ident(project)?);
    ensure!(!dir.is_symlink(), "Ссылка вместо каталога памяти");
    Ok(dir)
}

fn source_file(c: &Context, path: &Path, m: &Value) -> Result<PathBuf> {
    let id = store::ident(s(m, "id"))?;
    let file = format!("memory/{}/{id}.md", s(m, "project"));
    let body = c.root.join(&file);
    ensure!(
        path == body.with_extension("json")
            && m["file"] == file
            && !body.is_symlink()
            && body.is_file(),
        "Источник не соответствует записи памяти"
    );
    Ok(body)
}

pub fn add(c: &Context, a: &Value) -> Result<Value> {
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
    let mut entry = subset(a, &["project", "title", "kind", "run"]);
    if a["kind"] == "work" {
        entry["origin"] = json!("memory-add");
    }
    if a["replaces"].is_string() || a["clarifies"].is_string() {
        let partial = a["clarifies"].is_string();
        ensure!(
            fact(a) && partial != a["replaces"].is_string(),
            "Укажите одну связь для decision или knowledge"
        );
        ensure!(!s(a, "change").trim().is_empty(), "Укажите --change");
        ensure!(
            if partial {
                !s(a, "scope").trim().is_empty()
            } else {
                a["scope"].is_null()
            },
            "--scope требуется только для --clarifies"
        );
        let kind = if partial { "clarifies" } else { "replaces" };
        let target = store::ident(s(a, kind))?;
        let path = project_dir(c, project)?.join(format!("{target}.json"));
        ensure!(!path.is_symlink(), "Ссылка вместо записи памяти");
        ensure!(path.is_file(), "Нет записи {target} в проекте {project}");
        let previous = c.read(&path)?;
        ensure!(
            previous["project"] == project && previous["id"] == target && fact(&previous),
            "Цель должна быть decision или knowledge того же проекта"
        );
        entry["relation"] =
            json!({"type":kind,"target":target,"change":a["change"],"scope":a["scope"]});
    } else {
        ensure!(
            a["change"].is_null() && a["scope"].is_null(),
            "Нужна связь --replaces или --clarifies"
        );
    }
    let source = a["file"].as_str().map(Path::new);
    let content = match source {
        Some(file) => fs::read_to_string(file)?,
        None => s(a, "text").into(),
    };
    let file = write(c, entry, &content, source)?;
    Ok(json!({"file":file}))
}

pub fn write(
    c: &Context,
    mut entry: Value,
    content: &str,
    source: Option<&Path>,
) -> Result<String> {
    let id = store::key("mem-");
    let dir = project_dir(c, s(&entry, "project"))?;
    let file = dir.join(format!("{id}.md"));
    let content = if let Some(source) = source {
        relocate(content, source, &file)?
    } else {
        content.into()
    };
    // Both writers hold the state lock. Compare the relocated links, not
    // the input paths, and leave the first source and its date untouched.
    if fact(&entry) || entry["origin"] == "finish" {
        for path in store::json_files(&dir)? {
            // Unrelated broken records must not prevent ordinary submissions.
            if !fs::symlink_metadata(&path)?.is_file() {
                continue;
            }
            let old = match c.read(&path) {
                Err(e) if e.is::<serde_json::Error>() || e.is::<std::str::Utf8Error>() => continue,
                result => result?,
            };
            if !same_capture(&old, &entry) {
                continue;
            }
            let body = source_file(c, &path, &old)?;
            let saved = fs::read_to_string(&body)?;
            let header = format!("# {}\n\n", s(&old, "title"));
            if let Some(text) = saved
                .strip_prefix(&header)
                .and_then(|v| v.strip_suffix('\n'))
                && text.lines().eq(content.lines())
            {
                return Ok(body.to_string_lossy().into());
            }
        }
    }
    let title = s(&entry, "title");
    store::atomic(&file, format!("# {title}\n\n{content}\n").as_bytes())?;
    entry["id"] = json!(id);
    entry["created_at"] = json!(store::now());
    entry["file"] = json!(file.strip_prefix(&c.root)?);
    c.save(&dir.join(format!("{id}.json")), &entry)?;
    Ok(file.to_string_lossy().into())
}

fn same_capture(old: &Value, entry: &Value) -> bool {
    if old["project"] != entry["project"]
        || old["run"] != entry["run"]
        || old["kind"] != entry["kind"]
    {
        return false;
    }
    if entry["kind"] == "work" {
        // A crash before the run update can replay the same revision.
        return old["origin"] == "finish" && old["submission"] == entry["submission"];
    }
    // finish generates a title and cannot express a link. Never drop an
    // explicit correction supplied later through memory-add.
    if entry["kind"] == "decision"
        && entry["relation"].is_null()
        && (entry["origin"] == "finish" || old["origin"] == "finish")
    {
        return true;
    }
    old["title"] == entry["title"] && old["relation"] == entry["relation"]
}

type Key<'a> = (&'a str, &'a str);

fn source(m: &Value) -> Value {
    subset(
        m,
        &[
            "id",
            "project",
            "kind",
            "title",
            "file",
            "created_at",
            "relation",
        ],
    )
}

fn key(m: &Value) -> Key<'_> {
    (s(m, "project"), s(m, "id"))
}

#[derive(Default)]
struct Links<'a> {
    facts: HashMap<Key<'a>, &'a Value>,
    children: HashMap<Key<'a>, Vec<&'a Value>>,
}

impl<'a> Links<'a> {
    fn new(rows: &'a [Value]) -> Self {
        let mut links = Self::default();
        for m in rows.iter().filter(|m| fact(m)) {
            links.facts.insert(key(m), m);
            if let Some(target) = m["relation"]["target"].as_str() {
                links
                    .children
                    .entry((s(m, "project"), target))
                    .or_default()
                    .push(m);
            }
        }
        links
    }

    fn conflict(&self, parent: Key) -> bool {
        let Some(children) = self.children.get(&parent) else {
            return false;
        };
        let mut scopes = HashSet::new();
        children.len() > 1
            && children.iter().any(|child| {
                let relation = &child["relation"];
                relation["type"] == "replaces" || !scopes.insert(fold(s(relation, "scope").trim()))
            })
    }

    fn describe(&self, m: &'a Value) -> Value {
        let mut row = m.clone();
        if fact(m) {
            let updates = self.updates(m, &mut row);
            if !updates.is_empty() {
                row["updates"] = Value::Array(updates.into_iter().map(source).collect());
            }
        }
        row
    }

    fn updates(&self, m: &'a Value, row: &mut Value) -> Vec<&'a Value> {
        let mut issues = Vec::new();
        // Follow parents too: a search can start in a broken or disputed branch.
        let mut seen = HashSet::new();
        let mut node = m;
        while let Some(id) = node["relation"]["target"].as_str() {
            if !seen.insert(key(node)) {
                issues.push("cycle");
                break;
            }
            let parent = (s(node, "project"), id);
            let Some(previous) = self.facts.get(&parent) else {
                issues.push("missing_target");
                break;
            };
            if self.conflict(parent) {
                issues.push("conflict");
            }
            node = previous;
        }
        // A flat list retains every branch without recursive expansion.
        let mut pending = vec![m];
        let mut updates = Vec::new();
        seen.clear();
        while let Some(current) = pending.pop() {
            if !seen.insert(key(current)) {
                continue;
            }
            if self.conflict(key(current)) {
                issues.push("conflict");
            }
            if key(current) != key(m) {
                updates.push(current);
            }
            if let Some(children) = self.children.get(&key(current)) {
                pending.extend(children.iter().rev());
            }
        }
        if !issues.is_empty() {
            issues.sort_unstable();
            issues.dedup();
            row["relation_issues"] = json!(issues);
        }
        updates
    }
}

fn submission(m: &Value) -> bool {
    m["kind"] == "work"
        && !s(m, "run").is_empty()
        && (m["origin"] == "finish"
            || (m.get("origin").is_none() && s(m, "title").ends_with(": выполненная работа")))
}

fn order_versions(versions: &mut [&Value]) {
    // Older writers can submit again after an upgrade. Keep their chronological
    // positions and order the numbered slots by revision even after a clock skew.
    versions.sort_by_key(|m| std::cmp::Reverse(date(m)));
    let mut numbered: Vec<_> = versions
        .iter()
        .copied()
        .filter(|m| m["submission"].is_u64())
        .collect();
    numbered.sort_by_key(|m| std::cmp::Reverse(m["submission"].as_u64()));
    for (slot, entry) in versions
        .iter_mut()
        .filter(|m| m["submission"].is_u64())
        .zip(numbered)
    {
        *slot = entry;
    }
}

fn date(m: &Value) -> Key<'_> {
    (s(m, "created_at"), s(m, "id"))
}

fn validate_source(m: &Value) -> Result<()> {
    ensure!(
        m["title"].is_string() && m["created_at"].is_string(),
        "Некорректные поля источника памяти"
    );
    let relation = &m["relation"];
    if !relation.is_null() {
        store::ident(s(relation, "target"))?;
        ensure!(
            relation["change"].is_string()
                && match s(relation, "type") {
                    "replaces" => relation["scope"].is_null(),
                    "clarifies" => relation["scope"].is_string(),
                    _ => false,
                },
            "Некорректная связь источника памяти"
        );
    }
    Ok(())
}

fn select<'a>(rows: &'a [Value], mut matches: Vec<&'a Value>, query: &str, a: &Value) -> Value {
    let links = Links::new(rows);
    matches.sort_by_cached_key(|m| {
        let title = fold(s(m, "title"));
        std::cmp::Reverse((
            s(m, "id") == query,
            title == query,
            title.contains(query),
            date(m),
            s(m, "project") == s(a, "project"),
        ))
    });
    // An exact ID asks about that record, not incidental mentions of it.
    if matches.first().is_some_and(|m| s(m, "id") == query) {
        matches.retain(|m| s(m, "id") == query);
    }
    let matched = matches.len();
    matches.truncate(3);
    let mut items = vec![];
    // Direct hits take precedence. Related sources share the same three slots.
    while let Some(&m) = matches.get(items.len()) {
        let mut row = source(m);
        if let Some(target) = m["relation"]["target"].as_str() {
            let mut relation = subset(&m["relation"], &["type", "scope", "change"]);
            if links.facts.contains_key(&(s(m, "project"), target)) {
                relation["target"] = json!(target);
            }
            row["relation"] = relation;
        }
        let updates = links.updates(m, &mut row);
        if !updates.is_empty() {
            row["update_count"] = json!(updates.len());
            if updates
                .iter()
                .any(|u| u["relation"]["type"] == "replaces" && u["relation"]["target"] == m["id"])
            {
                row["has_replacement"] = json!(true);
            }
            for update in updates {
                if matches.len() == 3 {
                    break;
                }
                if !matches.iter().any(|other| key(other) == key(update)) {
                    matches.push(update);
                }
            }
        }
        items.push(row);
    }
    json!({"items":items, "matched":matched, "full":subset(a, &["project", "query"])})
}

pub fn list(c: &Context, a: &Value) -> Result<Value> {
    let project = store::ident(s(a, "project"))?;
    let selecting = a["select"] == true;
    let query = fold(s(a, "query"));
    let history = a["submissions"].as_str().map(store::ident).transpose()?;
    let raw = a["all_versions"] == true || history.is_some();
    let limit = a["limit"].as_u64();
    let mut rows = vec![];
    let shared = project != "shared" && history.is_none();
    for p in shared.then_some("shared").into_iter().chain([project]) {
        let dir = c.root.join("memory").join(p);
        ensure!(
            !selecting || !dir.is_symlink(),
            "Ссылка вместо каталога памяти"
        );
        for path in store::json_files(&dir)? {
            ensure!(
                !selecting || !path.is_symlink(),
                "Ссылка вместо записи памяти"
            );
            let m = c.read(&path)?;
            ensure!(m["project"] == p, "Проект не совпадает с каталогом памяти");
            if selecting {
                if !fact(&m) {
                    continue;
                }
                validate_source(&m)?;
                source_file(c, &path, &m)?;
            }
            rows.push(m);
        }
    }
    let mut matches = Vec::new();
    let mut groups: HashMap<Key, Vec<&Value>> = HashMap::new();
    let mut hits = HashSet::new();
    let mut exact_in_history = HashSet::new();
    for m in &rows {
        if history.is_some_and(|run| m["run"] != run || !submission(m)) {
            continue;
        }
        let found = query.is_empty()
            || (!raw && s(m, "id") == query)
            || fold(&format!(
                "{} {}",
                s(m, "title"),
                fs::read_to_string(c.root.join(s(m, "file")))?
            ))
            .contains(&query);
        if found {
            hits.insert(key(m));
        }
        if !raw && limit.is_some() && submission(m) {
            groups
                .entry((s(m, "project"), s(m, "run")))
                .or_default()
                .push(m);
        } else if found || history.is_some() {
            matches.push(m);
        }
    }
    if selecting {
        return Ok(select(&rows, matches, &query, a));
    }
    let links = Links::new(&rows);
    if history.is_some() {
        order_versions(&mut matches);
        matches.retain(|m| hits.contains(&key(m)));
    }
    let Some(limit) = limit else {
        return Ok(Value::Array(
            matches
                .into_iter()
                .map(|m| if raw { m.clone() } else { links.describe(m) })
                .collect(),
        ));
    };
    for versions in groups.values_mut() {
        if versions.iter().any(|m| hits.contains(&key(m))) {
            order_versions(versions);
            if versions.iter().skip(1).any(|v| s(v, "id") == query) {
                exact_in_history.insert(key(versions[0]));
            }
            matches.push(versions[0]);
        }
    }
    if history.is_none() {
        matches.sort_by_key(|m| {
            std::cmp::Reverse((
                !raw && (s(m, "id") == query || exact_in_history.contains(&key(m))),
                date(m),
                m["project"] == "shared",
            ))
        });
    }
    let offset = a["offset"].as_u64().unwrap_or(0);
    let total = matches.len() as u64;
    let mut items = vec![];
    for m in matches
        .into_iter()
        .skip(offset as usize)
        .take(limit as usize)
    {
        let mut row = if raw { m.clone() } else { links.describe(m) };
        if !raw && submission(m) {
            let versions = &groups[&(s(m, "project"), s(m, "run"))];
            row["version_count"] = json!(versions.len());
            row["history"] = json!({"project":m["project"],"submissions":m["run"]});
            if !hits.contains(&key(m)) || exact_in_history.contains(&key(m)) {
                row["matched_versions"] = Value::Array(
                    versions
                        .iter()
                        .filter(|v| key(v) != key(m) && hits.contains(&key(v)))
                        .map(|v| subset(v, &["id", "file", "created_at", "submission"]))
                        .collect(),
                );
            }
        }
        items.push(row);
    }
    let next = offset.saturating_add(limit);
    let mut result = json!({"total":total,"next_offset":(next < total).then_some(next)});
    // Preserve unknown fields containing Python non-finite numbers.
    result["items"] = Value::Array(items);
    Ok(result)
}
