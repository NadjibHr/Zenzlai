use std::time::{Duration, Instant};

use tauri::{Manager, WebviewWindow};
use webview2_com::Microsoft::Web::WebView2::Win32::{
    COREWEBVIEW2_PROCESS_FAILED_KIND, COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED,
};
use webview2_com::ProcessFailedEventHandler;

use crate::App;

const RESTARTED: &str = "ZENZLAI_RESTARTED";
const SOON: Duration = Duration::from_secs(60);
const CRASHED_TWICE: &str = "Zenzlai's window stopped working twice.\n\n\
    A program that draws over other windows can cause this, for example MSI Afterburner with \
    RivaTuner. Close that program, then open Zenzlai again.";

/// Programs that draw over other windows can crash the part of Windows that shows the page.
/// The page cannot come back in the same window, so Zenzlai opens itself again.
pub fn reopen_after_a_crash(window: &WebviewWindow) {
    let opened = Instant::now();
    let crashed = window.clone();
    let _ = window.with_webview(move |webview| unsafe {
        let Ok(page) = webview.controller().CoreWebView2() else {
            return;
        };
        let handler = ProcessFailedEventHandler::create(Box::new(move |_, args| {
            let Some(args) = args else { return Ok(()) };
            let mut kind = COREWEBVIEW2_PROCESS_FAILED_KIND::default();
            args.ProcessFailedKind(&mut kind)?;
            if kind == COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED {
                let window = crashed.clone();
                std::thread::spawn(move || reopen(&window, opened));
            }
            Ok(())
        }));
        let mut token = 0;
        let _ = page.add_ProcessFailed(&handler, &mut token);
    });
}

fn reopen(window: &WebviewWindow, opened: Instant) {
    let _ = window.hide();
    let app = window.app_handle();
    // The new Zenzlai needs the port of the old server.
    let server = app.state::<App>().server.lock().unwrap().take();
    if let Some(server) = server {
        server.stop(Duration::from_secs(5));
    }
    if std::env::var_os(RESTARTED).is_some() && opened.elapsed() < SOON {
        show_message(CRASHED_TWICE);
        app.exit(1);
    } else {
        std::env::set_var(RESTARTED, "1");
        app.request_restart();
    }
}

fn show_message(text: &str) {
    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(owner: isize, text: *const u16, title: *const u16, style: u32) -> i32;
    }
    const ERROR_IN_FRONT: u32 = 0x10 | 0x10000; // MB_ICONERROR | MB_SETFOREGROUND
    let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
    let (text, title) = (wide(text), wide("Zenzlai"));
    unsafe { MessageBoxW(0, text.as_ptr(), title.as_ptr(), ERROR_IN_FRONT) };
}
