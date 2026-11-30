use std::thread;
use std::time::{Duration, Instant};

use font8x8::{BASIC_FONTS, UnicodeFonts};
use sdl2::audio::{AudioQueue, AudioSpecDesired};
use sdl2::event::{Event, WindowEvent};
use sdl2::keyboard::Keycode;
use sdl2::pixels::{Color, PixelFormatEnum};
use sdl2::rect::Rect;
use sdl2::render::{Texture, TextureCreator, WindowCanvas};
use sdl2::video::WindowContext;
use sdl2::{AudioSubsystem, Sdl};

use retro_console::emulator::{AudioFormat, Button, Controller, Frame, Game};
use retro_console::rom::RomProvider;

const WIDTH: u32 = 640;
const HEIGHT: u32 = 480;
const FRAME_INTERVAL: Duration = Duration::from_micros(16_639);
const MENU_ROWS: usize = 10;
const BACKGROUND: Color = Color::RGB(19, 24, 32);
const SELECTION: Color = Color::RGB(39, 80, 92);
const TEXT: Color = Color::RGB(232, 237, 243);
const MUTED: Color = Color::RGB(164, 180, 196);
const ALERT: Color = Color::RGB(255, 174, 150);
const TITLE: &str = "Retro Console";

pub fn run(roms: &dyn RomProvider) -> Result<(), String> {
    let sdl = sdl2::init()?;
    let mut canvas = canvas(&sdl)?;
    let textures = canvas.texture_creator();
    let mut ui = Frontend::new(&sdl, roms, &textures);
    let mut events = sdl.event_pump()?;

    println!("Retro Console ready. {} cartridge(s) found.", roms.len());
    let mut deadline = Instant::now();
    loop {
        for event in events.poll_iter() {
            if !ui.handle(event, &mut canvas) {
                return Ok(());
            }
        }
        ui.draw(&mut canvas)?;
        canvas.present();
        deadline += FRAME_INTERVAL;
        let now = Instant::now();
        if deadline > now {
            thread::sleep(deadline - now);
        } else {
            deadline = now;
        }
    }
}

fn canvas(sdl: &Sdl) -> Result<WindowCanvas, String> {
    let mut canvas = sdl
        .video()?
        .window(TITLE, WIDTH, HEIGHT)
        .position_centered()
        .resizable()
        .build()
        .map_err(|error| error.to_string())?
        .into_canvas()
        .software()
        .build()
        .map_err(|error| error.to_string())?;
    canvas
        .set_logical_size(WIDTH, HEIGHT)
        .map_err(|error| error.to_string())?;
    Ok(canvas)
}

struct Frontend<'a> {
    roms: &'a dyn RomProvider,
    selected: usize,
    error: Option<String>,
    playing: Option<Playing>,
    audio: Result<AudioSubsystem, String>,
    textures: &'a TextureCreator<WindowContext>,
    texture: Option<Texture<'a>>,
}

struct Playing {
    game: Game,
    buttons: Controller,
    sound: Option<Sound>,
}

impl<'a> Frontend<'a> {
    fn new(
        sdl: &Sdl,
        roms: &'a dyn RomProvider,
        textures: &'a TextureCreator<WindowContext>,
    ) -> Self {
        Self {
            roms,
            selected: 0,
            error: None,
            playing: None,
            audio: sdl.audio(),
            textures,
            texture: None,
        }
    }

    fn handle(&mut self, event: Event, canvas: &mut WindowCanvas) -> bool {
        match event {
            Event::Quit { .. } => return false,
            Event::Window {
                win_event: WindowEvent::FocusLost,
                ..
            } => {
                if let Some(playing) = &mut self.playing {
                    playing.buttons = Controller::default();
                }
            }
            Event::KeyDown {
                keycode: Some(key),
                repeat: false,
                ..
            } => {
                if let Some(playing) = &mut self.playing {
                    if key == Keycode::Escape {
                        self.stop(canvas);
                    } else if let Some(button) = button(key) {
                        playing.buttons.set(button, true);
                    }
                } else {
                    match key {
                        Keycode::Escape => return false,
                        Keycode::Up => self.selected = self.selected.saturating_sub(1),
                        Keycode::Down => {
                            self.selected =
                                (self.selected + 1).min(self.roms.len().saturating_sub(1));
                        }
                        Keycode::Return if !self.roms.is_empty() => self.start(canvas),
                        _ => {}
                    }
                }
            }
            Event::KeyUp {
                keycode: Some(key), ..
            } => {
                if let Some(playing) = &mut self.playing
                    && let Some(button) = button(key)
                {
                    playing.buttons.set(button, false);
                }
            }
            _ => {}
        }
        true
    }

    fn start(&mut self, canvas: &mut WindowCanvas) {
        self.error = None;
        let name = self.roms.name(self.selected);
        match self.roms.load(self.selected).and_then(Game::load) {
            Ok(game) => {
                let (sound, audio_status) = match self
                    .audio
                    .as_ref()
                    .map_err(Clone::clone)
                    .and_then(|audio| Sound::open(audio, game.audio_format()))
                {
                    Ok(sound) => (Some(sound), ""),
                    Err(error) => {
                        eprintln!("Audio unavailable: {error}");
                        (None, " (audio unavailable)")
                    }
                };
                self.playing = Some(Playing {
                    game,
                    buttons: Controller::default(),
                    sound,
                });
                let _ = canvas
                    .window_mut()
                    .set_title(&format!("{TITLE} | {name}{audio_status}"));
            }
            Err(error) => self.report(error),
        }
    }

    fn stop(&mut self, canvas: &mut WindowCanvas) {
        self.playing = None;
        let _ = canvas.window_mut().set_title(TITLE);
    }

    fn report(&mut self, error: String) {
        let message = format!("{}: {error}", self.roms.name(self.selected));
        eprintln!("{message}");
        self.error = Some(message);
    }

    fn draw(&mut self, canvas: &mut WindowCanvas) -> Result<(), String> {
        if let Some(playing) = &mut self.playing {
            match playing.game.step(playing.buttons) {
                Ok(frame) => {
                    if let Some(sound) = &playing.sound
                        && let Err(error) = sound.queue(frame.samples)
                    {
                        eprintln!("Audio output stopped: {error}");
                        playing.sound = None;
                        let _ = canvas.window_mut().set_title(&format!(
                            "{TITLE} | {} (audio unavailable)",
                            self.roms.name(self.selected)
                        ));
                    }
                    canvas.set_draw_color(Color::BLACK);
                    canvas.clear();
                    return draw_frame(canvas, self.textures, &mut self.texture, &frame);
                }
                Err(error) => {
                    self.stop(canvas);
                    self.report(error);
                }
            }
        }
        self.draw_menu(canvas)
    }

    fn draw_menu(&self, canvas: &mut WindowCanvas) -> Result<(), String> {
        canvas.set_draw_color(BACKGROUND);
        canvas.clear();
        draw_text(canvas, 32, 24, "Retro Console", 3, TEXT)?;
        draw_text(
            canvas,
            32,
            64,
            "Up / Down  Select     Enter  Play     Esc  Quit",
            1,
            MUTED,
        )?;
        draw_text(
            canvas,
            32,
            77,
            "In game  Z / X  Main buttons     Esc  Back",
            1,
            MUTED,
        )?;
        if self.roms.is_empty() {
            draw_text(
                canvas,
                32,
                108,
                "Add .nes or .sfc files and restart.",
                2,
                TEXT,
            )?;
        }

        let first = self.selected.saturating_sub(MENU_ROWS - 1);
        for (row, index) in (first..self.roms.len()).take(MENU_ROWS).enumerate() {
            let y = 94 + row as i32 * 29;
            if index == self.selected {
                canvas.set_draw_color(SELECTION);
                canvas.fill_rect(Rect::new(24, y, WIDTH - 48, 27))?;
            }
            let name = fit(self.roms.name(index), 35);
            draw_text(canvas, 32, y + 5, &name, 2, TEXT)?;
        }

        if let Some(error) = &self.error {
            let chars: Vec<_> = error.chars().collect();
            for (line, text) in chars.chunks(72).take(6).enumerate() {
                draw_text(
                    canvas,
                    32,
                    399 + line as i32 * 12,
                    &text.iter().collect::<String>(),
                    1,
                    ALERT,
                )?;
            }
        }
        Ok(())
    }
}

fn button(key: Keycode) -> Option<Button> {
    Some(match key {
        Keycode::Z => Button::South,
        Keycode::X => Button::East,
        Keycode::A => Button::West,
        Keycode::S => Button::North,
        Keycode::Q => Button::L,
        Keycode::W => Button::R,
        Keycode::RShift => Button::Select,
        Keycode::Return => Button::Start,
        Keycode::Up => Button::Up,
        Keycode::Down => Button::Down,
        Keycode::Left => Button::Left,
        Keycode::Right => Button::Right,
        _ => return None,
    })
}

struct Sound {
    device: AudioQueue<f32>,
    high_water: u32,
}

impl Sound {
    fn open(audio: &AudioSubsystem, format: AudioFormat) -> Result<Self, String> {
        let device = audio.open_queue::<f32, _>(
            None,
            &AudioSpecDesired {
                freq: Some(format.rate as i32),
                channels: Some(format.channels),
                samples: Some(512),
            },
        )?;
        // Keep latency bounded if the host device falls behind.
        let high_water = format.rate * u32::from(format.channels) * size_of::<f32>() as u32 / 15;
        device.resume();
        Ok(Self { device, high_water })
    }

    fn queue(&self, samples: &[f32]) -> Result<(), String> {
        if !samples.is_empty() && self.device.size() < self.high_water {
            self.device.queue_audio(samples)?;
        }
        Ok(())
    }
}

fn draw_frame<'a>(
    canvas: &mut WindowCanvas,
    creator: &'a TextureCreator<WindowContext>,
    texture: &mut Option<Texture<'a>>,
    frame: &Frame<'_>,
) -> Result<(), String> {
    if texture.as_ref().is_none_or(|texture| {
        let size = texture.query();
        size.width != frame.width || size.height != frame.height
    }) {
        *texture = Some(
            creator
                .create_texture_streaming(PixelFormatEnum::RGBA32, frame.width, frame.height)
                .map_err(|error| error.to_string())?,
        );
    }
    let texture = texture.as_mut().unwrap();
    texture
        .update(None, frame.rgba, frame.width as usize * 4)
        .map_err(|error| error.to_string())?;

    // SNES hires doubles horizontal samples within the same picture area.
    let width = frame.width.min(256);
    let height = frame.height;
    let scale = (WIDTH / width).min(HEIGHT / height);
    let (width, height) = (width * scale, height * scale);
    let dest = Rect::new(
        ((WIDTH - width) / 2) as i32,
        ((HEIGHT - height) / 2) as i32,
        width,
        height,
    );
    canvas.copy(texture, None, dest)
}

fn fit(text: &str, limit: usize) -> String {
    if text.chars().count() <= limit {
        text.to_owned()
    } else {
        format!("{}...", text.chars().take(limit - 3).collect::<String>())
    }
}

fn draw_text(
    canvas: &mut WindowCanvas,
    x: i32,
    y: i32,
    text: &str,
    scale: u32,
    color: Color,
) -> Result<(), String> {
    canvas.set_draw_color(color);
    for (column, character) in text.chars().enumerate() {
        let glyph = BASIC_FONTS
            .get(character)
            .unwrap_or_else(|| BASIC_FONTS.get('?').unwrap());
        for (row, bits) in glyph.into_iter().enumerate() {
            for bit in 0..8 {
                if bits & (1 << bit) != 0 {
                    let left = x + ((column * 8 + bit) as u32 * scale) as i32;
                    let top = y + (row as u32 * scale) as i32;
                    canvas.fill_rect(Rect::new(left, top, scale, scale))?;
                }
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests;
