use crate::{
    args::s,
    config::{Context, location},
    external,
    review::digest,
    store,
};
use anyhow::{Result, anyhow, ensure};
use serde_json::{Value, json};
use std::{
    fs,
    os::{
        fd::AsRawFd,
        unix::fs::{MetadataExt, PermissionsExt},
    },
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};
#[path = "resources.rs"]
mod resources;
pub fn build_info() -> Value {
    json!({
        "version": env!("CARGO_PKG_VERSION"),
        "source": env!("CONTROL_WORKFLOW_SOURCE"),
        "commit": option_env!("CONTROL_WORKFLOW_COMMIT"),
        "dirty": option_env!("CONTROL_WORKFLOW_DIRTY").map(|v| v == "true"),
    })
}

pub fn which(name: &str) -> Option<PathBuf> {
    if name.contains('/') {
        let p = PathBuf::from(name);
        return p.is_file().then_some(p);
    }
    std::env::split_paths(&std::env::var_os("PATH")?)
        .map(|p| p.join(name))
        .find(|p| p.is_file() && p.metadata().is_ok_and(|m| m.mode() & 0o111 != 0))
}
pub fn doctor(c: &Context) -> Result<Value> {
    let mut v = json!({"build":build_info(),"platform":std::env::consts::OS,"version":env!("CARGO_PKG_VERSION"),"program_root":c.program,"state_root":c.root,"bindings_root":c.bindings,"config":c.config,"adapter":c.settings["adapter"],"capabilities":external::capabilities(s(&c.settings,"adapter")),"process_identity":external::identity(std::process::id() as i64).is_some(),"machine_identity":!external::machine_id()?.is_empty()});
    for (k, dir) in [
        ("state_writable", &c.root),
        ("bindings_writable", &c.bindings),
    ] {
        fs::create_dir_all(dir)?;
        tempfile::tempfile_in(dir)?;
        v[k] = json!(true);
    }
    for name in [
        "git",
        if crate::hc::enabled(&c.settings) {
            crate::hc::executable(c)
        } else {
            c.machine["herdr_executable"].as_str().unwrap_or("herdr")
        },
        external::agent_kind(c, &c.settings),
    ] {
        let exe = which(name);
        let mut info = json!({"found":exe.is_some()});
        if let Some(exe) = exe {
            let (_, out, _) =
                external::output(Command::new(exe).arg("--version"), Duration::from_secs(10))?;
            info["version"] = json!(out.lines().take(1).collect::<Vec<_>>());
        } else {
            info["next_action"] = json!(format!(
                "Проверьте установку {name}, путь и право на запуск. Повторите doctor"
            ));
        }
        v[name] = info;
    }
    if !crate::hc::enabled(&c.settings)
        && let Some(session) = &c.session
    {
        v["herdr_server"] = json!({"session":session,"reachable":c.herdr_text(&["status","server"],Some(session),Duration::from_secs(10)).is_ok()});
    }
    Ok(v)
}
fn validate_manifest(root: &Path) -> Result<Value> {
    let manifest = root.join("distribution-rust.json");
    ensure!(
        !manifest.is_symlink() && manifest.is_file(),
        "Нет обычного файла manifest"
    );
    let m = store::raw(&manifest)?;
    ensure!(
        m["schema_version"] == 1 && m["implementation"] == "rust",
        "Каталог не принадлежит Rust-установщику"
    );
    let files = m["files"].as_object().ok_or_else(|| anyhow!("Нет files"))?;
    ensure!(
        files.contains_key("bin/control-workflow"),
        "В manifest нет программы"
    );
    for (name, hash) in files {
        let path = Path::new(name);
        ensure!(
            path.is_relative()
                && !path.components().any(|p| matches!(
                    p,
                    std::path::Component::ParentDir | std::path::Component::CurDir
                )),
            "Недопустимый путь manifest"
        );
        let full = root.join(path);
        let mut prefix = root.to_path_buf();
        for p in path.components() {
            prefix.push(p);
            ensure!(
                !fs::symlink_metadata(&prefix)?.file_type().is_symlink(),
                "Symlink в дистрибутиве"
            );
        }
        ensure!(
            digest(&fs::read(full)?) == hash.as_str().unwrap_or(""),
            "Хеш manifest не совпал: {name}"
        );
    }
    fn walk(root: &Path, dir: &Path, files: &serde_json::Map<String, Value>) -> Result<()> {
        for entry in fs::read_dir(dir)? {
            let e = entry?;
            ensure!(!e.file_type()?.is_symlink(), "Symlink в установке");
            if e.file_type()?.is_dir() {
                walk(root, &e.path(), files)?;
            } else {
                let rel = e.path().strip_prefix(root)?.to_string_lossy().to_string();
                ensure!(
                    rel == "distribution-rust.json" || files.contains_key(&rel),
                    "Непредусмотренный файл в установке: {rel}"
                );
            }
        }
        Ok(())
    }
    walk(root, root, files)?;
    Ok(m)
}
fn install_lock(target: &Path) -> Result<fs::File> {
    let parent = target.parent().ok_or_else(|| anyhow!("Неверный prefix"))?;
    fs::create_dir_all(parent)?;
    let lock_path = parent.join(format!(
        ".workflow-install-{}.lock",
        digest(target.to_string_lossy().as_bytes())
    ));
    let lock = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .read(true)
        .write(true)
        .open(lock_path)?;
    ensure!(
        unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0,
        "Другая установка уже выполняется"
    );
    Ok(lock)
}

fn protect_data(c: &Context, path: &Path) -> Result<()> {
    for protected in [&c.root, &c.bindings].into_iter().chain(c.config.iter()) {
        ensure!(
            !path.starts_with(protected) && !protected.starts_with(path),
            "Путь {} пересекается со state, bindings или config",
            path.display()
        );
    }
    Ok(())
}

fn command_link(c: &Context, target: &Path, bin_dir: &str) -> Result<PathBuf> {
    ensure!(!bin_dir.is_empty(), "Пустой --bin-dir");
    let dir = location(bin_dir)?;
    let link = dir.join("control-workflow");
    protect_data(c, &link)?;
    ensure!(
        !link.starts_with(target) && !target.starts_with(&link),
        "Ссылка должна быть вне prefix"
    );
    if link.is_symlink() || link.try_exists()? {
        ensure!(
            link.is_symlink() && location(&link)? == target.join("bin/control-workflow"),
            "Чужой файл или ссылка: {}. Укажите другой --bin-dir или --no-path",
            link.display()
        );
    }
    fs::create_dir_all(dir)?;
    Ok(link)
}

fn link_command(link: &Path, target: &Path) -> Result<Value> {
    let binary = target.join("bin/control-workflow");
    if !link.is_symlink() {
        std::os::unix::fs::symlink(&binary, link)?;
    }
    ensure!(
        fs::canonicalize(link)? == binary,
        "Ссылка ведёт к другой программе"
    );
    let resolved = which("control-workflow");
    let active = resolved
        .as_ref()
        .and_then(|p| fs::canonicalize(p).ok())
        .as_ref()
        == Some(&binary);
    let mut result = json!({"link":link,"active":active,"resolved":resolved});
    if !active {
        let dir = link
            .parent()
            .unwrap()
            .to_string_lossy()
            .replace('\'', "'\\''");
        result["hint"] = json!(format!("export PATH='{dir}':\"$PATH\""));
    }
    Ok(result)
}

pub fn install(c: &Context, args: &Value, package: bool) -> Result<Value> {
    let prefix = s(args, "prefix");
    ensure!(!prefix.is_empty(), "Пустой prefix");
    let requested = crate::config::absolute(prefix)?;
    ensure!(!requested.is_symlink(), "prefix не должен быть symlink");
    let target = location(&requested)?;
    protect_data(c, &target)?;
    for protected in [&location(env!("CARGO_MANIFEST_DIR"))?, &c.program] {
        ensure!(
            !target.starts_with(protected) && !protected.starts_with(&target),
            "prefix должен быть вне исходников и ресурсов"
        );
    }
    let exe = fs::canonicalize(std::env::current_exe()?)?;
    if exe.ends_with("bin/control-workflow") {
        let root = exe.parent().unwrap().parent().unwrap();
        ensure!(
            !target.starts_with(root) && !root.starts_with(&target),
            "Не запускайте install из заменяемого каталога"
        );
        if root.join("distribution-rust.json").try_exists()? {
            validate_manifest(root)?;
        }
    }
    let _lock = install_lock(&target)?;
    let previous = if target.try_exists()? {
        ensure!(!package, "Каталог пакета уже существует");
        Some(validate_manifest(&target)?)
    } else {
        None
    };
    ensure!(
        args["no_path"] != true || args["bin_dir"].is_null(),
        "Выберите --no-path или --bin-dir"
    );
    let link = if package || args["no_path"] == true {
        None
    } else {
        Some(command_link(
            c,
            &target,
            args["bin_dir"].as_str().unwrap_or("~/.local/bin"),
        )?)
    };
    let parent = target.parent().unwrap();
    let stage = tempfile::Builder::new()
        .prefix(".workflow-stage-")
        .tempdir_in(parent)?;
    let mut files = json!({});
    let mut write = |name: &str, bytes: &[u8], executable: bool| -> Result<()> {
        let p = stage.path().join(name);
        fs::create_dir_all(p.parent().unwrap())?;
        fs::write(&p, bytes)?;
        fs::set_permissions(
            &p,
            fs::Permissions::from_mode(if executable { 0o755 } else { 0o644 }),
        )?;
        files[name] = json!(digest(bytes));
        Ok(())
    };
    write("bin/control-workflow", &fs::read(exe)?, true)?;
    for (name, text) in resources::FILES {
        write(name, text.as_bytes(), false)?;
    }
    write(
        "config/defaults.json",
        include_bytes!("../config/defaults.json"),
        false,
    )?;
    write("README.md", include_bytes!("../README.md"), false)?;
    write("README.ru.md", include_bytes!("../README.ru.md"), false)?;
    write(
        "docs/guide/assets/workflow.gif",
        include_bytes!("../docs/guide/assets/workflow.gif"),
        false,
    )?;
    write(
        "docs/guide/assets/workflow.ru.gif",
        include_bytes!("../docs/guide/assets/workflow.ru.gif"),
        false,
    )?;
    write("CHANGELOG.md", include_bytes!("../CHANGELOG.md"), false)?;
    write("LICENSE", include_bytes!("../LICENSE"), false)?;
    store::save_raw(
        &stage.path().join("distribution-rust.json"),
        &json!({"schema_version":1,"implementation":"rust","version":env!("CARGO_PKG_VERSION"),"build":build_info(),"files":files}),
    )?;
    switch_install(stage, &target, previous.as_ref())?;
    let mut result = json!({"build":build_info(),"program_root":target,"files":files.as_object().unwrap().len(),"state_copied":false});
    if let Some(link) = link {
        result["path"] = link_command(&link, &target).map_err(|e| anyhow!(
            "Программа установлена в {}, ошибка ссылки {}: {e}. Повторите install с доступным --bin-dir",
            target.display(), link.display()))?;
    }
    Ok(result)
}

// Exchange directories in one syscall. On error the old prefix is still live.
// For a new prefix refuse even an empty directory created after the preflight.
fn switch_install(stage: tempfile::TempDir, target: &Path, previous: Option<&Value>) -> Result<()> {
    let replace = previous.is_some();
    use std::{ffi::CString, os::unix::ffi::OsStrExt};
    let from = CString::new(stage.path().as_os_str().as_bytes())?;
    let to = CString::new(target.as_os_str().as_bytes())?;
    #[cfg(target_os = "linux")]
    let rc = unsafe {
        libc::syscall(
            libc::SYS_renameat2,
            libc::AT_FDCWD,
            from.as_ptr(),
            libc::AT_FDCWD,
            to.as_ptr(),
            if replace {
                libc::RENAME_EXCHANGE
            } else {
                libc::RENAME_NOREPLACE
            },
        )
    };
    #[cfg(target_os = "macos")]
    let rc = unsafe {
        libc::renamex_np(
            from.as_ptr(),
            to.as_ptr(),
            if replace {
                libc::RENAME_SWAP
            } else {
                libc::RENAME_EXCL
            },
        )
    };
    if rc != 0 {
        return Err(anyhow!(
            "Не удалось атомарно переключить {}: {}. Проверьте права и поддержку файловой системы",
            target.display(),
            std::io::Error::last_os_error()
        ));
    }
    let path = stage.keep();
    if let Some(expected) = previous {
        // A writer outside our installer lock could have added data during staging.
        ensure!(
            !path.is_symlink() && validate_manifest(&path).is_ok_and(|m| m == *expected),
            "Программа в {} уже заменена. Во время установки прежние файлы изменились или недоступны, проверьте {}",
            target.display(),
            path.display()
        );
        fs::remove_dir_all(&path).map_err(|e| {
            anyhow!(
                "Программа в {} уже заменена. Проверьте остатки в {}: {e}",
                target.display(),
                path.display()
            )
        })?;
    }
    Ok(())
}

/// Validate all links before changing any. Foreign entries are never replaced.
pub fn skills(c: &Context, destination: &str, action: &str) -> Result<Value> {
    let destination = location(destination)?;
    let names = [
        "control-list",
        "control-project",
        "control-task",
        "control-start",
        "control-review",
        "control-complete",
        "control-git-publish",
        "control-memory",
        "control-sync",
        "control-update",
    ];
    let pairs = names
        .iter()
        .map(|name| (c.program.join("skills").join(name), destination.join(name)))
        .collect::<Vec<_>>();
    for (source, target) in &pairs {
        ensure!(
            source.join("SKILL.md").is_file(),
            "Нет исходника: {}",
            source.display()
        );
        let present = fs::symlink_metadata(target).is_ok();
        let owned =
            target.is_symlink() && fs::canonicalize(target).ok() == fs::canonicalize(source).ok();
        ensure!(
            !present || owned,
            "Чужой файл или ссылка: {}",
            target.display()
        );
        ensure!(
            action != "check" || owned,
            "Не подключён: {}",
            target.display()
        );
    }
    if action == "install" {
        fs::create_dir_all(&destination)?;
    }
    for (source, target) in &pairs {
        if action == "install" && !target.is_symlink() {
            std::os::unix::fs::symlink(source, target)?;
        } else if action == "remove" && target.is_symlink() {
            fs::remove_file(target)?;
        }
    }
    Ok(json!({"action":action,"links":pairs.iter().map(|(_,p)|p).collect::<Vec<_>>()}))
}

const RELEASES: &str = "https://github.com/Bragaman/control-workflow/releases/download";

fn release_platform(os: &str, arch: &str) -> Result<&'static str> {
    match (os, arch) {
        ("linux", "x86_64") => Ok("linux-x86_64"),
        ("linux", "aarch64") => Ok("linux-aarch64"),
        ("macos", "aarch64") => Ok("macos-aarch64"),
        _ => Err(anyhow!("Платформа не поддерживается: {os}/{arch}")),
    }
}
fn release_version(version: &str) -> Result<&str> {
    ensure!(
        regex::Regex::new(r"^v[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?$")?.is_match(version),
        "Неверная версия выпуска: {version}"
    );
    Ok(version)
}
fn download(url: &str, path: &Path, limit: &str) -> Result<()> {
    let (ok, _, err) = external::output(
        Command::new("curl")
            .args([
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--connect-timeout",
                "15",
                "--max-time",
                "120",
                "--max-filesize",
                limit,
                "--output",
            ])
            .arg(path)
            .arg(url),
        Duration::from_secs(130),
    )?;
    ensure!(ok, "Ошибка загрузки: {}", err.trim());
    Ok(())
}
// Read only regular files and directories; never let tar interpret links or paths.
fn unpack_release(archive: &Path, destination: &Path) -> Result<()> {
    use std::io::Read;
    use std::process::Stdio;
    let mut child = Command::new("gzip")
        .arg("-dc")
        .arg(archive)
        .stdout(Stdio::piped())
        .spawn()?;
    let mut bytes = Vec::new();
    child
        .stdout
        .take()
        .unwrap()
        .take(256 * 1024 * 1024 + 1)
        .read_to_end(&mut bytes)?;
    let status = child.wait()?;
    ensure!(
        status.success() && bytes.len() <= 256 * 1024 * 1024,
        "Повреждённый или слишком большой архив"
    );
    let mut offset = 0usize;
    let mut names = std::collections::HashSet::new();
    while offset + 512 <= bytes.len() {
        let header = &bytes[offset..offset + 512];
        if header.iter().all(|&b| b == 0) {
            return Ok(());
        }
        let octal = |b: &[u8]| -> Result<usize> {
            let s = std::str::from_utf8(b)?.trim_matches(['\0', ' ']);
            Ok(if s.is_empty() {
                0
            } else {
                usize::from_str_radix(s, 8)?
            })
        };
        let expected = octal(&header[148..156])?;
        let sum: usize = header
            .iter()
            .enumerate()
            .map(|(i, &b)| {
                if (148..156).contains(&i) {
                    32
                } else {
                    b as usize
                }
            })
            .sum();
        ensure!(sum == expected, "Ошибка заголовка tar");
        let text = |b: &[u8]| -> Result<String> {
            Ok(std::str::from_utf8(b.split(|&x| x == 0).next().unwrap())?.to_owned())
        };
        let name = text(&header[..100])?;
        let prefix = text(&header[345..500])?;
        let full = if prefix.is_empty() {
            name
        } else {
            format!("{prefix}/{name}")
        };
        let rel = Path::new(&full);
        let mut clean = PathBuf::new();
        for part in rel.components() {
            match part {
                std::path::Component::Normal(p) => clean.push(p),
                std::path::Component::CurDir => (),
                _ => return Err(anyhow!("Недопустимый путь в архиве")),
            }
        }
        let size = octal(&header[124..136])?;
        let start = offset + 512;
        let end = start
            .checked_add(size)
            .ok_or_else(|| anyhow!("Некорректный размер"))?;
        ensure!(end <= bytes.len(), "Обрезанный архив");
        let next = end
            .checked_add(511)
            .ok_or_else(|| anyhow!("Некорректный размер"))?
            / 512
            * 512;
        ensure!(next <= bytes.len(), "Обрезанный архив");
        let target = destination.join(&clean);
        match header[156] {
            b'5' if size == 0 => {
                fs::create_dir_all(&target)?;
            }
            b'0' | 0 if !clean.as_os_str().is_empty() => {
                ensure!(names.insert(clean), "Повтор файла в архиве");
                fs::create_dir_all(target.parent().unwrap())?;
                fs::write(&target, &bytes[start..end])?;
            }
            _ => return Err(anyhow!("Недопустимый тип записи tar")),
        }
        offset = next;
    }
    Err(anyhow!("Обрезанный архив"))
}

pub fn update(c: &Context, version: Option<&str>, check: bool) -> Result<Value> {
    let platform = release_platform(std::env::consts::OS, std::env::consts::ARCH)?;
    let exe = fs::canonicalize(std::env::current_exe()?)?;
    let root = exe
        .parent()
        .and_then(Path::parent)
        .ok_or_else(|| anyhow!("Не удалось определить prefix"))?;
    ensure!(
        exe == root.join("bin/control-workflow") && c.program == root,
        "Запустите установленный bin/control-workflow с его program-root"
    );
    protect_data(c, root)?;
    let installed = validate_manifest(root)?;
    let current = installed["version"]
        .as_str()
        .ok_or_else(|| anyhow!("Нет версии установки"))?;
    let parent = root
        .parent()
        .ok_or_else(|| anyhow!("Нет родительского каталога prefix"))?;
    let temp = tempfile::Builder::new()
        .prefix(".workflow-update-")
        .tempdir_in(parent)?;
    let chosen = if let Some(v) = version {
        release_version(v)?.to_owned()
    } else {
        let path = temp.path().join("latest.json");
        download(
            "https://api.github.com/repos/Bragaman/control-workflow/releases/latest",
            &path,
            "1048576",
        )?;
        let response: Value = serde_json::from_slice(&fs::read(path)?)?;
        release_version(
            response["tag_name"]
                .as_str()
                .ok_or_else(|| anyhow!("Нет tag_name в ответе GitHub"))?,
        )?
        .to_owned()
    };
    if check || chosen.strip_prefix('v') == Some(current) {
        return Ok(
            json!({"build":build_info(),"current":current,"available":chosen,"platform":platform,"status":if check {"checked"} else {"unchanged"}}),
        );
    }
    let archive = format!("control-workflow-{chosen}-{platform}.tar.gz");
    let sums = temp.path().join("SHA256SUMS");
    let file = temp.path().join(&archive);
    download(&format!("{RELEASES}/{chosen}/SHA256SUMS"), &sums, "1048576")?;
    download(
        &format!("{RELEASES}/{chosen}/{archive}"),
        &file,
        "134217728",
    )?;
    let contents = fs::read_to_string(sums)?;
    let matches: Vec<_> = contents
        .lines()
        .filter_map(|l| l.split_once("  "))
        .filter(|(_, name)| *name == archive)
        .collect();
    ensure!(
        matches.len() == 1 && matches[0].0.len() == 64 && digest(&fs::read(&file)?) == matches[0].0,
        "Контрольная сумма поставки не совпала"
    );
    // Older releases run an installer that retains backups. Switch the verified
    // package here so downgrades follow the same rules as upgrades.
    let unpacked = tempfile::Builder::new()
        .prefix(".workflow-stage-")
        .tempdir_in(parent)?;
    unpack_release(&file, unpacked.path())?;
    let manifest = validate_manifest(unpacked.path())?;
    ensure!(
        manifest["version"].as_str() == chosen.strip_prefix('v'),
        "Версия поставки не совпала с выбранной"
    );
    fs::set_permissions(
        unpacked.path().join("bin/control-workflow"),
        fs::Permissions::from_mode(0o755),
    )?;
    let (ok, out, err) = external::output(
        Command::new(unpacked.path().join("bin/control-workflow")).arg("--version"),
        Duration::from_secs(10),
    )
    .map_err(|e| anyhow!("Не удалось проверить запуск новой программы: {e}"))?;
    ensure!(
        ok && out.split_whitespace().nth(1) == chosen.strip_prefix('v'),
        "Бинарник поставки не подтвердил версию {chosen}: {out} {err}"
    );
    let _lock = install_lock(root)?;
    ensure!(
        validate_manifest(root)? == installed,
        "За время загрузки установка изменилась, повторите update"
    );
    switch_install(unpacked, root, Some(&installed))?;
    let result = json!({"program_root":root,"build":manifest["build"],"files":manifest["files"].as_object().unwrap().len(),"state_copied":false});
    Ok(
        json!({"status":"updated","previous":current,"version":chosen,"platform":platform,"installation":result}),
    )
}

#[cfg(test)]
mod update_tests {
    use super::*;
    #[test]
    fn switch_preserves_conflicts_before_and_during_install() {
        let temp = tempfile::tempdir().unwrap();
        let target = temp.path().join("program");
        fs::create_dir_all(target.join("bin")).unwrap();
        fs::write(target.join("bin/control-workflow"), b"old").unwrap();
        store::save_raw(&target.join("distribution-rust.json"),
            &json!({"implementation":"rust","schema_version":1,"files":{"bin/control-workflow":digest(b"old")}})).unwrap();
        let stage = tempfile::tempdir_in(temp.path()).unwrap();
        let path = stage.path().to_owned();
        assert!(switch_install(stage, &target, None).is_err());
        assert!(!path.exists());
        let previous = validate_manifest(&target).unwrap();
        fs::write(target.join("personal"), b"keep").unwrap();
        let stage = tempfile::tempdir_in(temp.path()).unwrap();
        let path = stage.path().to_owned();
        fs::write(path.join("binary"), b"new").unwrap();
        let err = switch_install(stage, &target, Some(&previous)).unwrap_err();
        assert!(err.to_string().contains(path.to_str().unwrap()));
        assert_eq!(fs::read(path.join("personal")).unwrap(), b"keep");
        assert_eq!(fs::read(target.join("binary")).unwrap(), b"new");
    }

    #[test]
    fn platforms_and_versions_are_strict() {
        assert_eq!(
            release_platform("macos", "aarch64").unwrap(),
            "macos-aarch64"
        );
        assert!(release_platform("macos", "x86_64").is_err());
        assert!(release_platform("windows", "x86_64").is_err());
        assert!(release_version("v1.2.3-rc.1").is_ok());
        assert!(release_version("../../latest").is_err());
    }
}
