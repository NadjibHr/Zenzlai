#![cfg(windows)]

use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{channel, Receiver};
use std::time::{Duration, Instant};

use zenzlai_core::{
    find_python, state_folder, Server, ServerEvent, ServerEvent::*, MISSING_FILES, NOT_STARTED,
};

/// Starts a second process, as the real server does for the model, and writes down both process numbers.
const WITH_HELPER: &str = r#"
import os, subprocess, sys, time
quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], **quiet)
with open("pids.txt", "w") as f:
    f.write(f"{os.getpid()} {helper.pid}")
print("some other line", flush=True)
print("ZENZLAI_READY 5000", flush=True)
"#;
const UNTIL_INPUT_CLOSES: &str = "while os.read(0, 4096): pass\n";
const IGNORES_INPUT: &str = "time.sleep(120)\n";

struct Home(PathBuf);

impl Home {
    fn new(server_py: &str) -> Home {
        static COUNT: AtomicUsize = AtomicUsize::new(0);
        let n = COUNT.fetch_add(1, Ordering::SeqCst);
        let home = std::env::temp_dir()
            .join(format!("zenzlai-{}-{n}", std::process::id()))
            .join("Zenzlai é test");
        fs::create_dir_all(home.join("app")).unwrap();
        fs::write(home.join("app").join("server.py"), server_py).unwrap();
        Home(home)
    }

    fn state(&self) -> PathBuf {
        self.0.parent().unwrap().join("état").join("Zenzlai")
    }

    fn pids(&self) -> Vec<u32> {
        let text = fs::read_to_string(self.0.join("pids.txt")).unwrap();
        text.split(' ').map(|p| p.parse().unwrap()).collect()
    }
}

impl Drop for Home {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(self.0.parent().unwrap());
    }
}

fn python() -> PathBuf {
    let out = Command::new("python")
        .args(["-c", "import sys; print(sys.executable)"])
        .output()
        .unwrap();
    PathBuf::from(String::from_utf8(out.stdout).unwrap().trim())
}

fn start(home: &Home) -> (Server, Receiver<ServerEvent>) {
    let (send, receive) = channel();
    let server = Server::start(&python(), &home.0, &home.state(), move |event| {
        let _ = send.send(event);
    })
    .unwrap();
    (server, receive)
}

fn next(events: &Receiver<ServerEvent>) -> ServerEvent {
    events.recv_timeout(Duration::from_secs(20)).expect("an event")
}

fn alive(pid: u32) -> bool {
    let out = Command::new("tasklist")
        .args(["/FI", &format!("PID eq {pid}"), "/NH", "/FO", "CSV"])
        .output()
        .unwrap();
    String::from_utf8_lossy(&out.stdout).contains(&format!("\"{pid}\""))
}

fn assert_all_gone(pids: &[u32]) {
    let end = Instant::now() + Duration::from_secs(5);
    while pids.iter().any(|p| alive(*p)) && Instant::now() < end {
        std::thread::sleep(Duration::from_millis(100));
    }
    for pid in pids {
        assert!(!alive(*pid), "process {pid} is still running");
    }
}

#[test]
fn ready_then_stop_ends_everything() {
    let home = Home::new(&format!("{WITH_HELPER}{UNTIL_INPUT_CLOSES}"));
    let (server, events) = start(&home);
    assert_eq!(next(&events), Ready(5000));
    let pids = home.pids();
    assert!(pids.iter().all(|p| alive(*p)));
    server.stop(Duration::from_secs(5));
    assert_all_gone(&pids);
    assert!(events.recv_timeout(Duration::from_secs(1)).is_err(), "no event after a wanted stop");
}

#[test]
fn stop_ends_a_server_that_ignores_us() {
    let home = Home::new(&format!("{WITH_HELPER}{IGNORES_INPUT}"));
    let (server, events) = start(&home);
    assert_eq!(next(&events), Ready(5000));
    let pids = home.pids();
    let begin = Instant::now();
    server.stop(Duration::from_secs(1));
    assert!(begin.elapsed() < Duration::from_secs(5));
    assert_all_gone(&pids);
}

#[test]
fn killing_the_app_ends_everything() {
    let home = Home::new(&format!("{WITH_HELPER}{IGNORES_INPUT}"));
    let mut app = Command::new(env!("CARGO_BIN_EXE_hold"))
        .arg(python())
        .arg(&home.0)
        .arg(home.state())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut line = String::new();
    BufReader::new(app.stdout.take().unwrap()).read_line(&mut line).unwrap();
    assert_eq!(line.trim(), "Ready(5000)");
    let pids = home.pids();
    assert!(pids.iter().all(|p| alive(*p)));
    app.kill().unwrap();
    app.wait().unwrap();
    assert_all_gone(&pids);
}

#[test]
fn failed_text_is_passed_on() {
    let home = Home::new("import sys\nprint('ZENZLAI_FAILED déjà', flush=True)\nsys.exit(3)\n");
    let (_server, events) = start(&home);
    assert_eq!(next(&events), Failed("déjà".into()));
    assert!(events.recv_timeout(Duration::from_secs(2)).is_err(), "one event only");
}

#[test]
fn crash_before_ready() {
    let home = Home::new("raise SystemExit('boom')\n");
    let (_server, events) = start(&home);
    assert_eq!(next(&events), Failed(NOT_STARTED.into()));
    let log = fs::read_to_string(home.state().join("desktop.log")).unwrap();
    assert!(log.contains("boom"), "{log}");
}

#[test]
fn crash_after_ready() {
    let home = Home::new("print('ZENZLAI_READY 5000', flush=True)\n");
    let (_server, events) = start(&home);
    assert_eq!(next(&events), Ready(5000));
    assert_eq!(next(&events), Exited);
}

#[test]
fn missing_python() {
    let home = Home::new("");
    assert_eq!(find_python(&home.0), Err(MISSING_FILES.to_string()));
    let python = home.0.join("python").join("python.exe");
    fs::create_dir_all(python.parent().unwrap()).unwrap();
    fs::write(&python, "").unwrap();
    assert_eq!(find_python(&home.0), Ok(python));
}

#[test]
fn missing_server_file() {
    let home = Home::new("");
    fs::remove_file(home.0.join("app").join("server.py")).unwrap();
    let result = Server::start(&python(), &home.0, &home.state(), |_| {});
    assert_eq!(result.err(), Some(MISSING_FILES.to_string()));
}

#[test]
fn the_program_folder_stays_clean_and_its_own_files_come_last() {
    let home = Home::new(
        "import os\nprint('ZENZLAI_FAILED ' + '|'.join([os.environ['ZENZLAI_STATE'], \
         os.environ['PYTHONDONTWRITEBYTECODE'], os.environ['PATH'].split(';')[-1]]), flush=True)\n",
    );
    let (_server, events) = start(&home);
    let Failed(text) = next(&events) else { panic!("one line of text") };
    let own = python().parent().unwrap().display().to_string();
    assert_eq!(text, format!("{}|1|{own}", home.state().display()));
    assert!(home.state().join("desktop.log").is_file());
    assert!(!home.0.join("state").exists());
}

#[test]
fn an_installed_zenzlai_keeps_its_settings_outside_its_folder() {
    let home = Home::new("");
    let app_data = home.state();
    assert_eq!(state_folder(&home.0, &app_data), app_data);
    let own = home.0.join("state");
    fs::create_dir(&own).unwrap();
    assert_eq!(state_folder(&home.0, &app_data), own);
}
