use crate::{
    args::s,
    config::{Context, location},
};
use anyhow::{Result, anyhow, bail, ensure};
use serde_json::{Value, json};
#[cfg(target_os = "linux")]
use std::fs;
use std::{
    io::{Read, Seek, SeekFrom},
    os::fd::AsRawFd,
    os::unix::process::CommandExt,
    path::Path,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};
// Only errors from spawn identify the executable. Opening a temporary file
// or connecting to a socket can fail with the same OS error.
#[derive(Debug)]
pub(crate) struct SpawnError(String);

impl std::fmt::Display for SpawnError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

pub(crate) fn spawn(cmd: &mut Command) -> Result<std::process::Child> {
    cmd.spawn().map_err(|error| {
        let name = cmd.get_program().to_string_lossy();
        let message = SpawnError(format!("Не удалось запустить {name}: {error}"));
        anyhow::Error::new(error).context(message)
    })
}

/// Output is spooled to anonymous files so neither stream can fill a pipe.
pub fn output(cmd: &mut Command, timeout: Duration) -> Result<(bool, String, String)> {
    output_with_input(cmd, timeout, Stdio::null())
}

pub(crate) fn output_with_input(
    cmd: &mut Command,
    timeout: Duration,
    input: Stdio,
) -> Result<(bool, String, String)> {
    output_in(cmd, timeout, input, &tempfile::env::temp_dir())
}

fn output_in(
    cmd: &mut Command,
    timeout: Duration,
    input: Stdio,
    directory: &Path,
) -> Result<(bool, String, String)> {
    let mut out = tempfile::tempfile_in(directory)?;
    let mut err = tempfile::tempfile_in(directory)?;
    let mut child = spawn(
        cmd.stdin(input)
            .stdout(out.try_clone()?)
            .stderr(err.try_clone()?),
    )?;
    let start = Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if start.elapsed() >= timeout {
            let _ = child.kill();
            let _ = child.wait();
            bail!("Превышено время ожидания внешней команды");
        }
        thread::sleep(Duration::from_millis(2));
    };
    ensure!(
        status.code().is_some(),
        "Внешняя команда завершена сигналом; исход операции неизвестен"
    );
    out.seek(SeekFrom::Start(0))?;
    err.seek(SeekFrom::Start(0))?;
    let mut stdout = String::new();
    let mut stderr = String::new();
    out.read_to_string(&mut stdout)?;
    err.read_to_string(&mut stderr)?;
    Ok((status.success(), stdout, stderr))
}
pub fn command(argv: &[&str]) -> Result<String> {
    command_in(argv, &tempfile::env::temp_dir())
}

fn command_in(argv: &[&str], directory: &Path) -> Result<String> {
    ensure!(!argv.is_empty(), "Пустая команда");
    let (ok, out, err) = output_in(
        Command::new(argv[0]).args(&argv[1..]),
        Duration::from_secs(60),
        Stdio::null(),
        directory,
    )?;
    ensure!(
        ok,
        "{}",
        if err.trim().is_empty() {
            out.trim()
        } else {
            err.trim()
        }
    );
    Ok(out)
}
pub fn detach(cmd: &mut Command, log: &Path) -> Result<u32> {
    let f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(log)?;
    cmd.stdin(Stdio::null()).stdout(f.try_clone()?).stderr(f);
    unsafe {
        cmd.pre_exec(|| {
            if libc::setsid() < 0 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let mut child = cmd.spawn()?;
    let pid = child.id();
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(pid)
}
/// Acquired before persisting an intent, inherited before exec, released on exit.
/// The descriptor remains locked even if the parent is killed during a mutation.
pub struct ProcessLease(std::fs::File);
impl ProcessLease {
    pub fn create(path: &Path) -> Result<Self> {
        let file = std::fs::OpenOptions::new()
            .create_new(true)
            .read(true)
            .write(true)
            .open(path)?;
        ensure!(
            unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0,
            "Не удалось удержать process lease: {}",
            std::io::Error::last_os_error()
        );
        Ok(Self(file))
    }
    pub fn inherit(&self, cmd: &mut Command) {
        let fd = self.0.as_raw_fd();
        unsafe {
            cmd.pre_exec(move || {
                if libc::fcntl(fd, libc::F_SETFD, 0) < 0 {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }
    }
}
/// The launcher seals its own descriptor before spawning herdr or Git; mutations
/// use separate leases so orphaned children cannot be mistaken for finished work.
pub fn detach_launcher(cmd: &mut Command, log: &Path, path: &Path) -> Result<u32> {
    let lease = ProcessLease::create(path)?;
    cmd.env(
        "CONTROL_WORKFLOW_LAUNCHER_FD",
        lease.0.as_raw_fd().to_string(),
    );
    lease.inherit(cmd);
    detach(cmd, log)
}
pub fn seal_launcher_fd() -> Result<()> {
    if let Ok(value) = std::env::var("CONTROL_WORKFLOW_LAUNCHER_FD") {
        let fd: i32 = value.parse()?;
        ensure!(
            fd > 2 && unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) } == 0,
            "Не удалось защитить launcher lease descriptor"
        );
    }
    Ok(())
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ProcessState {
    Alive,
    Absent,
    Unknown,
}
impl ProcessState {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Alive => "alive",
            Self::Absent => "absent",
            Self::Unknown => "unknown",
        }
    }
    pub fn alive(self) -> Option<bool> {
        match self {
            Self::Alive => Some(true),
            Self::Absent => Some(false),
            Self::Unknown => None,
        }
    }
}
pub fn launcher_state(r: &Value) -> ProcessState {
    use ProcessState::*;
    if r["launcher_spawn_failed"] == true {
        return Absent;
    }
    if let Some(path) = r["launcher_lease"].as_str() {
        return lease_state(Path::new(path));
    }
    let pid = r["worker_pid"].as_i64().unwrap_or(0);
    if pid <= 0 {
        return Unknown;
    }
    let saved = &r["worker_identity"];
    // Without a saved identity, a mismatch cannot prove that the launcher exited.
    if saved.is_null() {
        return Unknown;
    }
    let current = identity(std::process::id() as i64);
    if let Some(current) = &current {
        if !saved["boot_id"].is_null() && saved["boot_id"] != current["boot_id"] {
            return Absent;
        }
        #[cfg(target_os = "linux")]
        if saved["pid_namespace"].is_null() || saved["pid_namespace"] != current["pid_namespace"] {
            // A PID can be absent or reused here while the host launcher is alive.
            // Matching legacy identity is positive evidence; absence is not.
            return if pid_alive(pid) && process_running(pid) && identity_matches(pid, saved) {
                Alive
            } else {
                Unknown
            };
        }
    } else {
        return Unknown;
    }
    if !pid_alive(pid) {
        return Absent;
    }
    match identity(pid) {
        Some(actual) if actual == *saved => {
            if process_running(pid) {
                Alive
            } else {
                Absent
            }
        }
        Some(_) => Absent,
        None => Unknown,
    }
}
pub fn lease_state(path: &Path) -> ProcessState {
    use ProcessState::*;
    let Ok(file) = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(path)
    else {
        return Unknown;
    };
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
        return Absent;
    }
    if std::io::Error::last_os_error().raw_os_error() == Some(libc::EWOULDBLOCK) {
        Alive
    } else {
        Unknown
    }
}
pub fn worktree_mutation_state(r: &Value) -> ProcessState {
    r["worktree_intent"]["lease"]
        .as_str()
        .map(|p| lease_state(Path::new(p)))
        .unwrap_or(ProcessState::Unknown)
}
pub fn error_code(error: &anyhow::Error) -> String {
    if let Some(unavailable) = error.downcast_ref::<crate::hc::ConnectionUnavailable>() {
        return unavailable.code().into();
    }
    serde_json::from_str::<Value>(&error.to_string())
        .ok()
        .and_then(|v| v["error"]["code"].as_str().map(str::to_owned))
        .unwrap_or("panel_error".into())
}
pub fn pid_alive(pid: i64) -> bool {
    pid > 0
        && (unsafe { libc::kill(pid as i32, 0) } == 0
            || std::io::Error::last_os_error().raw_os_error() == Some(libc::EPERM))
}
#[cfg(target_os = "linux")]
pub fn identity(pid: i64) -> Option<Value> {
    let stat = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let fields: Vec<_> = stat.rsplit_once(')')?.1.split_whitespace().collect();
    Some(
        json!({"boot_id":fs::read_to_string("/proc/sys/kernel/random/boot_id").ok()?.trim(),"start_ticks":fields.get(19)?,"pid_namespace":fs::read_link("/proc/self/ns/pid").ok()?.to_string_lossy()}),
    )
}
#[cfg(target_os = "linux")]
pub fn process_running(pid: i64) -> bool {
    fs::read_to_string(format!("/proc/{pid}/stat"))
        .ok()
        .and_then(|v| {
            v.rsplit_once(')')
                .map(|(_, f)| !f.trim_start().starts_with('Z'))
        })
        .unwrap_or(false)
}
#[cfg(target_os = "macos")]
#[repr(C)]
struct BsdInfo {
    fields: [u32; 12],
    comm: [u8; 16],
    name: [u8; 32],
    tail: [u32; 5],
    nice: i32,
    start_sec: u64,
    start_usec: u64,
}
#[cfg(target_os = "macos")]
fn mac_info(pid: i64) -> Option<BsdInfo> {
    #[link(name = "proc")]
    unsafe extern "C" {
        fn proc_pidinfo(
            pid: i32,
            flavor: i32,
            arg: u64,
            buffer: *mut std::ffi::c_void,
            size: i32,
        ) -> i32;
    }
    let mut v = std::mem::MaybeUninit::<BsdInfo>::uninit();
    let size = std::mem::size_of::<BsdInfo>() as i32;
    if unsafe { proc_pidinfo(pid as i32, 3, 0, v.as_mut_ptr().cast(), size) } == size {
        Some(unsafe { v.assume_init() })
    } else {
        None
    }
}
#[cfg(target_os = "macos")]
pub fn identity(pid: i64) -> Option<Value> {
    let v = mac_info(pid)?;
    Some(
        json!({"boot_id":command(&["/usr/sbin/sysctl","-n","kern.boottime"]).ok()?.trim(),"start_sec":v.start_sec,"start_usec":v.start_usec}),
    )
}
#[cfg(target_os = "macos")]
pub fn process_running(pid: i64) -> bool {
    mac_info(pid).is_some_and(|v| v.fields[1] != 5)
}
pub fn launcher_may_be_alive(r: &Value) -> bool {
    // Internal recovery guards must treat unknown visibility as potentially alive.
    launcher_state(r) != ProcessState::Absent
}
/// Older records predate pid_namespace; positive identity still remains useful.
pub fn identity_matches(pid: i64, saved: &Value) -> bool {
    identity(pid).is_some_and(|mut actual| {
        if saved["pid_namespace"].is_null() {
            actual.as_object_mut().unwrap().remove("pid_namespace");
        }
        actual == *saved
    })
}
pub fn request_alive(r: &Value) -> bool {
    request_state(r) == ProcessState::Alive
}
pub fn request_state(r: &Value) -> ProcessState {
    // The launcher already implements conservative identity/namespace checks.
    launcher_state(&json!({"worker_pid":r["pid"],"worker_identity":r["identity"]}))
}
pub fn machine_id() -> Result<String> {
    #[cfg(target_os = "linux")]
    {
        Ok(fs::read_to_string("/etc/machine-id")?.trim().into())
    }
    #[cfg(target_os = "macos")]
    {
        // Reopening an existing hc terminal must work after its scratch
        // directory (which TMPDIR can point to) has been removed.
        let text = command_in(
            &["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            Path::new("/tmp"),
        )?;
        let re = regex::Regex::new(r#""IOPlatformUUID"\s*=\s*"([^"\n]+)""#)?;
        Ok(re
            .captures(&text)
            .ok_or_else(|| anyhow!("Нет machine identity"))?[1]
            .into())
    }
}
impl Context {
    pub fn require_herdr(&self) -> Result<()> {
        ensure!(
            self.session.is_some() || std::env::var("HERDR_ENV").as_deref() == Ok("1"),
            "Укажите --herdr-session NAME или запустите команду внутри herdr. Состояние задачи не меняется"
        );
        Ok(())
    }
    pub fn herdr_text(
        &self,
        args: &[&str],
        session: Option<&str>,
        timeout: Duration,
    ) -> Result<String> {
        let selected = session.or(self.session.as_deref());
        ensure!(
            selected.is_some() || std::env::var("HERDR_ENV").as_deref() == Ok("1"),
            "Укажите --herdr-session NAME или запустите команду внутри herdr"
        );
        let mut cmd = Command::new(self.machine["herdr_executable"].as_str().unwrap_or("herdr"));
        if let Some(sel) = selected {
            cmd.args(["--session", sel]);
        }
        cmd.args(args);
        let (ok, out, err) = output(&mut cmd, timeout)?;
        ensure!(
            ok,
            "{}",
            if err.trim().is_empty() {
                out.trim()
            } else {
                err.trim()
            }
        );
        Ok(out)
    }
    pub fn herdr(&self, args: &[&str], session: Option<&str>) -> Result<Value> {
        self.herdr_timeout(args, session, Duration::from_secs(60))
    }
    pub fn herdr_timeout(
        &self,
        args: &[&str],
        session: Option<&str>,
        timeout: Duration,
    ) -> Result<Value> {
        let text = self.herdr_text(args, session, timeout)?;
        // herdr 0.9.3 acknowledges these commands with exit status and no body.
        // Creation/start/probes must still return evidence; never infer it here.
        if text.trim().is_empty()
            && matches!(
                args.get(..2),
                Some(
                    ["pane", "rename"]
                        | ["pane", "close"]
                        | ["pane", "run"]
                        | ["tab", "rename"]
                        | ["tab", "close"]
                        | ["workspace", "close"]
                        | ["notification", "show"]
                )
            )
        {
            return Ok(json!({}));
        }
        let v: Value = serde_json::from_str(&text)?;
        ensure!(v.get("error").is_none(), "{v}");
        ensure!(v["result"].is_object(), "Некорректный ответ herdr");
        Ok(v["result"].clone())
    }
    pub fn namespace(&self, selected: Option<&str>) -> Result<Value> {
        let selected = selected.or(self.session.as_deref());
        let mut cmd = Command::new(self.machine["herdr_executable"].as_str().unwrap_or("herdr"));
        if let Some(sel) = selected {
            cmd.args(["--session", sel]);
        }
        cmd.args(["session", "list", "--json"]);
        let (ok, out, err) = output(&mut cmd, Duration::from_secs(60))?;
        ensure!(
            ok,
            "Не удалось проверить namespace herdr: {err}. При запрете сокета песочницей повторите ту же команду вне неё с разрешением"
        );
        let v: Value = serde_json::from_str(&out)?;
        let inherited = std::env::var("HERDR_SOCKET_PATH").ok();
        let matches = v["sessions"]
            .as_array()
            .ok_or_else(|| anyhow!("Некорректный список session"))?
            .iter()
            .filter(|v| {
                if let Some(sel) = selected {
                    v["name"] == sel
                } else {
                    inherited
                        .as_ref()
                        .is_some_and(|p| location(p).ok() == location(s(v, "socket_path")).ok())
                }
            })
            .collect::<Vec<_>>();
        ensure!(
            matches.len() == 1,
            "Не удалось однозначно определить namespace herdr; укажите --herdr-session NAME"
        );
        let item = matches[0];
        Ok(
            json!({"session":item["name"],"socket":location(s(item,"socket_path"))?,"machine":machine_id()?,"uid":unsafe{libc::getuid()}}),
        )
    }
    pub fn new_namespace(&self) -> Result<Value> {
        if crate::freehand::enabled(&self.settings) {
            Ok(json!({"machine":machine_id()?, "uid":unsafe{libc::getuid()}, "kind":"local"}))
        } else if crate::hc::enabled(&self.settings) {
            crate::hc::namespace(
                self,
                self.machine["hc_session"].as_str().unwrap_or("default"),
            )
        } else {
            self.require_herdr()?;
            self.namespace(None)
        }
    }
    pub fn check_namespace(&self, r: &Value) -> Result<()> {
        if crate::freehand::enabled(r) {
            ensure!(
                r["herdr_namespace"]["machine"] == machine_id()?
                    && r["herdr_namespace"]["uid"] == unsafe { libc::getuid() },
                "FreeHand принадлежит другой машине или пользователю; видимость процесса неизвестна, повтор запрещён"
            );
            return Ok(());
        }
        if crate::hc::enabled(r) {
            return crate::hc::check(self, r);
        }
        if let Some(ns) = r.get("herdr_namespace").filter(|v| !v.is_null()) {
            ensure!(
                self.namespace(ns["session"].as_str())? == *ns,
                "Namespace сохранённого запуска изменился; нужна явная сверка"
            );
        }
        Ok(())
    }
}
pub fn capabilities(adapter: &str) -> Value {
    if adapter == crate::hc::FREEHAND {
        json!({"interactive_start":true,"assignment_confirmation":false,"resume_by_id":false,"session_id_capture":false,"turn_events":false,"platforms_tested":["linux"],"experimental":true})
    } else if adapter == crate::freehand::ADAPTER {
        json!({"interactive_start":false,"headless_start":true,"assignment_confirmation":false,"resume_by_id":false,"session_id_capture":false,"turn_events":false,"platforms_tested":["linux"],"experimental":true})
    } else if adapter == crate::hc::ADAPTER {
        json!({"interactive_start":true,"assignment_confirmation":true,"resume_by_id":true,"session_id_capture":true,"turn_events":true,"platforms_tested":["linux"]})
    } else if adapter == "herdr-claude" {
        json!({"interactive_start":true,"assignment_confirmation":true,"resume_by_id":false,"session_id_capture":false,"turn_events":false,"platforms_tested":[],"experimental":true})
    } else {
        json!({"interactive_start":true,"assignment_confirmation":true,"resume_by_id":false,"session_id_capture":true,"turn_events":false,"platforms_tested":["linux"]})
    }
}
pub fn agent_kind<'a>(c: &'a Context, r: &'a Value) -> &'static str {
    if r["adapter"].as_str().unwrap_or(s(&c.settings, "adapter")) == "herdr-claude" {
        "claude"
    } else {
        "codex"
    }
}
pub fn start_args(
    c: &Context,
    r: &mut Value,
    t: &Value,
    cwd: &Path,
    assignment: &Path,
) -> Vec<String> {
    let kind = agent_kind(c, r);
    let mut a = vec![
        "agent".into(),
        "start".into(),
        format!("cp-{}", s(r, "id").trim_start_matches("run-")),
        "--kind".into(),
        kind.into(),
        "--pane".into(),
        s(r, "pane").into(),
        "--timeout".into(),
        c.settings["agent_start_timeout_ms"].to_string(),
        "--".into(),
    ];
    a.extend(agent_args(c, r, t, cwd, assignment));
    a
}
pub fn agent_args(
    c: &Context,
    r: &mut Value,
    t: &Value,
    cwd: &Path,
    assignment: &Path,
) -> Vec<String> {
    let mut a = Vec::new();
    if agent_kind(c, r) == "claude" {
        if r["requested_agent_session_id"].is_null() {
            r["requested_agent_session_id"] = json!(uuid::Uuid::new_v4().to_string());
        }
        a.extend([
            "--session-id".into(),
            s(r, "requested_agent_session_id").into(),
            "--permission-mode".into(),
            "default".into(),
            "--effort".into(),
            s(r, "reasoning_effort").into(),
        ]);
    } else {
        a.extend([
            "--sandbox".into(),
            "workspace-write".into(),
            "--cd".into(),
            cwd.to_string_lossy().into(),
            "--config".into(),
            format!("model_reasoning_effort={}", s(r, "reasoning_effort")),
        ]);
    }
    if r["model"] != "default" {
        a.extend(["--model".into(), s(r, "model").into()]);
    }
    let mut dirs = vec![c.root.clone()];
    if let Some(wts) = r["worktrees"].as_array() {
        dirs.extend(
            wts.iter()
                .skip(1)
                .map(|w| Path::new(s(w, "path")).to_path_buf()),
        );
    }
    dirs.dedup();
    for dir in dirs {
        if dir != cwd {
            a.extend(["--add-dir".into(), dir.to_string_lossy().into()]);
        }
    }
    a.push(format!(
        "{}: Прочитай задание {} и выполни его. Покажи результат в чате.",
        s(t, "id"),
        assignment.display()
    ));
    a
}
