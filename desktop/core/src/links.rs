use url::Url;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LinkAction {
    Stay,
    OpenOutside,
    Block,
}

pub fn is_server_page(_url: &Url, _port: Option<u16>) -> bool {
    todo!()
}

pub fn decide(_url: &Url, _port: Option<u16>) -> LinkAction {
    todo!()
}
