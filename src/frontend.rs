use std::thread;
use std::time::{Duration, Instant};

use font8x8::{BASIC_FONTS, UnicodeFonts};
use sdl2::audio::{AudioQueue, AudioSpecDesired};
use sdl2::controller::{Axis, Button as PadButton, GameController};
use sdl2::event::{Event, WindowEvent};
use sdl2::keyboard::Keycode;
use sdl2::pixels::{Color, PixelFormatEnum};
use sdl2::rect::Rect;
use sdl2::render::{Texture, TextureCreator, WindowCanvas};
use sdl2::video::WindowContext;
use sdl2::{AudioSubsystem, Sdl};

use retro_console::emulator::{AudioFormat, Button, Controller, Frame, Game};
use retro_console::rom::{FileRoms, RomImage, RomProvider};

use crate::product::{self, Command, Product, Save};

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
    run_frontend(roms, None)
}

pub fn run_product(product: Product) -> Result<(), String> {
    run_frontend(&FileRoms::default(), Some(product))
}

fn run_frontend(roms: &dyn RomProvider, product: Option<Product>) -> Result<(), String> {
    let sdl = sdl2::init()?;
    let mut canvas = canvas(&sdl)?;
    let textures = canvas.texture_creator();
    let mut ui = Frontend::new(&sdl, roms, &textures);
    ui.product = product;
    let mut events = sdl.event_pump()?;
    if let Some(product) = &ui.product {
        product.message(b'H', env!("CARGO_PKG_VERSION"));
    }

    eprintln!(
        "Retro Console ready. {} cartridge(s) found.",
        ui.roms().len()
    );
    let mut deadline = Instant::now();
    loop {
        if !ui.commands(&mut canvas)? {
            return Ok(());
        }
        for event in events.poll_iter() {
            if !ui.handle(event, &mut canvas) {
                ui.flush_save()?;
                return Ok(());
            }
        }
        ui.draw(&mut canvas)?;
        canvas.present();
        deadline += if ui.playing.is_some() {
            FRAME_INTERVAL
        } else {
            Duration::from_millis(33)
        };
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
    product: Option<Product>,
    controllers: Vec<GameController>,
    gamepads: Option<sdl2::GameControllerSubsystem>,
    settings: bool,
    confirm: Option<Keycode>,
    selected: usize,
    error: Option<String>,
    playing: Option<Playing>,
    audio: Result<AudioSubsystem, String>,
    textures: &'a TextureCreator<WindowContext>,
    texture: Option<Texture<'a>>,
}

struct Playing {
    game: Game,
    name: String,
    image: Option<RomImage>,
    save: Option<Save>,
    next_save: Instant,
    buttons: Controller,
    sound: Option<Sound>,
}

impl<'a> Frontend<'a> {
    fn new(
        sdl: &Sdl,
        roms: &'a dyn RomProvider,
        textures: &'a TextureCreator<WindowContext>,
    ) -> Self {
        let gamepads = sdl.game_controller().ok();
        let controllers = gamepads.as_ref().map_or_else(Vec::new, |pads| {
            (0..pads.num_joysticks().unwrap_or(0))
                .filter_map(|index| pads.open(index).ok())
                .collect()
        });
        Self {
            roms,
            product: None,
            controllers,
            gamepads,
            settings: false,
            confirm: None,
            selected: 0,
            error: None,
            playing: None,
            audio: sdl.audio(),
            textures,
            texture: None,
        }
    }

    fn roms(&self) -> &dyn RomProvider {
        self.product
            .as_ref()
            .map_or(self.roms, |product| &product.library)
    }

    fn commands(&mut self, canvas: &mut WindowCanvas) -> Result<bool, String> {
        if let Some(product) = &mut self.product {
            product.metrics();
        }
        while let Some(command) = self.product.as_ref().and_then(Product::next) {
            let result = match command {
                Command::Status => {
                    let status = serde_json::json!({
                        "game": self.playing.as_ref().map(|playing| &playing.name),
                        "library": (0..self.roms().len()).map(|i| self.roms().name(i)).collect::<Vec<_>>(),
                        "controllers": self.controllers.iter().map(GameController::name).collect::<Vec<_>>(),
                        "error": self.error,
                    });
                    self.product
                        .as_ref()
                        .unwrap()
                        .message(b'T', status.to_string());
                    continue;
                }
                Command::Media(enabled) => {
                    self.product.as_mut().unwrap().media(enabled);
                    continue;
                }
                Command::Settings(settings) => {
                    self.product.as_mut().unwrap().settings = settings;
                    continue;
                }
                Command::Exit => {
                    self.flush_save()?;
                    self.product.as_ref().unwrap().message(b'Q', []);
                    return Ok(false);
                }
                Command::Import(name, bytes) => self.product.as_mut().unwrap().import(&name, bytes),
                Command::Launch(name) => (0..self.roms().len())
                    .find(|&index| self.roms().name(index) == name)
                    .ok_or_else(|| "ROM is not in the console library".to_owned())
                    .and_then(|index| {
                        self.selected = index;
                        let image = self.roms().load(index)?;
                        self.start_image(canvas, name, image)
                    }),
                Command::Cartridge(name, bytes) => product::image(&name, bytes)
                    .and_then(|image| self.start_image(canvas, name, image)),
                Command::Reset => self.reset(canvas),
                Command::Stop => self.stop(canvas),
            };
            self.product.as_ref().unwrap().message(
                if result.is_ok() { b'A' } else { b'E' },
                result.err().unwrap_or_default(),
            );
        }
        Ok(true)
    }

    fn handle(&mut self, event: Event, canvas: &mut WindowCanvas) -> bool {
        match event {
            Event::Quit { .. } => return self.product.is_some(),
            Event::ControllerDeviceAdded { which, .. } => {
                if let Some(pad) = self
                    .gamepads
                    .as_ref()
                    .and_then(|pads| pads.open(which).ok())
                    && !self
                        .controllers
                        .iter()
                        .any(|other| other.instance_id() == pad.instance_id())
                {
                    self.controllers.push(pad);
                }
            }
            Event::ControllerDeviceRemoved { which, .. } => {
                self.controllers.retain(|pad| pad.instance_id() != which);
            }
            Event::ControllerButtonDown { button, .. }
                if self.playing.is_none() && !self.settings =>
            {
                match button {
                    PadButton::DPadUp => self.selected = self.selected.saturating_sub(1),
                    PadButton::DPadDown => self.select_next(),
                    PadButton::A if !self.roms().is_empty() => self.start(canvas),
                    _ => {}
                }
            }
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
                if self.product.is_some() && self.product_key(key, canvas) {
                    return true;
                }
                if let Some(playing) = &mut self.playing {
                    if key == Keycode::Escape {
                        if let Err(error) = self.stop(canvas) {
                            self.report(error);
                        }
                    } else if let Some(button) = button(key) {
                        playing.buttons.set(button, true);
                    }
                } else {
                    match key {
                        Keycode::Escape => return self.product.is_some(),
                        Keycode::Up => self.selected = self.selected.saturating_sub(1),
                        Keycode::Down => self.select_next(),
                        Keycode::Return if !self.roms().is_empty() => self.start(canvas),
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

    fn select_next(&mut self) {
        self.selected = (self.selected + 1).min(self.roms().len().saturating_sub(1));
    }

    fn product_key(&mut self, key: Keycode, canvas: &mut WindowCanvas) -> bool {
        let confirmed = self.confirm.take() == Some(key);
        let action = match key {
            Keycode::F1 => {
                self.settings = !self.settings;
                return true;
            }
            Keycode::Escape if self.settings => {
                self.settings = false;
                return true;
            }
            Keycode::F5 if self.playing.is_some() && !self.settings => {
                if let Err(error) = self.reset(canvas) {
                    self.report(error);
                }
                return true;
            }
            Keycode::F2 if self.settings => "discover",
            Keycode::F3 if self.settings => "pair-next",
            Keycode::F4 if self.settings => "disconnect",
            Keycode::F5 if self.settings => "reconnect",
            Keycode::F6 if self.settings => "access-point",
            Keycode::F7 if self.settings => "cartridge",
            Keycode::F8 if self.settings => "update",
            Keycode::F9 if self.settings => "sharing",
            Keycode::F10 | Keycode::F12 if self.settings => {
                if !confirmed {
                    self.confirm = Some(key);
                    return true;
                }
                if let Err(error) = self.flush_save() {
                    self.report(error);
                    return true;
                }
                if key == Keycode::F10 {
                    "reboot"
                } else {
                    "shutdown"
                }
            }
            _ => return self.settings,
        };
        self.product.as_ref().unwrap().message(b'D', action);
        true
    }

    fn start(&mut self, canvas: &mut WindowCanvas) {
        let name = self.roms().name(self.selected).to_owned();
        if let Err(error) = self
            .roms()
            .load(self.selected)
            .and_then(|image| self.start_image(canvas, name, image))
        {
            self.report(error);
        }
    }

    fn start_image(
        &mut self,
        canvas: &mut WindowCanvas,
        name: String,
        image: RomImage,
    ) -> Result<(), String> {
        self.flush_save()?;
        let mut game = if self.product.is_some() {
            product::load(image.clone())?
        } else {
            Game::load(image.clone())?
        };
        let mut save = self.product.as_ref().map(|product| product.save(&image));
        if let Some(save) = &mut save {
            save.restore(&mut game)?;
        }

        // Release the old SDL queue before opening a new one on single-device backends.
        self.playing = None;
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
        let _ = canvas
            .window_mut()
            .set_title(&format!("{TITLE} | {name}{audio_status}"));
        self.error = None;
        self.settings = false;
        self.playing = Some(Playing {
            game,
            name,
            image: self.product.as_ref().map(|_| image),
            save,
            next_save: Instant::now() + Duration::from_secs(1),
            buttons: Controller::default(),
            sound,
        });
        if let Some(product) = &self.product {
            product.message(b'K', []);
        }
        Ok(())
    }

    fn reset(&mut self, canvas: &mut WindowCanvas) -> Result<(), String> {
        let playing = self.playing.as_ref().ok_or("No game is running")?;
        let image = playing
            .image
            .clone()
            .ok_or("Reset is available in product mode")?;
        self.start_image(canvas, playing.name.clone(), image)
    }

    fn flush_save(&mut self) -> Result<(), String> {
        if let Some(playing) = &mut self.playing
            && let Some(save) = &mut playing.save
        {
            save.flush(&playing.game)
                .map_err(|error| format!("Cannot write save: {error}"))?;
        }
        Ok(())
    }

    fn stop(&mut self, canvas: &mut WindowCanvas) -> Result<(), String> {
        self.flush_save()?;
        self.playing = None;
        let _ = canvas.window_mut().set_title(TITLE);
        if let Some(product) = &self.product {
            product.message(b'K', []);
        }
        Ok(())
    }

    fn report(&mut self, error: String) {
        let message = if self.selected < self.roms().len() {
            format!("{}: {error}", self.roms().name(self.selected))
        } else {
            error
        };
        eprintln!("{message}");
        self.error = Some(message);
    }

    fn draw(&mut self, canvas: &mut WindowCanvas) -> Result<(), String> {
        if let Some(playing) = &mut self.playing {
            if Instant::now() >= playing.next_save {
                playing.next_save = Instant::now() + Duration::from_secs(1);
                if let Err(error) = self.flush_save() {
                    self.report(error);
                }
            }
            let playing = self.playing.as_mut().unwrap();
            let buttons = playing.buttons.merged(pad_buttons(&self.controllers));
            let format = playing.game.audio_format();
            let output = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                let frame = playing.game.step(buttons)?;
                if let Some(sound) = &playing.sound
                    && let Err(error) = sound.queue(frame.samples)
                {
                    eprintln!("Audio output stopped: {error}");
                    playing.sound = None;
                    let _ = canvas
                        .window_mut()
                        .set_title(&format!("{TITLE} | {} (audio unavailable)", playing.name));
                }
                if let Some(product) = &self.product {
                    product.publish(format, &frame);
                }
                canvas.set_draw_color(Color::BLACK);
                canvas.clear();
                draw_frame(canvas, self.textures, &mut self.texture, &frame)
            }));
            match output {
                Ok(Ok(())) if !self.settings => return Ok(()),
                Ok(Ok(())) => {}
                failure => {
                    let error = failure
                        .ok()
                        .and_then(Result::err)
                        .unwrap_or_else(|| "Emulator stopped after a core panic".to_owned());
                    let stop = self.stop(canvas);
                    self.report(stop.err().unwrap_or(error));
                }
            }
        }
        if self.settings {
            self.draw_settings(canvas)
        } else {
            self.draw_menu(canvas)
        }
    }

    fn draw_settings(&self, canvas: &mut WindowCanvas) -> Result<(), String> {
        canvas.set_draw_color(BACKGROUND);
        canvas.clear();
        draw_text(canvas, 32, 24, "Settings", 3, TEXT)?;
        let controls = [
            "F2  Find Bluetooth controllers    F3  Pair next device",
            "F4  Disconnect                     F5  Reconnect",
            "F6  Toggle Wi-Fi access point      F7  Read cartridge",
            "F8  Install update                  F9  Toggle sharing",
            "F10  Reboot                         F12  Shut down",
            "Esc  Back",
        ];
        for (index, text) in controls.into_iter().enumerate() {
            draw_text(canvas, 32, 65 + index as i32 * 18, text, 1, MUTED)?;
        }
        if let Some(product) = &self.product {
            for (index, line) in product.settings.lines().take(12).enumerate() {
                draw_text(canvas, 32, 190 + index as i32 * 16, &fit(line, 72), 1, TEXT)?;
            }
        }
        if self.confirm.is_some() {
            draw_text(
                canvas,
                32,
                420,
                "Press the same key again to confirm.",
                1,
                ALERT,
            )?;
        }
        if let Some(error) = &self.error {
            draw_text(canvas, 32, 444, &fit(error, 72), 1, ALERT)?;
        }
        Ok(())
    }

    fn draw_menu(&self, canvas: &mut WindowCanvas) -> Result<(), String> {
        canvas.set_draw_color(BACKGROUND);
        canvas.clear();
        draw_text(canvas, 32, 24, "Retro Console", 3, TEXT)?;
        draw_text(
            canvas,
            32,
            64,
            if self.product.is_some() {
                "Up / Down  Select     Enter  Play     F1  Settings"
            } else {
                "Up / Down  Select     Enter  Play     Esc  Quit"
            },
            1,
            MUTED,
        )?;
        draw_text(
            canvas,
            32,
            77,
            if self.product.is_some() {
                "In game  F5  Reset     Esc  Stop     Z / X  Main buttons"
            } else {
                "In game  Z / X  Main buttons     Esc  Back"
            },
            1,
            MUTED,
        )?;
        if self.roms().is_empty() {
            draw_text(
                canvas,
                32,
                108,
                if self.product.is_some() {
                    "Import a ROM using the product web UI."
                } else {
                    "Add .nes or .sfc files and restart."
                },
                2,
                TEXT,
            )?;
        }

        let first = self.selected.saturating_sub(MENU_ROWS - 1);
        for (row, index) in (first..self.roms().len()).take(MENU_ROWS).enumerate() {
            let y = 94 + row as i32 * 29;
            if index == self.selected {
                canvas.set_draw_color(SELECTION);
                canvas.fill_rect(Rect::new(24, y, WIDTH - 48, 27))?;
            }
            let name = fit(self.roms().name(index), 35);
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

fn pad_buttons(pads: &[GameController]) -> Controller {
    let mut controller = Controller::default();
    for (game, pad) in [
        (Button::South, PadButton::A),
        (Button::East, PadButton::B),
        (Button::West, PadButton::X),
        (Button::North, PadButton::Y),
        (Button::Select, PadButton::Back),
        (Button::Start, PadButton::Start),
        (Button::L, PadButton::LeftShoulder),
        (Button::R, PadButton::RightShoulder),
        (Button::Up, PadButton::DPadUp),
        (Button::Down, PadButton::DPadDown),
        (Button::Left, PadButton::DPadLeft),
        (Button::Right, PadButton::DPadRight),
    ] {
        controller.set(
            game,
            pads.iter().filter(|pad| pad.attached()).any(|device| {
                device.button(pad)
                    || match game {
                        Button::Up => device.axis(Axis::LeftY) < -16000,
                        Button::Down => device.axis(Axis::LeftY) > 16000,
                        Button::Left => device.axis(Axis::LeftX) < -16000,
                        Button::Right => device.axis(Axis::LeftX) > 16000,
                        _ => false,
                    }
            }),
        );
    }
    controller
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
