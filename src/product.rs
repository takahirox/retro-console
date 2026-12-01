use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, Receiver, SyncSender, TryRecvError, TrySendError};
use std::thread;
use std::time::{Duration, Instant};

use retro_console::emulator::{AudioFormat, Frame, Game};
use retro_console::rom::{FileRoms, MAX_ROM_BYTES, RomImage};
use sha2::{Digest, Sha256};

use crate::frontend;

pub enum Command {
    Status,
    Import(String, Vec<u8>),
    Cartridge(String, Vec<u8>),
    Launch(String),
    Reset,
    Stop,
    Media(bool),
    Settings(String),
    Exit,
}

enum Output {
    Message(u8, Vec<u8>),
    Frame(AudioFormat, u32, u32, Vec<u8>, Vec<f32>),
}

pub struct Product {
    pub library: FileRoms,
    pub settings: String,
    root: PathBuf,
    commands: Receiver<Command>,
    output: SyncSender<Output>,
    media: bool,
    next_metrics: Instant,
}

pub fn run(root: PathBuf) -> Result<(), String> {
    let product = Product::new(root).map_err(|error| error.to_string())?;
    frontend::run_product(product)
}

impl Product {
    fn new(root: PathBuf) -> io::Result<Self> {
        fs::create_dir_all(root.join("roms"))?;
        fs::create_dir_all(root.join("saves"))?;
        let library = FileRoms::scan(&root.join("roms")).map_err(io::Error::other)?;
        let (sender, commands) = mpsc::sync_channel(16);
        thread::spawn(move || {
            let mut input = io::stdin().lock();
            while let Ok(command) = read_command(&mut input) {
                if sender.send(command).is_err() {
                    return;
                }
            }
            let _ = sender.send(Command::Exit);
        });
        let (output, receiver) = mpsc::sync_channel(8);
        thread::spawn(move || {
            let mut stdout = io::BufWriter::new(io::stdout().lock());
            let mut pcm = Vec::new();
            for message in receiver {
                let result = match message {
                    Output::Message(kind, payload) => write_message(&mut stdout, kind, &payload),
                    Output::Frame(format, width, height, rgba, samples) => send_frame(
                        &mut stdout,
                        &mut pcm,
                        format,
                        Frame {
                            width,
                            height,
                            rgba: &rgba,
                            samples: &samples,
                        },
                    ),
                };
                if result.is_err() {
                    break;
                }
            }
        });
        Ok(Self {
            library,
            settings: "Starting product services".into(),
            root,
            commands,
            output,
            media: false,
            next_metrics: Instant::now(),
        })
    }

    pub fn next(&self) -> Option<Command> {
        match self.commands.try_recv() {
            Ok(command) => Some(command),
            Err(TryRecvError::Empty) => None,
            Err(TryRecvError::Disconnected) => Some(Command::Exit),
        }
    }

    pub fn message(&self, kind: u8, payload: impl Into<Vec<u8>>) {
        if let Err(TrySendError::Full(message)) =
            self.output.try_send(Output::Message(kind, payload.into()))
        {
            // Control replies must reach the supervisor, while frame messages may be dropped.
            let _ = self.output.send(message);
        }
    }

    pub fn metrics(&mut self) {
        let now = Instant::now();
        if now >= self.next_metrics {
            self.next_metrics = now + Duration::from_secs(1);
            let _ = self
                .output
                .try_send(Output::Message(b'M', guest_metrics().into_bytes()));
        }
    }

    pub fn media(&mut self, enabled: bool) {
        self.media = enabled;
    }

    pub fn publish(&self, format: AudioFormat, frame: &Frame<'_>) {
        if self.media {
            let _ = self.output.try_send(Output::Frame(
                format,
                frame.width,
                frame.height,
                frame.rgba.to_vec(),
                frame.samples.to_vec(),
            ));
        }
    }

    pub fn import(&mut self, name: &str, bytes: Vec<u8>) -> Result<(), String> {
        let image = image(name, bytes)?;
        load(image.clone())?;
        atomic_file(&self.root.join("roms").join(name), &image.bytes, false)
            .map_err(|error| format!("Cannot import {name}: {error}"))?;
        self.library = FileRoms::scan(&self.root.join("roms"))?;
        Ok(())
    }

    pub fn save(&self, image: &RomImage) -> Save {
        let digest = Sha256::digest(&image.bytes);
        let system = match image.system {
            retro_console::rom::System::Nes => "fc",
            retro_console::rom::System::Snes => "sfc",
        };
        Save {
            path: self
                .root
                .join("saves")
                .join(format!("{system}-{digest:x}.sav")),
            previous: Vec::new(),
        }
    }
}

pub struct Save {
    path: PathBuf,
    previous: Vec<u8>,
}

impl Save {
    pub fn restore(&mut self, game: &mut Game) -> Result<(), String> {
        let Some(existing) = game.battery_save() else {
            return Ok(());
        };
        match File::open(&self.path) {
            Ok(file) => {
                let mut bytes = Vec::new();
                file.take(existing.len() as u64 + 1)
                    .read_to_end(&mut bytes)
                    .map_err(|error| error.to_string())?;
                game.restore_battery_save(&bytes)?;
                self.previous = bytes;
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                self.previous = existing.to_vec();
            }
            Err(error) => return Err(error.to_string()),
        }
        Ok(())
    }

    pub fn flush(&mut self, game: &Game) -> Result<(), String> {
        if let Some(bytes) = game.battery_save()
            && bytes != self.previous
        {
            atomic_file(&self.path, bytes, true).map_err(|error| error.to_string())?;
            self.previous = bytes.to_vec();
        }
        Ok(())
    }
}

fn atomic_file(path: &Path, bytes: &[u8], replace: bool) -> io::Result<()> {
    let directory = path.parent().unwrap();
    let mut temporary = tempfile::NamedTempFile::new_in(directory)?;
    temporary.write_all(bytes)?;
    temporary.as_file().sync_all()?;
    if replace {
        temporary.persist(path)?;
    } else {
        temporary.persist_noclobber(path)?;
    }
    File::open(directory)?.sync_all()
}

pub fn image(name: &str, bytes: Vec<u8>) -> Result<RomImage, String> {
    if name.is_empty()
        || name.len() > 160
        || name.starts_with('.')
        || name.contains(['/', '\\'])
        || name.chars().any(char::is_control)
    {
        return Err("Invalid ROM name".into());
    }
    RomImage::from_bytes(Path::new(name), bytes)
}

fn read_command(reader: &mut impl Read) -> io::Result<Command> {
    let mut header = [0; 5];
    reader.read_exact(&mut header)?;
    let size = u32::from_be_bytes(header[1..].try_into().unwrap()) as usize;
    let invalid = || io::Error::new(io::ErrorKind::InvalidData, "invalid product command");
    let maximum = match header[0] {
        b'U' | b'C' => MAX_ROM_BYTES + 161,
        b'L' => 160,
        b'O' => 512,
        b'J' => 1,
        _ => 0,
    };
    if size > maximum {
        return Err(invalid());
    }
    let mut payload = vec![0; size];
    reader.read_exact(&mut payload)?;
    let text = |bytes| String::from_utf8(bytes).map_err(|_| invalid());
    Ok(match header[0] {
        b'U' | b'C' => {
            let end = 1 + usize::from(*payload.first().ok_or_else(invalid)?);
            if end > size {
                return Err(invalid());
            }
            let bytes = payload.split_off(end);
            let name = text(payload.split_off(1))?;
            if header[0] == b'U' {
                Command::Import(name, bytes)
            } else {
                Command::Cartridge(name, bytes)
            }
        }
        b'L' => Command::Launch(text(payload)?),
        b'T' => Command::Status,
        b'R' => Command::Reset,
        b'S' => Command::Stop,
        b'J' if size == 1 => Command::Media(payload[0] == 1),
        b'O' => Command::Settings(text(payload)?),
        b'Q' => Command::Exit,
        _ => return Err(invalid()),
    })
}

pub(crate) fn load(image: RomImage) -> Result<Game, String> {
    std::panic::catch_unwind(|| Game::load(image))
        .map_err(|_| "Core could not load this cartridge".to_owned())?
}

fn write_message(output: &mut impl Write, kind: u8, payload: &[u8]) -> io::Result<()> {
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
