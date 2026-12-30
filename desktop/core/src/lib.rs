//! The parts of the desktop app that need no window, so they can be tested on their own.

mod links;
mod server;

pub use links::{decide, is_server_page, LinkAction};
pub use server::{find_python, state_folder, Server, ServerEvent, MISSING_FILES, NOT_STARTED};
