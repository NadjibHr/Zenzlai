use zenzlai_core::{decide, is_server_page, LinkAction, LinkAction::*};

fn decided(url: &str, port: Option<u16>) -> LinkAction {
    decide(&url.parse().unwrap(), port)
}

#[test]
fn own_pages_stay() {
    for url in ["http://127.0.0.1:8791/", "blob:http://127.0.0.1:8791/1-2"] {
        assert_eq!(decided(url, Some(8791)), Stay, "{url}");
    }
}

#[test]
fn the_start_page_is_only_for_the_start() {
    let url = "http://tauri.localhost/index.html";
    assert_eq!(decided(url, None), Stay);
    assert_eq!(decided(url, Some(8791)), Block);
}

#[test]
fn web_links_open_outside() {
    let url = "https://github.com/NadjibHr/Zenzlai/issues/new?title=x";
    assert_eq!(decided(url, Some(8791)), OpenOutside);
}

#[test]
fn everything_else_is_blocked() {
    for url in [
        "http://127.0.0.1:8792/",
        "http://127.0.0.1.example.com:8791/",
        "http://127.0.0.1:8791@example/",
        "http://example.com/",
        "file:///C:/Windows/",
        "javascript:alert(1)",
    ] {
        assert_eq!(decided(url, Some(8791)), Block, "{url}");
    }
}

#[test]
fn no_server_page_before_the_port_is_known() {
    assert_eq!(decided("http://127.0.0.1:8791/", None), Block);
}

#[test]
fn the_start_page_is_not_the_server_page() {
    let start = "http://tauri.localhost/index.html".parse().unwrap();
    let server = "http://127.0.0.1:8791/".parse().unwrap();
    assert!(!is_server_page(&start, Some(8791)));
    assert!(is_server_page(&server, Some(8791)));
}
