mod fixtures;

use std::fs;
use std::path::Path;

use retro_console::emulator::{Button, Controller, Game};
use retro_console::rom::{FileRoms, RomImage, RomProvider, System};

#[test]
fn nes_controller_changes_backdrop_and_enables_pulse() {
    let mut game = Game::load(RomImage {
        system: System::Nes,
        bytes: fixtures::nes(),
    })
    .unwrap();
    assert_eq!(game.audio_format().rate, 48_000);
    assert_eq!(game.audio_format().channels, 1);
    let mut pad = Controller::default();
    for (pressed, color) in [
        (false, [100, 176, 255, 255]),
        (true, [92, 228, 48, 255]),
        (false, [100, 176, 255, 255]),
    ] {
        pad.set(Button::South, pressed);
        for _ in 0..5 {
            game.step(pad).unwrap();
        }
        let frame = game.step(pad).unwrap();
        assert_eq!((frame.width, frame.height), (256, 240));
        assert_eq!(frame.rgba.len(), 256 * 240 * 4);
        assert!(
            frame
                .rgba
                .as_chunks::<4>()
                .0
                .iter()
                .all(|pixel| *pixel == color)
        );
        let peak = frame
            .samples
            .iter()
            .fold(0.0f32, |peak, sample| peak.max(sample.abs()));
        assert!(!frame.samples.is_empty());
        assert_eq!(peak > 0.01, pressed);
        println!(
            "FC pressed={pressed}: RGBA {color:?}, {} mono samples, peak {peak:.4}",
            frame.samples.len()
        );
    }
}

#[test]
fn snes_controller_changes_backdrop() {
    let mut game = Game::load(RomImage {
        system: System::Snes,
        bytes: fixtures::snes(),
    })
    .unwrap();
    assert_eq!(game.audio_format().rate, 32_000);
    assert_eq!(game.audio_format().channels, 2);
    let mut pad = Controller::default();
    for (pressed, color) in [
        (false, [255, 0, 0, 255]),
        (true, [0, 255, 0, 255]),
        (false, [255, 0, 0, 255]),
    ] {
        pad.set(Button::South, pressed);
        for _ in 0..5 {
            game.step(pad).unwrap();
        }
        let frame = game.step(pad).unwrap();
        assert_eq!((frame.width, frame.height), (256, 224));
        assert_eq!(frame.rgba.len(), 256 * 224 * 4);
        assert!(
            frame
                .rgba
                .as_chunks::<4>()
                .0
                .iter()
                .all(|pixel| *pixel == color)
        );
        assert!(!frame.samples.is_empty() && frame.samples.len().is_multiple_of(2));
        println!(
            "SFC pressed={pressed}: RGBA {color:?}, {} stereo samples",
            frame.samples.len()
        );
    }
}

#[test]
fn rejects_missing_malformed_and_unsupported_roms() {
    let dir = tempfile::tempdir().unwrap();
    let missing = dir.path().join(fixtures::NES_NAME);
    let good = dir.path().join(fixtures::SNES_NAME);
    let bad = dir.path().join("Bad.nes");
    fs::write(&missing, fixtures::nes()).unwrap();
    fs::write(&good, fixtures::snes()).unwrap();
    fs::write(&bad, b"short file").unwrap();

    let roms = FileRoms::scan(dir.path()).unwrap();
    assert_eq!(roms.len(), 3);
    fs::remove_file(&missing).unwrap();
    assert!(roms.load(1).err().unwrap().contains("Cannot read"));
    assert!(Game::load(roms.load(0).unwrap()).is_err());
    assert!(
        FileRoms::read(Path::new("unsupported.zip"))
            .err()
            .unwrap()
            .contains("Unsupported")
    );
    assert!(
        Game::load(RomImage {
            system: System::Snes,
            bytes: vec![0; 0x8000]
        })
        .is_err()
    );

    let mut image = fixtures::nes();
    image[6] = 0xf0;
    let error = Game::load(RomImage {
        system: System::Nes,
        bytes: image,
    })
    .err()
    .unwrap();
    assert!(error.contains("mapper"));
    Game::load(roms.load(2).unwrap())
        .unwrap()
        .step(Controller::default())
        .unwrap();
}

#[test]
fn original_fixtures_move_and_restore_battery_ram() {
    let load =
        |name, bytes| Game::load(RomImage::from_bytes(Path::new(name), bytes).unwrap()).unwrap();
    let mut game = load(fixtures::MOTION_NAME, fixtures::motion());
    let frames: Vec<_> = (0..12)
        .map(|_| game.step(Controller::default()).unwrap().rgba.to_vec())
        .collect();
    assert!(frames[11] != frames[8]);
    assert!(
        frames[11]
            .chunks_exact(4)
            .any(|pixel| pixel == [92, 228, 48, 255])
    );

    let mut game = load(fixtures::BATTERY_NAME, fixtures::battery());
    game.step(Controller::default()).unwrap();
    let bytes = game.battery_save().unwrap().to_vec();
    let mut restored = load(fixtures::BATTERY_NAME, fixtures::battery());
    restored.restore_battery_save(&bytes).unwrap();
    restored.step(Controller::default()).unwrap();
    assert_eq!(restored.battery_save().unwrap()[0], bytes[0] + 1);
}
