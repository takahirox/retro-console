// SPDX-License-Identifier: CC0-1.0

#[path = "../tests/fixtures/mod.rs"]
mod fixtures;

fn main() -> std::io::Result<()> {
    let mut args = std::env::args_os().skip(1);
    let Some(directory) = args.next().filter(|_| args.next().is_none()) else {
        eprintln!("Usage: make-fixtures <output directory>");
        std::process::exit(2);
    };
    let directory = std::path::PathBuf::from(directory);
    std::fs::create_dir_all(&directory)?;
    for (name, bytes) in [
        (fixtures::NES_NAME, fixtures::nes()),
        (fixtures::SNES_NAME, fixtures::snes()),
        (fixtures::BATTERY_NAME, fixtures::battery()),
        (fixtures::MOTION_NAME, fixtures::motion()),
    ] {
        let path = directory.join(name);
        std::fs::write(&path, bytes)?;
        println!("Wrote {}", path.display());
    }
    Ok(())
}
