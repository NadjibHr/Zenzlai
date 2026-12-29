use url::Url;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LinkAction {
    Stay,
    OpenOutside,
    Block,
}

/// True for the pages of our own server, `blob:` addresses made by them included.
pub fn is_server_page(url: &Url, port: Option<u16>) -> bool {
    port.is_some_and(|port| url.origin().ascii_serialization() == format!("http://127.0.0.1:{port}"))
}

pub fn decide(url: &Url, port: Option<u16>) -> LinkAction {
    let start_page = url.scheme() == "http" && url.host_str() == Some("tauri.localhost");
    if start_page || is_server_page(url, port) {
        LinkAction::Stay
    } else if url.scheme() == "https" {
        LinkAction::OpenOutside
    } else {
        LinkAction::Block
    }
}
