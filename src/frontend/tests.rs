#[allow(dead_code)]
#[path = "../../tests/fixtures/mod.rs"]
mod fixtures;

use std::fs;

use sdl2::EventSubsystem;
use sdl2::keyboard::Mod;

use super::*;
use retro_console::rom::FileRoms;

#[test]
#[ignore = "Requires a window server and SDL disk audio; run scripts/guest check"]
fn play_fixtures() {
    let dir = tempfile::tempdir().unwrap();
    let bad = dir.path().join("0 Broken.nes");
    let missing = dir.path().join("1 Missing.sfc");
    fs::write(&bad, b"not an iNES header").unwrap();
    fs::write(&missing, []).unwrap();
    fs::write(dir.path().join(fixtures::NES_NAME), fixtures::nes()).unwrap();
    fs::write(dir.path().join(fixtures::SNES_NAME), fixtures::snes()).unwrap();
    let roms = FileRoms::scan(dir.path()).unwrap();
    fs::remove_file(missing).unwrap();

    let sdl = sdl2::init().unwrap();
    let mut window = canvas(&sdl).unwrap();
    let textures = window.texture_creator();
    let mut ui = Frontend::new(&sdl, &roms, &textures);
    let events = sdl.event().unwrap();
    let mut pump = sdl.event_pump().unwrap();
    let mut key = |key, down, ui: &mut Frontend<'_>, window: &mut WindowCanvas| {
        send_key(&events, window.window().id(), key, down);
        assert!(pump.poll_iter().all(|event| ui.handle(event, window)));
    };

    ui.draw(&mut window).unwrap();
    assert_pixel(&window, 25, 95, rgb(SELECTION));
    window.present();
    for (row, diagnostic) in ["0 Broken.nes", "Cannot read"].into_iter().enumerate() {
        key(Keycode::Return, true, &mut ui, &mut window);
        key(Keycode::Return, false, &mut ui, &mut window);
        assert!(ui.playing.is_none());
        assert!(ui.error.as_ref().unwrap().contains(diagnostic));
        ui.draw(&mut window).unwrap();
        assert_pixel(&window, 25, 95 + row as i32 * 29, rgb(SELECTION));
        let message = window
            .read_pixels(Rect::new(32, 399, 576, 72), PixelFormatEnum::RGB24)
            .unwrap();
        assert!(
            message
                .as_chunks::<3>()
                .0
                .iter()
                .any(|pixel| *pixel == rgb(ALERT))
        );
        window.present();
        key(Keycode::Down, true, &mut ui, &mut window);
        key(Keycode::Down, false, &mut ui, &mut window);
    }
    println!("Picker rendered malformed and missing ROM errors and stayed usable.");

    for (name, row, idle, held) in [
        (fixtures::NES_NAME, 2, [100, 176, 255], [92, 228, 48]),
        (fixtures::SNES_NAME, 3, [255, 0, 0], [0, 255, 0]),
    ] {
        key(Keycode::Return, true, &mut ui, &mut window);
        key(Keycode::Return, false, &mut ui, &mut window);
        assert_eq!(window.window().title(), format!("{TITLE} | {name}"));
        assert_eq!(ui.audio.as_ref().unwrap().current_audio_driver(), "disk");

        draw_frames(&mut ui, &mut window, idle);
        key(Keycode::Z, true, &mut ui, &mut window);
        draw_frames(&mut ui, &mut window, held);
        key(Keycode::Z, false, &mut ui, &mut window);
        draw_frames(&mut ui, &mut window, idle);

        key(Keycode::Escape, true, &mut ui, &mut window);
        assert!(ui.playing.is_none());
        ui.draw(&mut window).unwrap();
        assert_eq!(window.window().title(), TITLE);
        assert_pixel(&window, 25, 95 + row * 29, rgb(SELECTION));
        window.present();
        println!("{name}: visible RGB {idle:?} -> {held:?} -> {idle:?}; Esc restored the picker.");

        if name == fixtures::NES_NAME {
            // The SDL disk device writes the actual playback stream. The ROM only
            // enables its pulse when the SDL Z event reaches controller port 1.
            let path = std::env::var_os("SDL_DISKAUDIOFILE").unwrap();
            let pcm = fs::read(path).unwrap();
            let peak = pcm
                .as_chunks::<4>()
                .0
                .iter()
                .map(|bytes| f32::from_ne_bytes(*bytes).abs())
                .fold(0.0, f32::max);
            assert!(
                (0.13..0.14).contains(&peak),
                "recorded pulse peak was {peak}"
            );
            println!(
                "SDL disk audio captured {} bytes of FC PCM, peak {peak:.4}.",
                pcm.len()
            );
            key(Keycode::Down, true, &mut ui, &mut window);
            key(Keycode::Down, false, &mut ui, &mut window);
        }
    }
}

fn send_key(events: &EventSubsystem, window_id: u32, keycode: Keycode, down: bool) {
    let key = Some(keycode);
    let event = if down {
        Event::KeyDown {
            timestamp: 0,
            window_id,
            keycode: key,
            scancode: None,
            keymod: Mod::NOMOD,
            repeat: false,
        }
    } else {
        Event::KeyUp {
            timestamp: 0,
            window_id,
            keycode: key,
            scancode: None,
            keymod: Mod::NOMOD,
            repeat: false,
        }
    };
    events.push_event(event).unwrap();
}

fn draw_frames(ui: &mut Frontend<'_>, window: &mut WindowCanvas, expected: [u8; 3]) {
    for frame in 0..6 {
        ui.draw(window).unwrap();
        if frame == 5 {
            assert_pixel(window, 320, 240, expected);
        }
        window.present();
        thread::sleep(FRAME_INTERVAL);
    }
}

fn assert_pixel(window: &WindowCanvas, x: i32, y: i32, color: [u8; 3]) {
    let actual = window
        .read_pixels(Rect::new(x, y, 1, 1), PixelFormatEnum::RGB24)
        .unwrap();
    assert_eq!(actual, color, "pixel at ({x}, {y})");
}

fn rgb(color: Color) -> [u8; 3] {
    [color.r, color.g, color.b]
}
