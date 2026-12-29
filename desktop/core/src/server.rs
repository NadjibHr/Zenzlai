use std::path::{Path, PathBuf};
use std::time::Duration;

pub const MISSING_FILES: &str =
    "Some of Zenzlai's files are missing. Put Zenzlai.exe back in its folder.";
pub const NOT_STARTED: &str = "Zenzlai could not start.";

#[derive(Debug, PartialEq, Eq)]
pub enum ServerEvent {
    Ready(u16),
    Failed(String),
    Exited,
}

pub struct Server {}

pub fn find_python(_home: &Path) -> Result<PathBuf, String> {
    todo!()
}

impl Server {
    pub fn start(
        _python: &Path,
        _home: &Path,
        _on_event: impl Fn(ServerEvent) + Send + 'static,
    ) -> Result<Server, String> {
        todo!()
    }

    pub fn stop(self, _wait: Duration) {
        todo!()
    }
}
