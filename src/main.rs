mod frontend;
mod product;

use std::path::PathBuf;
use std::process::ExitCode;

use retro_console::rom::FileRoms;

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let result = match (args.next(), args.next(), args.next()) {
        (Some(mode), Some(directory), None) if mode == "--product" => {
            product::run(PathBuf::from(directory))
        }
        (Some(directory), None, None) => {
            FileRoms::scan(&PathBuf::from(directory)).and_then(|roms| frontend::run(&roms))
        }
        _ => {
            eprintln!("Usage: retro-console <ROM directory> | --product <data directory>");
            return ExitCode::FAILURE;
        }
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("retro-console: {error}");
            ExitCode::FAILURE
        }
    }
}
