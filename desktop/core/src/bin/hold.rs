//! Test helper: holds a running server until this process is killed.

use std::path::Path;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let _server = zenzlai_core::Server::start(Path::new(&args[1]), Path::new(&args[2]), |event| {
        println!("{event:?}");
    })
    .expect("the server starts");
    loop {
        std::thread::park();
    }
}
