//! Blob names are part of the signed-off manifest. Share extents, never inodes.
//! The index is only an acceleration hint. No reader depends on it.
use super::{Context, Path, Result, Value, digest, ensure, json, s, store, verify};
use anyhow::Context as _;
use std::{
    collections::BTreeMap,
    fs::{self, File},
    os::unix::{
        ffi::OsStrExt,
        fs::MetadataExt,
        io::{AsRawFd, FromRawFd},
    },
    path::PathBuf,
};

pub(super) const INDEX: &str = ".review-blobs.json";

fn contents(mut f: impl std::io::Read) -> std::io::Result<Vec<u8>> {
    let mut data = Vec::new();
    f.read_to_end(&mut data)?;
    Ok(data)
}

fn blob(path: &Path, write: bool) -> Result<File> {
    let dir = crate::run_temp::open_dir_nofollow(path.parent().unwrap())?;
    let name = std::ffi::CString::new(path.file_name().unwrap().as_bytes())?;
    let flags = if write { libc::O_RDWR } else { libc::O_RDONLY };
    let fd = unsafe {
        libc::openat(
            dir.as_raw_fd(),
            name.as_ptr(),
            flags | libc::O_NONBLOCK | libc::O_NOFOLLOW | libc::O_CLOEXEC,
        )
    };
    if fd < 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    let file = unsafe { File::from_raw_fd(fd) };
    let meta = file.metadata()?;
    ensure!(
        meta.is_file()
            && meta.nlink() == 1
            && meta.uid() == unsafe { libc::geteuid() }
            && meta.mode() & 0o022 == 0,
        "Чужой, связанный или небезопасный blob {}",
        path.display()
    );
    Ok(file)
}

pub(super) fn read(dir: &Path, item: &Value) -> Result<Vec<u8>> {
    let rel = s(item, "blob");
    ensure!(
        rel.strip_prefix("blobs/")
            .is_some_and(|key| key.len() == 64 && key.bytes().all(|b| b.is_ascii_hexdigit())),
        "Недопустимый путь blob {rel}"
    );
    let path = dir.join(rel);
    let data = blob(&path, false)
        .and_then(|f| Ok(contents(f)?))
        .map_err(|e| anyhow::anyhow!("Ошибка чтения blob {}: {e:#}", path.display()))?;
    ensure!(
        digest(&data) == s(item, "sha256"),
        "Повреждён blob снимка {}",
        path.display()
    );
    Ok(data)
}

// Pin both descriptors. Linux compares the bytes under inode locks and changes
// only the physical mapping, even if interrupted or given an outdated hint.
#[cfg(target_os = "linux")]
fn dedupe(source: &File, dest: &File, len: u64) -> Result<()> {
    #[repr(C)]
    struct Header {
        offset: u64,
        length: u64,
        count: u16,
        reserved: u16,
        reserved2: u32,
    }
    #[repr(C)]
    struct Request {
        header: Header,
        fd: i64,
        offset: u64,
        shared: u64,
        status: i32,
        reserved: u32,
    }
    let mut request = Request {
        header: Header {
            offset: 0,
            length: len,
            count: 1,
            reserved: 0,
            reserved2: 0,
        },
        fd: dest.as_raw_fd().into(),
        offset: 0,
        shared: 0,
        status: 0,
        reserved: 0,
    };
    let op = libc::_IOWR::<Header>(0x94, 54);
    // Linux limits each call to 1 GiB.
    while request.offset < len {
        let chunk = (len - request.offset).min(1 << 30);
        request.header.offset = request.offset;
        request.header.length = chunk;
        if unsafe { libc::ioctl(source.as_raw_fd(), op, &mut request) } < 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        if request.status < 0 {
            return Err(std::io::Error::from_raw_os_error(-request.status).into());
        }
        ensure!(
            request.status == 0 && request.shared == chunk,
            "FIDEDUPERANGE: различие или неполный диапазон"
        );
        request.offset += chunk;
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn share(first: &Path, other: &Path, prepared: bool) -> Result<()> {
    use std::io::Write;
    let first_file = blob(first, false)?;
    let meta = first_file.metadata()?;
    let len = meta.len();
    let dest = blob(other, true)?;
    ensure!(dest.metadata()?.len() == len, "Размеры blob различаются");
    if len == 0 {
        return Ok(());
    }
    // Btrfs can copy small inline items even on successful deduplication.
    // Force an ordinary extent only when the first duplicate actually appears.
    // Compression can fit even a full block into an inline item.
    if !prepared && len <= meta.blksize() {
        let mut seed = tempfile::tempfile_in(other.parent().unwrap())?;
        seed.set_len(2 * meta.blksize())?;
        seed.write_all(&contents(&first_file)?)?;
        seed.sync_data()?;
        seed.set_len(len)?;
        seed.sync_data()?;
        dedupe(&seed, &blob(first, true)?, len)?;
        return dedupe(&seed, &dest, len);
    }
    dedupe(&first_file, &dest, len)
}

// Value = path relative to the state and whether a second copy has shared it.
#[cfg(target_os = "linux")]
type Index = BTreeMap<String, (PathBuf, bool)>;

#[cfg(target_os = "linux")]
fn cached_source(c: &Context, old: &Path, sha: &str) -> Result<PathBuf> {
    let parts = old
        .to_str()
        .context("Путь blob")?
        .split('/')
        .collect::<Vec<_>>();
    let ["runs", run, "reviews", id, "blobs", key] = parts.as_slice() else {
        anyhow::bail!("Путь вне архива")
    };
    store::ident(run)?;
    store::ident(id)?;
    ensure!(
        key.len() == 64 && key.bytes().all(|b| b.is_ascii_hexdigit()),
        "Имя blob"
    );
    let path = c.root.join(old);
    ensure!(
        digest(&contents(blob(&path, false)?)?) == sha,
        "SHA-256 источника изменился"
    );
    Ok(path)
}

#[cfg(target_os = "linux")]
fn merge(c: &Context, index: &mut Index, sha: &str, path: &Path, strict: bool) -> Result<()> {
    if let Some((old, ready)) = index.get_mut(sha) {
        // Only compact() builds the whole map from freshly verified snapshots.
        let source = if strict {
            Ok(c.root.join(&*old))
        } else {
            cached_source(c, old, sha)
        };
        match source.and_then(|first| share(&first, path, *ready)) {
            Ok(()) => {
                *ready = true;
                return Ok(());
            }
            Err(e) if strict => anyhow::bail!(
                "Не удалось разделить блоки {} и {}: {e:#}",
                old.display(),
                path.display()
            ),
            Err(_) => {} // Stale hint or unsupported filesystem. Both originals survive.
        }
    }
    index.insert(
        sha.to_owned(),
        (path.strip_prefix(&c.root)?.to_owned(), false),
    );
    Ok(())
}

#[cfg(target_os = "linux")]
fn load_index(file: &Path) -> Result<Index> {
    match file.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Index::new()),
        Err(e) => Err(e.into()),
        Ok(meta) => {
            ensure!(
                meta.is_file() && meta.mode() & 0o777 == 0o600,
                "Небезопасный индекс ревью"
            );
            Ok(serde_json::from_slice(&contents(blob(file, false)?)?)?)
        }
    }
}

#[cfg(target_os = "linux")]
pub(super) fn record(c: &Context, dir: &Path, frozen: &Value) -> Result<()> {
    let file = c.root.join(INDEX);
    let mut index = load_index(&file)?;
    for item in frozen["manifest"]["files"].as_object().unwrap().values() {
        merge(
            c,
            &mut index,
            s(item, "sha256"),
            &dir.join(s(item, "blob")),
            false,
        )?;
    }
    store::atomic(&file, &serde_json::to_vec(&index)?)
}

// A partial listing must never look like an empty archive. Discover journals
// directly instead of relying on the best-effort run listing used by the UI.
fn journals(c: &Context) -> Result<Vec<PathBuf>> {
    let root = c.root.join("runs");
    let mut files = Vec::new();
    match root.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(files),
        meta => ensure!(
            meta?.is_dir(),
            "Неверный каталог запусков {}",
            root.display()
        ),
    }
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        let dir = entry.path();
        ensure!(
            !kind.is_symlink(),
            "Ссылка в каталоге запусков {}",
            dir.display()
        );
        if !kind.is_dir() {
            continue;
        }
        let ledger = dir.join("agent-review.json");
        match ledger.symlink_metadata() {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            meta => ensure!(
                meta.with_context(|| format!("Нет доступа к {}", ledger.display()))?
                    .is_file(),
                "Неверный журнал {}",
                ledger.display()
            ),
        }
        let state = dir.join("state.json");
        ensure!(
            state
                .symlink_metadata()
                .with_context(|| format!("Нет доступа к {}", state.display()))?
                .is_file(),
            "Неверный файл запуска {}",
            state.display()
        );
        let run = c.read(&state)?;
        ensure!(
            c.run_file(s(&run, "id"))? == state,
            "ID запуска не совпадает с каталогом {}",
            dir.display()
        );
        files.push(ledger);
    }
    files.sort();
    Ok(files)
}

pub(super) fn compact(c: &Context, apply: bool) -> Result<Value> {
    let mut attempts = Vec::new();
    let mut entries = Vec::new();
    let mut unique = BTreeMap::new();
    let mut total = 0;
    for file in journals(c)? {
        let ledger = c.read(&file)?;
        for a in ledger["attempts"].as_array().context("Нет attempts")? {
            let dir = file
                .parent()
                .unwrap()
                .join("reviews")
                .join(store::ident(s(a, "id"))?);
            let snapshot = dir.join("snapshot.json");
            ensure!(
                Path::new(s(a, "snapshot")) == snapshot,
                "Неверный путь снимка {}",
                snapshot.display()
            );
            let frozen = verify(c, a)?;
            for item in frozen["manifest"]["files"].as_object().unwrap().values() {
                let path = dir.join(s(item, "blob"));
                let len = path.metadata()?.len();
                let sha = s(item, "sha256").to_owned();
                total += len;
                unique.insert(sha.clone(), len);
                entries.push((sha, path));
            }
            attempts.push(a.clone());
        }
    }
    if apply {
        #[cfg(not(target_os = "linux"))]
        anyhow::bail!("FIDEDUPERANGE доступен на Linux");
        #[cfg(target_os = "linux")]
        {
            let file = c.root.join(INDEX);
            let previous = load_index(&file).context(
                "Проверьте .review-blobs.json и переместите повреждённый индекс отдельно",
            )?;
            ensure!(
                !entries.is_empty() || previous.is_empty(),
                "Пустая история при непустом индексе ревью"
            );
            let mut index = Index::new();
            for (sha, path) in &entries {
                merge(c, &mut index, sha, path, true)?;
            }
            for a in &attempts {
                verify(c, a)?;
            }
            store::atomic(&file, &serde_json::to_vec(&index)?)?;
        }
    }
    let bytes = unique.values().sum::<u64>();
    Ok(
        json!({"applied":apply,"snapshots":attempts.len(),"files":entries.len(),"unique":unique.len(),
        "logical_bytes":total,"unique_bytes":bytes,"duplicate_bytes":total-bytes}),
    )
}
