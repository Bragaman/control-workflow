//! macOS has no Linux subreaper or pidfds. Reject active runs instead of
//! signalling processes by PID. No periodic sweep or cross-run cache moves.
use super::*;
use std::{ffi::CString, os::unix::ffi::OsStrExt};

fn exclusive(temp: &RunTemp, record: &Value) -> Result<File> {
    let lease = temp.lease(record)?;
    ensure!(
        lock(&lease, libc::LOCK_EX)?,
        "Завершите temp-exec и его потомков перед уборкой"
    );
    Ok(lease)
}

pub fn stop_task(c: &Context, task: &Value) -> Result<()> {
    for run in c.runs()?.into_iter().filter(|r| r["task"] == task["id"]) {
        let temp = RunTemp::for_saved_run(c, &run)?;
        if let Some((_, record)) = temp.existing()? {
            exclusive(&temp, &record)?;
        }
    }
    Ok(())
}

fn rename_new(fd: i32, from: &Path, to: &Path) -> io::Result<()> {
    let from = CString::new(from.as_os_str().as_bytes())?;
    let to = CString::new(to.as_os_str().as_bytes())?;
    if unsafe { libc::renameatx_np(fd, from.as_ptr(), fd, to.as_ptr(), libc::RENAME_EXCL) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn ensure_idle(path: &Path) -> Result<()> {
    // Apple's lsof +D may exit 1 if only some of the listed files are in use.
    // Keep a known descriptor open and require an exact match, so an empty
    // response or a warning is never mistaken for a successful inspection.
    let probe = open_dir(path)?;
    let expected = format!("p{}\nf{}\n", std::process::id(), probe.as_raw_fd());
    let (_, out, err) = external::output(
        Command::new("/usr/sbin/lsof")
            .args(["-nP", "-Fpf", "+D"])
            .arg(path),
        Duration::from_secs(30),
    )?;
    ensure!(
        err.is_empty() && out == expected,
        "Временный каталог занят или проверка lsof не подтвердила его доступность: {} {err}",
        path.display()
    );
    Ok(())
}

pub(super) fn open_dir(path: &Path) -> io::Result<File> {
    OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW_ANY)
        .open(path)
}

struct Entry {
    path: PathBuf,
    inode: u64,
    parent: u64,
    directory: bool,
}

// Check all ownership and mount boundaries before deleting anything. Never
// descend into symlinks. Keep postorder for nonrecursive unlinkat/rmdir.
fn collect(path: &Path, dev: u64, parent: u64, entries: &mut Vec<Entry>) -> Result<()> {
    for entry in fs::read_dir(path)? {
        let path = entry?.path();
        let meta = fs::symlink_metadata(&path)?;
        ensure!(
            meta.uid() == uid()
                && meta.dev() == dev
                && (meta.is_dir() || meta.is_file() || meta.is_symlink()),
            "Чужой или специальный объект во временных данных: {}",
            path.display()
        );
        if meta.is_dir() {
            collect(&path, dev, meta.ino(), entries)?;
        }
        entries.push(Entry {
            path,
            inode: meta.ino(),
            parent,
            directory: meta.is_dir(),
        });
    }
    Ok(())
}

fn unlink(entry: &Entry, dev: u64) -> Result<()> {
    let dir = open_dir(entry.path.parent().unwrap())?;
    let parent = dir.metadata()?;
    ensure!(
        parent.dev() == dev && parent.ino() == entry.parent && parent.uid() == uid(),
        "Родительский каталог заменён"
    );
    let fd = dir.as_raw_fd();
    // A replacement at the original name after this claim cannot be unlinked.
    let original = Path::new(entry.path.file_name().unwrap());
    let claim = PathBuf::from(format!(".unlink-{}", uuid::Uuid::new_v4()));
    rename_new(fd, original, &claim)?;
    if let Err(error) = unlink_claim(fd, &claim, entry, dev) {
        rename_new(fd, &claim, original).with_context(|| {
            format!("{error:#}. Объект сохранён под именем {}", claim.display())
        })?;
        return Err(error);
    }
    Ok(())
}

fn unlink_claim(fd: i32, claim: &Path, entry: &Entry, dev: u64) -> Result<()> {
    let name = CString::new(claim.as_os_str().as_bytes())?;
    let mut stat = std::mem::MaybeUninit::uninit();
    if unsafe {
        libc::fstatat(
            fd,
            name.as_ptr(),
            stat.as_mut_ptr(),
            libc::AT_SYMLINK_NOFOLLOW,
        )
    } != 0
    {
        return Err(io::Error::last_os_error().into());
    }
    let stat = unsafe { stat.assume_init() };
    ensure!(
        stat.st_dev as u64 == dev && stat.st_ino == entry.inode && stat.st_uid == uid(),
        "Объект заменён перед удалением: {}",
        entry.path.display()
    );
    let flags = if entry.directory {
        libc::AT_REMOVEDIR
    } else {
        0
    };
    if unsafe { libc::unlinkat(fd, name.as_ptr(), flags) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}

pub(super) fn remove(temp: &RunTemp) -> Result<&'static str> {
    let Some((path, record)) = temp.existing()? else {
        return Ok("absent");
    };
    let _lease = exclusive(temp, &record)?;
    if path == temp.path {
        rename_new(libc::AT_FDCWD, &path, &temp.quarantined)?;
    }
    let result = (|| {
        let path = &temp.quarantined;
        let meta = open_dir(path)?.metadata()?;
        ensure!(
            identity(&meta) == record["directory"] && meta.uid() == uid(),
            "Временный каталог заменён перед удалением"
        );
        let parent = open_dir(path.parent().unwrap())?.metadata()?;
        ensure!(
            parent.dev() == meta.dev(),
            "Временные данные находятся на другом томе"
        );
        let mut entries = Vec::new();
        collect(path, meta.dev(), meta.ino(), &mut entries)?;
        ensure_idle(path)?;
        for entry in &entries {
            unlink(entry, meta.dev())?;
        }
        unlink(
            &Entry {
                path: path.clone(),
                inode: meta.ino(),
                parent: parent.ino(),
                directory: true,
            },
            meta.dev(),
        )?;
        Ok("removed")
    })();
    if let Err(error) = &result {
        rename_new(libc::AT_FDCWD, &temp.quarantined, &temp.path).with_context(|| {
            format!(
                "{error:#}. Данные сохранены в {}",
                temp.quarantined.display()
            )
        })?;
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replacement_after_inventory_survives_cleanup() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().canonicalize().unwrap();
        let meta = root.metadata().unwrap();
        let path = root.join("file");
        fs::write(&path, "original").unwrap();
        let mut entries = Vec::new();
        collect(&root, meta.dev(), meta.ino(), &mut entries).unwrap();
        fs::rename(&path, root.join("saved")).unwrap();
        fs::write(&path, "replacement").unwrap();
        assert!(unlink(&entries[0], meta.dev()).is_err());
        assert_eq!(fs::read_to_string(path).unwrap(), "replacement");
    }
}
