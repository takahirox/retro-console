use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};

pub const MAX_ROM_BYTES: usize = 4 * 1024 * 1024 + 512;

#[derive(Clone, Copy)]
pub enum System {
    Nes,
    Snes,
}

#[derive(Clone)]
pub struct RomImage {
    pub system: System,
    pub bytes: Vec<u8>,
}

impl RomImage {
    pub fn from_bytes(name: &Path, bytes: Vec<u8>) -> Result<Self, String> {
        if bytes.len() > MAX_ROM_BYTES {
            return Err(format!("ROM is too large: {}", name.display()));
        }
        Ok(Self {
            system: system(name)?,
            bytes,
        })
    }
}

/// A picker can enumerate and read cartridges from any provider. The emulator only sees
/// the resulting bytes and console type, so a reader can implement this interface later.
pub trait RomProvider {
    fn len(&self) -> usize;
    fn name(&self, index: usize) -> &str;
    fn load(&self, index: usize) -> Result<RomImage, String>;

    fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

#[derive(Default)]
pub struct FileRoms {
    files: Vec<PathBuf>,
}

impl FileRoms {
    pub fn scan(directory: &Path) -> Result<Self, String> {
        let files = (|| -> std::io::Result<_> {
            let mut files = Vec::new();
            for entry in fs::read_dir(directory)? {
                let entry = entry?;
                let path = entry.path();
                if system(&path).is_ok() && entry.file_type()?.is_file() {
                    files.push(path);
                }
            }
            files.sort();
            Ok(files)
        })()
        .map_err(|error| format!("Cannot scan {}: {error}", directory.display()))?;
        Ok(Self { files })
    }

    pub fn read(path: &Path) -> Result<RomImage, String> {
        system(path)?;
        let mut bytes = Vec::new();
        File::open(path)
            .and_then(|file| file.take(MAX_ROM_BYTES as u64 + 1).read_to_end(&mut bytes))
            .map_err(|error| format!("Cannot read {}: {error}", path.display()))?;
        RomImage::from_bytes(path, bytes)
    }
}

impl RomProvider for FileRoms {
    fn len(&self) -> usize {
        self.files.len()
    }

    fn name(&self, index: usize) -> &str {
        self.files[index]
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("<non-UTF-8 filename>")
    }

    fn load(&self, index: usize) -> Result<RomImage, String> {
        Self::read(&self.files[index])
    }
}

fn system(path: &Path) -> Result<System, String> {
    let extension = path.extension().and_then(|ext| ext.to_str());
    match extension.map(str::to_ascii_lowercase).as_deref() {
        Some("nes") => Ok(System::Nes),
        Some("sfc") => Ok(System::Snes),
        _ => Err(format!("Unsupported ROM extension: {}", path.display())),
    }
}
