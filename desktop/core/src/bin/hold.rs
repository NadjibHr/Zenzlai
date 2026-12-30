//! Test helper: holds a running server until this process is killed.

use std::path::Path;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let [python, home, state] = [1, 2, 3].map(|n| Path::new(&args[n]));
    let _server = zenzlai_core::Server::start(python, home, state, |event| {
        println!("{event:?}");
    })
    .expect("the server starts");
    loop {
        std::thread::park();
    }
}
