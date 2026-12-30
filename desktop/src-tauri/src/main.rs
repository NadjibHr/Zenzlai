#![windows_subsystem = "windows"]

#[cfg(windows)]
mod page;

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use tauri::webview::{NewWindowResponse, PageLoadEvent, PermissionKind, PermissionResponse};
use tauri::window::Color;
use tauri::{
    AppHandle, Manager, Theme, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent,
};
use zenzlai_core::{
    decide, find_python, is_server_page, state_folder, LinkAction, Server, ServerEvent,
};

const STOPPED: &str =
    "Zenzlai stopped because of a problem. Close this window and open Zenzlai again.";

/// The ground of the start page (--sheet in ui/index.html), so that no white shows before it is drawn.
const DARK: Color = Color(28, 26, 32, 255);
const LIGHT: Color = Color(252, 251, 253, 255);

struct App {
    home: PathBuf,
    state: PathBuf,
    server: Mutex<Option<Server>>,
    port: Mutex<Option<u16>>,
    start_page: Mutex<Option<Url>>,
    problem: Mutex<Option<String>>,
    on_server_page: AtomicBool,
}

impl App {
    fn port(&self) -> Option<u16> {
        *self.port.lock().unwrap()
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .setup(|app| {
            let exe = std::env::current_exe()?;
            let home = exe.parent().unwrap_or(Path::new(".")).to_path_buf();
            let state = state_folder(&home, &app.path().app_local_data_dir()?);
            app.manage(App {
                home,
                state: state.clone(),
                server: Mutex::default(),
                port: Mutex::default(),
                start_page: Mutex::default(),
                problem: Mutex::default(),
                on_server_page: AtomicBool::new(false),
            });
            open_window(app.handle(), &state)?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("the window could not be opened");
}

fn open_window(app: &AppHandle, state: &Path) -> tauri::Result<()> {
    let (links, new_windows, permissions, closing) =
        (app.clone(), app.clone(), app.clone(), app.clone());
    let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
        .title("Zenzlai")
        .inner_size(1280.0, 860.0)
        .min_inner_size(900.0, 600.0)
        .visible(false)
        .zoom_hotkeys_enabled(true)
        .data_directory(state.join("window"))
        .on_navigation(move |url| follow(&links, url))
        .on_new_window(move |url, _| {
            follow(&new_windows, &url);
            NewWindowResponse::Deny
        })
        .on_permission_request(move |_, kind| {
            // Do not ask the window for its address here: this runs on the window's own thread.
            let ours = permissions.state::<App>().on_server_page.load(Ordering::SeqCst);
            match kind {
                PermissionKind::Microphone if ours => PermissionResponse::Allow,
                _ => PermissionResponse::Deny,
            }
        })
        .on_page_load(|window, page| {
            let app = window.state::<App>();
            let ours = is_server_page(page.url(), app.port());
            app.on_server_page.store(ours, Ordering::SeqCst);
            if !ours && matches!(page.event(), PageLoadEvent::Finished) {
                start_page_loaded(&window, page.url());
            }
        })
        .build()?;
    let dark = matches!(window.theme(), Ok(Theme::Dark));
    let _ = window.set_background_color(Some(if dark { DARK } else { LIGHT }));
    window.show()?;
    #[cfg(windows)]
    page::reopen_after_a_crash(&window);
    let hidden = window.clone();
    window.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            api.prevent_close();
            let _ = hidden.hide();
            let app = closing.clone();
            std::thread::spawn(move || {
                let server = app.state::<App>().server.lock().unwrap().take();
                if let Some(server) = server {
                    server.stop(Duration::from_secs(5));
                }
                app.exit(0);
            });
        }
    });
    Ok(())
}

/// True when the window itself may go to this address. Web links open in the normal browser.
fn follow(app: &AppHandle, url: &Url) -> bool {
    match decide(url, app.state::<App>().port()) {
        LinkAction::Stay => true,
        LinkAction::Block => false,
        LinkAction::OpenOutside => {
            let url = url.to_string();
            std::thread::spawn(move || tauri_plugin_opener::open_url(url, None::<&str>));
            false
        }
    }
}

/// The start page loads at the start, when the server has died, and when the person refreshes it.
fn start_page_loaded(window: &WebviewWindow, url: &Url) {
    let app = window.state::<App>();
    let first = app.start_page.lock().unwrap().replace(url.clone()).is_none();
    let problem = app.problem.lock().unwrap().clone();
    if first {
        start_server(window);
    } else if let Some(problem) = problem {
        show_problem(window, &problem);
    }
}

fn start_server(window: &WebviewWindow) {
    let app = window.state::<App>();
    let target = window.clone();
    let result = find_python(&app.home)
        .and_then(|python| Server::start(&python, &app.home, &app.state, move |event| on_event(&target, event)));
    match result {
        Ok(server) => *app.server.lock().unwrap() = Some(server),
        Err(text) => report_problem(window, text),
    }
}

fn on_event(window: &WebviewWindow, event: ServerEvent) {
    let app = window.state::<App>();
    match event {
        ServerEvent::Ready(port) => {
            *app.port.lock().unwrap() = Some(port);
            if let Ok(url) = format!("http://127.0.0.1:{port}/").parse() {
                let _ = window.navigate(url);
            }
        }
        ServerEvent::Failed(text) => report_problem(window, text),
        ServerEvent::Exited => {
            // Dropping the server also ends a model that it left running.
            drop(app.server.lock().unwrap().take());
            *app.port.lock().unwrap() = None;
            *app.problem.lock().unwrap() = Some(STOPPED.into());
            let start = app.start_page.lock().unwrap().clone();
            if let Some(url) = start {
                let _ = window.navigate(url);
            }
        }
    }
}

/// Shows the text now, and again whenever the start page is refreshed.
fn report_problem(window: &WebviewWindow, text: String) {
    show_problem(window, &text);
    let app = window.state::<App>();
    *app.problem.lock().unwrap() = Some(text);
}

fn show_problem(window: &WebviewWindow, text: &str) {
    let path = window.state::<App>().state.join("desktop.log");
    let log = fs::read(path).unwrap_or_default();
    let log = String::from_utf8_lossy(&log);
    let lines: Vec<&str> = log.lines().collect();
    let end = lines[lines.len().saturating_sub(40)..].join("\n");
    let _ = window.eval(format!(
        "showProblem({}, {})",
        serde_json::Value::from(text),
        serde_json::Value::from(end)
    ));
}
