use std::fs;
use std::io::{self, Read, Write};
use std::path::Path;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

use retro_console::emulator::{AudioFormat, Button, Controller, Frame, Game};
use retro_console::rom::{MAX_ROM_BYTES, RomImage, RomProvider};

const FRAME_INTERVAL: Duration = Duration::from_micros(16_639);
const INPUT_TIMEOUT: Duration = Duration::from_secs(1);
const BUTTONS: [Button; 12] = [
    Button::South,
    Button::East,
    Button::West,
    Button::North,
    Button::L,
    Button::R,
    Button::Select,
    Button::Start,
    Button::Up,
    Button::Down,
    Button::Left,
    Button::Right,
];

struct UploadedRom(String, Vec<u8>);

impl RomProvider for UploadedRom {
    fn len(&self) -> usize {
        1
    }

    fn name(&self, _: usize) -> &str {
        &self.0
    }

    fn load(&self, _: usize) -> Result<RomImage, String> {
        RomImage::from_bytes(Path::new(&self.0), self.1.clone())
    }
}

enum Command {
    Validate(UploadedRom),
    Play(UploadedRom),
    Stop,
    Input(u16),
}

pub fn run() -> Result<(), String> {
    let (sender, receiver) = mpsc::sync_channel(16);
    thread::spawn(move || {
        let mut input = io::stdin().lock();
        loop {
            match read_command(&mut input) {
                Ok(Some(command)) => {
                    if sender.send(command).is_err() {
                        break;
                    }
                }
                Ok(None) => break,
                Err(error) => {
                    eprintln!("Dashboard protocol: {error}");
                    break;
                }
            }
        }
    });

    let mut output = io::BufWriter::new(io::stdout().lock());
    serve(&receiver, &mut output).map_err(|error| error.to_string())
}

fn read_command(input: &mut impl Read) -> io::Result<Option<Command>> {
    let mut first = [0];
    if input.read(&mut first)? == 0 {
        return Ok(None);
    }
    let invalid = || io::Error::new(io::ErrorKind::InvalidData, "invalid command");
    match first[0] {
        b'S' => Ok(Some(Command::Stop)),
        b'I' => {
            let mut mask = [0; 2];
            input.read_exact(&mut mask)?;
            Ok(Some(Command::Input(u16::from_be_bytes(mask))))
        }
        b'V' | b'P' => {
            let mut header = [0; 5];
            input.read_exact(&mut header)?;
            let size = u32::from_be_bytes(header[1..].try_into().unwrap()) as usize;
            if header[0] == 0 || size > MAX_ROM_BYTES {
                return Err(invalid());
            }
            let mut name = vec![0; header[0] as usize];
            input.read_exact(&mut name)?;
            let name = String::from_utf8(name).map_err(|_| invalid())?;
            let mut bytes = vec![0; size];
            input.read_exact(&mut bytes)?;
            let rom = UploadedRom(name, bytes);
            Ok(Some(if first[0] == b'V' {
                Command::Validate(rom)
            } else {
                Command::Play(rom)
            }))
        }
        _ => Err(invalid()),
    }
}

fn serve(commands: &Receiver<Command>, output: &mut impl Write) -> io::Result<()> {
    message(output, b'H', env!("CARGO_PKG_VERSION").as_bytes())?;
    let mut game: Option<Game> = None;
    let mut controller = Controller::default();
    let mut input_at = Instant::now();
    let mut next_frame = Instant::now();
    let mut next_metrics = Instant::now();
    let mut pcm = Vec::new();
    loop {
        let deadline = if game.is_some() {
            next_frame.min(next_metrics)
        } else {
            next_metrics
        };
        let wait = deadline.saturating_duration_since(Instant::now());
        match commands.recv_timeout(wait) {
            Ok(Command::Input(mask)) => {
                for (index, button) in BUTTONS.into_iter().enumerate() {
                    controller.set(button, mask & (1 << index) != 0);
                }
                input_at = Instant::now();
            }
            Ok(Command::Validate(rom)) => reply(output, rom.load(0).and_then(load).map(drop))?,
            Ok(Command::Play(rom)) => {
                let result = rom.load(0).and_then(load).map(|loaded| {
                    game = Some(loaded);
                    controller = Controller::default();
                    next_frame = Instant::now();
                });
                reply(output, result)?;
            }
            Ok(Command::Stop) => {
                game = None;
                reply(output, Ok(()))?;
            }
            Err(RecvTimeoutError::Disconnected) => break,
            Err(RecvTimeoutError::Timeout) => {}
        }

        let now = Instant::now();
        if now >= next_metrics {
            message(output, b'M', guest_metrics().as_bytes())?;
            next_metrics = now + Duration::from_secs(1);
        }
        if now >= next_frame
            && let Some(playing) = &mut game
        {
            if now.duration_since(input_at) >= INPUT_TIMEOUT {
                controller = Controller::default();
            }
            let format = playing.audio_format();
            // A bad guest program should end the game without taking down the control channel.
            match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                playing
                    .step(controller)
                    .map(|frame| send_frame(output, &mut pcm, format, frame))
            })) {
                Ok(Ok(result)) => result?,
                Ok(Err(error)) => {
                    game = None;
                    message(output, b'X', error.as_bytes())?;
                }
                Err(_) => {
                    game = None;
                    message(output, b'X', b"Emulator stopped after a core panic")?;
                }
            }
            next_frame = (next_frame + FRAME_INTERVAL).max(Instant::now());
        }
    }
    Ok(())
}

fn load(image: RomImage) -> Result<Game, String> {
    std::panic::catch_unwind(|| Game::load(image))
        .map_err(|_| "Core could not load this cartridge".to_owned())?
}

fn reply(output: &mut impl Write, result: Result<(), String>) -> io::Result<()> {
    match result {
        Ok(()) => message(output, b'A', b""),
        Err(error) => message(output, b'E', error.as_bytes()),
    }
}

fn message(output: &mut impl Write, kind: u8, payload: &[u8]) -> io::Result<()> {
    output.write_all(&((payload.len() + 1) as u32).to_be_bytes())?;
    output.write_all(&[kind])?;
    output.write_all(payload)?;
    output.flush()
}

fn send_frame(
    output: &mut impl Write,
    pcm: &mut Vec<u8>,
    format: AudioFormat,
    frame: Frame<'_>,
) -> io::Result<()> {
    pcm.clear();
    let mut peak = 0.0_f32;
    for &sample in frame.samples {
        let sample = sample.clamp(-1.0, 1.0);
        peak = peak.max(sample.abs());
        pcm.extend_from_slice(&((sample * i16::MAX as f32) as i16).to_le_bytes());
    }

    // Type byte, width, height, audio rate, channel count, then source peak.
    let length = 14 + frame.rgba.len() + pcm.len();
    output.write_all(&(length as u32).to_be_bytes())?;
    output.write_all(b"F")?;
    output.write_all(&(frame.width as u16).to_be_bytes())?;
    output.write_all(&(frame.height as u16).to_be_bytes())?;
    output.write_all(&format.rate.to_be_bytes())?;
    output.write_all(&[format.channels])?;
    output.write_all(&peak.to_be_bytes())?;
    output.write_all(frame.rgba)?;
    output.write_all(pcm)?;
    output.flush()
}

fn guest_metrics() -> String {
    let cpu = fs::read_to_string("/proc/stat").ok().and_then(|stats| {
        let mut fields = stats.lines().next()?.split_whitespace();
        if fields.next()? != "cpu" {
            return None;
        }
        let times: Vec<u64> = fields
            .take(8)
            .map(str::parse)
            .collect::<Result<_, _>>()
            .ok()?;
        let idle = times.get(3)? + times.get(4)?;
        let total: u64 = times.iter().sum();
        Some(format!("{} {total}", total - idle))
    });
    let memory = fs::read_to_string("/proc/meminfo").ok().and_then(|stats| {
        let kib = |key: &str| -> Option<u64> {
            stats
                .lines()
                .find_map(|line| line.strip_prefix(key))?
                .split_whitespace()
                .next()?
                .parse()
                .ok()
        };
        let total = kib("MemTotal:")?;
        let used = total.checked_sub(kib("MemAvailable:")?)?;
        Some(format!("{used} {total}"))
    });
    format!(
        "{} {}",
        cpu.as_deref().unwrap_or("- -"),
        memory.as_deref().unwrap_or("- -")
    )
}
