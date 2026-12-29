use super::*;
use crate::config::location;
use std::collections::{BTreeMap, BTreeSet};

// Inspect the same report bytes as the candidate. A link is not permission to
// capture its target. In particular a symlink blob only proves the link itself.
pub(super) fn check(c: &Context, r: &Value, snapshot: &Value) -> Result<()> {
    check_inputs(c, r, snapshot, false, None)
}

// Called only after verify_publication_binding has checked the original blobs,
// version, accepted review and Git publication. Git can already have removed
// some worktrees when recovering an interrupted cleanup.
pub(super) fn check_bound(c: &Context, r: &Value, current: &Value) -> Result<()> {
    check_inputs(c, r, current, true, None)
}

pub(super) fn check_inputs(
    c: &Context,
    r: &Value,
    snapshot: &Value,
    bound: bool,
    preview: Option<&str>,
) -> Result<()> {
    let dir = c.run_file(s(r, "id"))?.parent().unwrap().to_path_buf();
    let result = dir.join("result.md");
    let stored;
    let report = if let Some(text) = preview {
        text
    } else {
        stored = fs::read_to_string(&result)?;
        &stored
    };
    let files = &snapshot["manifest"]["files"];
    ensure!(
        files[result.to_string_lossy().as_ref()]["sha256"] == digest(report.as_bytes()),
        "Отчёт изменился во время проверки комплекта"
    );
    let mut required = BTreeSet::new();
    let decisions = dir.join("user-decisions.md");
    let acceptance = s(&snapshot["manifest"]["task"], "acceptance");
    if decisions.try_exists()?
        || fs::symlink_metadata(&decisions).is_ok()
        || report.contains("user-decisions.md")
        || acceptance.contains("user-decisions.md")
    {
        required.insert(decisions);
    }
    let plan = if !r["initial_plan"].is_null() {
        let data = fs::read_to_string(dir.join("plan.initial.md"))?;
        ensure!(
            digest(data.as_bytes()) == r["initial_plan"]["sha256"],
            "Нарушена целостность plan.initial.md"
        );
        data
    } else {
        String::new()
    };
    for line in report.lines().chain(acceptance.lines()).chain(plan.lines()) {
        let line = line.trim().trim_start_matches("- ");
        if let Some((kind, path)) = line.split_once(':')
            && [
                "Required artifact",
                "Required approval",
                "Deployment evidence",
            ]
            .contains(&kind)
        {
            let path = path.trim().trim_matches('`');
            ensure!(!path.is_empty(), "Пустой путь {kind}");
            required.insert(dir.join(path));
        }
    }
    let run_root = location(&dir)?;
    core::map_markdown_links(report, |link| {
        let target = link
            .trim_matches(['<', '>'])
            .split(['?', '#'])
            .next()
            .unwrap();
        let file = target
            .get(..5)
            .is_some_and(|s| s.eq_ignore_ascii_case("file:"));
        let target = if file {
            let raw = &target[5..];
            if let Some(authority) = raw.strip_prefix("//") {
                authority.find('/').map_or("", |i| &authority[i..])
            } else {
                raw
            }
        } else {
            target
        };
        if !target.is_empty()
            && (file || (!core::has_uri_scheme(target) && !target.starts_with("//")))
        {
            let decoded = percent_encoding::percent_decode_str(target).decode_utf8_lossy();
            let path = dir.join(decoded.as_ref());
            if (path.starts_with(&dir)
                && !Path::new(target)
                    .components()
                    .any(|c| c == std::path::Component::ParentDir))
                || location(&path).is_ok_and(|p| p.starts_with(&run_root))
            {
                required.insert(path);
            }
        }
        link.to_owned()
    })?;
    let mandatory = required.clone();
    if bound {
        // Decisions supplied with --decisions are also explicit artifacts.
        let selected = strings(&r["review_artifacts"]);
        for (name, item) in files.as_object().unwrap() {
            if item["kind"] == "file"
                && selected
                    .iter()
                    .any(|root| Path::new(name).starts_with(root))
            {
                required.insert(PathBuf::from(name));
            }
        }
    }
    if required.is_empty() {
        return Ok(());
    }

    let mut included = BTreeMap::new();
    for (name, item) in files.as_object().unwrap() {
        if item["kind"] == "file" {
            included.insert(location(name)?, s(item, "sha256"));
        }
    }
    let mut missing = vec![];
    for path in required {
        if preview.is_some() && path == result && !report.is_empty() {
            continue;
        }
        let resolved = location(&path)?;
        let Some(expected) = included.get(&resolved) else {
            missing.push(path.display().to_string());
            continue;
        };
        if bound && removed_input(r, &resolved)? {
            continue;
        }
        if !fs::symlink_metadata(&path)
            .is_ok_and(|m| m.is_file() && (!mandatory.contains(&path) || m.len() > 0))
            || digest(&fs::read(&path)?) != *expected
        {
            missing.push(path.display().to_string());
        }
    }
    ensure!(
        missing.is_empty(),
        "Неполный комплект доказательств: {}. Проверьте непустые файлы и добавьте их через finish или review-request с --artifact PATH. Используйте неизменяемые копии без секретов.",
        missing.join(", ")
    );
    Ok(())
}

pub(super) fn removed_input(r: &Value, path: &Path) -> Result<bool> {
    for repo in r["git_completion"]["repositories"]
        .as_array()
        .into_iter()
        .flatten()
    {
        let root = Path::new(s(repo, "path"));
        if root.is_absolute()
            && path.starts_with(root)
            && (repo["removed"] == true || repo["removal_pending"] == true)
            && !root.try_exists()?
        {
            return Ok(true);
        }
    }
    Ok(false)
}
