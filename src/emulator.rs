use nes_core::Nes;
use snes_core::Machine;

use crate::rom::{RomImage, System};

#[derive(Clone, Copy)]
pub enum Button {
    South = 0x8000,
    West = 0x4000,
    Select = 0x2000,
    Start = 0x1000,
    Up = 0x0800,
    Down = 0x0400,
    Left = 0x0200,
    Right = 0x0100,
    East = 0x0080,
    North = 0x0040,
    L = 0x0020,
    R = 0x0010,
}

#[derive(Clone, Copy, Default)]
pub struct Controller(u16);

impl Controller {
    pub fn merged(self, other: Self) -> Self {
        Self(self.0 | other.0)
    }

    pub fn set(&mut self, button: Button, pressed: bool) {
        if pressed {
            self.0 |= button as u16;
        } else {
            self.0 &= !(button as u16);
        }
    }

    fn nes(self) -> u8 {
        use nes_core::button;
        [
            (Button::South, button::A),
            (Button::East, button::B),
            (Button::Select, button::SELECT),
            (Button::Start, button::START),
            (Button::Up, button::UP),
            (Button::Down, button::DOWN),
            (Button::Left, button::LEFT),
            (Button::Right, button::RIGHT),
        ]
        .into_iter()
        .filter(|(button, _)| self.0 & *button as u16 != 0)
        .fold(0, |mask, (_, bit)| mask | bit)
    }
}

#[derive(Clone, Copy)]
pub struct AudioFormat {
    pub rate: u32,
    pub channels: u8,
}

pub struct Frame<'a> {
    pub width: u32,
    pub height: u32,
    pub rgba: &'a [u8],
    pub samples: &'a [f32],
}

pub struct Game {
    core: Core,
    snes_audio: Vec<f32>,
}

enum Core {
    Nes(Box<Nes>),
    Snes(Box<Machine>),
}

impl Game {
    pub fn load(image: RomImage) -> Result<Self, String> {
        let core = match image.system {
            System::Nes => Core::Nes(Box::new(
                Nes::from_ines(&image.bytes).map_err(|error| error.to_string())?,
            )),
            System::Snes => {
                // Some malformed headers make the pinned upstream loader panic.
                let machine = std::panic::catch_unwind(|| Machine::new(&image.bytes))
                    .map_err(|_| "SNES core could not initialize this cartridge".to_owned())??;
                Core::Snes(Box::new(machine))
            }
        };
        Ok(Self {
            core,
            snes_audio: Vec::new(),
        })
    }

    pub fn battery_save(&self) -> Option<&[u8]> {
        match &self.core {
            Core::Nes(nes) => nes.save_bytes(),
            Core::Snes(_) => None,
        }
    }

    pub fn restore_battery_save(&mut self, bytes: &[u8]) -> Result<(), String> {
        match &mut self.core {
            Core::Nes(nes) if nes.save_bytes().is_some() => {
                if nes.restore_battery_ram(bytes) {
                    Ok(())
                } else {
                    Err("Save size does not match FC cartridge RAM".into())
                }
            }
            _ => Err("Cartridge battery save is unsupported".into()),
        }
    }

    pub fn audio_format(&self) -> AudioFormat {
        match self.core {
            Core::Nes(_) => AudioFormat {
                rate: nes_core::SAMPLE_RATE,
                channels: 1,
            },
            Core::Snes(_) => AudioFormat {
                rate: 32_000,
                channels: 2,
            },
        }
    }

    pub fn step(&mut self, controller: Controller) -> Result<Frame<'_>, String> {
        match &mut self.core {
            Core::Nes(nes) => {
                nes.set_controller(0, controller.nes());
                if !nes.run_frame() {
                    return Err("NES CPU halted (invalid or unsupported program)".into());
                }
                Ok(Frame {
                    width: nes_core::WIDTH as u32,
                    height: nes_core::HEIGHT as u32,
                    rgba: nes.frame(),
                    samples: nes.audio(),
                })
            }
            Core::Snes(snes) => {
                snes.set_buttons(controller.0);
                snes.run_frame()?;
                self.snes_audio = snes.take_audio();
                Ok(Frame {
                    width: snes.framebuffer_width() as u32,
                    height: snes.framebuffer_height() as u32,
                    rgba: snes.framebuffer(),
                    samples: &self.snes_audio,
                })
            }
        }
    }
}
