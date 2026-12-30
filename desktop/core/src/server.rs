use std::env;
use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

pub const MISSING_FILES: &str =
    "Some of Zenzlai's files are missing. Put Zenzlai.exe back in its folder.";
pub const NOT_STARTED: &str = "Zenzlai could not start.";

#[derive(Debug, PartialEq, Eq)]
pub enum ServerEvent {
    Ready(u16),
    Failed(String),
    Exited,
}

/// The running Python server. Dropping it ends the server and everything the server started.
pub struct Server {
    child: Child,
    input: ChildStdin,
    group: Group,
    stopping: Arc<AtomicBool>,
}

pub fn find_python(home: &Path) -> Result<PathBuf, String> {
    let python = home.join("python").join("python.exe");
    if python.is_file() {
        Ok(python)
    } else {
        Err(MISSING_FILES.into())
    }
}

/// A `state` folder next to the program wins: that is a copy to carry around. An installed Zenzlai has none,
/// so an update of the program folder cannot touch the person's settings.
pub fn state_folder(home: &Path, app_data: &Path) -> PathBuf {
    let own = home.join("state");
    if own.is_dir() {
        own
    } else {
        app_data.to_path_buf()
    }
}

/// The engine needs Microsoft's C++ files, which not every PC has. They lie next to Python, and come last,
/// so that newer ones of the PC win.
fn search_path(python: &Path) -> OsString {
    let mut path = env::var_os("PATH").unwrap_or_default();
    if let Some(folder) = python.parent() {
        path.push(";");
        path.push(folder);
    }
    path
}

impl Server {
    pub fn start(
        python: &Path,
        home: &Path,
        state: &Path,
        on_event: impl Fn(ServerEvent) + Send + 'static,
    ) -> Result<Server, String> {
        let script = home.join("app").join("server.py");
        if !script.is_file() {
            return Err(MISSING_FILES.into());
        }
        let log = fs::create_dir_all(state)
            .and_then(|_| File::create(state.join("desktop.log")))
            .map_err(not_started)?;
        let group = Group::new()?;
        let mut command = Command::new(python);
        command
            .arg(script)
            .arg("--desktop")
            .current_dir(home)
            .env("PYTHONUTF8", "1")
            .env("PYTHONDONTWRITEBYTECODE", "1")
            .env("ZENZLAI_STATE", state)
            .env("PATH", search_path(python))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(log);
        hide_console(&mut command);
        let mut child = command.spawn().map_err(not_started)?;
        // The server starts other programs only after its ready line, so none of them can miss the group.
        if let Err(error) = group.add(&child) {
            let _ = child.kill();
            return Err(error);
        }
        let input = child.stdin.take().expect("stdin is piped");
        let output = child.stdout.take().expect("stdout is piped");
        let stopping = Arc::new(AtomicBool::new(false));
        let wanted = stopping.clone();
        std::thread::spawn(move || report(output, &wanted, on_event));
        Ok(Server { child, input, group, stopping })
    }

    /// Asks the server to stop its model and itself, then ends whatever is left after `wait`.
    pub fn stop(self, wait: Duration) {
        let Server { mut child, input, group, stopping } = self;
        stopping.store(true, Ordering::SeqCst);
        drop(input);
        let end = Instant::now() + wait;
        while Instant::now() < end && !matches!(child.try_wait(), Ok(Some(_))) {
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = child.kill();
        drop(group);
        let _ = child.wait();
    }
}

fn report(output: impl Read, stopping: &AtomicBool, on_event: impl Fn(ServerEvent)) {
    let mut output = BufReader::new(output);
    let mut last = ServerEvent::Failed(NOT_STARTED.into());
    let mut raw = Vec::new();
    while matches!(output.read_until(b'\n', &mut raw), Ok(n) if n > 0) {
        let line = String::from_utf8_lossy(&raw).trim_end().to_string();
        raw.clear();
        if let Some(text) = line.strip_prefix("ZENZLAI_FAILED ") {
            return on_event(ServerEvent::Failed(text.into()));
        }
        if let Some(port) = line.strip_prefix("ZENZLAI_READY ").and_then(|p| p.parse().ok()) {
            on_event(ServerEvent::Ready(port));
            last = ServerEvent::Exited;
        }
    }
    if !stopping.load(Ordering::SeqCst) {
        on_event(last);
    }
}

fn not_started(error: impl std::fmt::Display) -> String {
    format!("{NOT_STARTED} ({error})")
}

#[cfg(windows)]
fn hide_console(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command.creation_flags(CREATE_NO_WINDOW);
}

/// Windows ends every process in the group when its last handle closes, also when this app is killed.
/// The app itself stays out: a browser that it opens would join the group and be closed with it.
#[cfg(windows)]
struct Group(win32job::Job);

#[cfg(windows)]
impl Group {
    fn new() -> Result<Group, String> {
        let mut limits = win32job::ExtendedLimitInfo::new();
        limits.limit_kill_on_job_close();
        win32job::Job::create_with_limit_info(&limits)
            .map(Group)
            .map_err(not_started)
    }

    fn add(&self, child: &Child) -> Result<(), String> {
        use std::os::windows::io::AsRawHandle;
        self.0
            .assign_process(child.as_raw_handle() as isize)
            .map_err(not_started)
    }
}
