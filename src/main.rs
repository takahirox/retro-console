mod dashboard;
mod frontend;

use std::path::PathBuf;
use std::process::ExitCode;

use retro_console::rom::FileRoms;

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let Some(directory) = args.next().filter(|_| args.next().is_none()) else {
        eprintln!("Usage: retro-console <ROM directory> | --dashboard");
        return ExitCode::FAILURE;
    };
    let result = if directory == "--dashboard" {
        dashboard::run()
    } else {
        FileRoms::scan(&PathBuf::from(directory)).and_then(|roms| frontend::run(&roms))
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("retro-console: {error}");
            ExitCode::FAILURE
        }
    }
}
