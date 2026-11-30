mod frontend;

use std::path::PathBuf;
use std::process::ExitCode;

use retro_console::rom::FileRoms;

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let Some(directory) = args.next().filter(|_| args.next().is_none()) else {
        eprintln!("Usage: retro-console <ROM directory>");
        return ExitCode::FAILURE;
    };
    let directory = PathBuf::from(directory);
    match FileRoms::scan(&directory).and_then(|roms| frontend::run(&roms)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("retro-console: {error}");
            ExitCode::FAILURE
        }
    }
}
