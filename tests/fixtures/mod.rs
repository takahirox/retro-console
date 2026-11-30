// SPDX-License-Identifier: CC0-1.0
//! Original diagnostic cartridge programs dedicated to the public domain.
//! Instructions are encoded inline so fixture generation needs no cross-assembler.

pub const NES_NAME: &str = "FC Controller.nes";
pub const SNES_NAME: &str = "SFC Controller.sfc";

pub fn nes() -> Vec<u8> {
    let mut image = vec![0; 16 + 0x4000 + 0x2000];
    image[..6].copy_from_slice(b"NES\x1a\x01\x01");
    #[rustfmt::skip]
    let program = [
        0x78, 0xd8, 0xa2, 0xff, 0x9a, 0xe8, // SEI; CLD; LDX #$ff; TXS; INX
        0x8e, 0x00, 0x20, 0x8e, 0x01, 0x20, // Disable PPU interrupts and rendering.
        0x8e, 0x10, 0x40, 0x8e, 0x15, 0x40, // Disable DMC interrupts and APU channels.
        0x2c, 0x02, 0x20,                   // Clear the power-on VBlank flag.
        0x2c, 0x02, 0x20, 0x10, 0xfb,       // Wait for VBlank twice for PPU warmup.
        0x2c, 0x02, 0x20, 0x10, 0xfb,
        0xa9, 0xbf, 0x8d, 0x00, 0x40,       // Pulse 1, 50% duty, constant volume.
        0xa9, 0xfd, 0x8d, 0x02, 0x40,       // Timer low byte (roughly 440 Hz).
        // $8029: wait for VBlank, then strobe and read controller port 1.
        0x2c, 0x02, 0x20, 0x10, 0xfb,
        0xa9, 0x01, 0x8d, 0x16, 0x40,
        0xa9, 0x00, 0x8d, 0x16, 0x40,
        0xad, 0x16, 0x40, 0x29, 0x01,       // Is A (first serial bit) held?
        0x8d, 0x15, 0x40,                   // Enable pulse 1 only while held.
        0xf0, 0x09,                         // BEQ released
        0xa9, 0x00, 0x8d, 0x03, 0x40,       // Reload timer high bits and length.
        0xa2, 0x2a, 0xd0, 0x02,             // LDX #green; BNE color
        0xa2, 0x21,                         // released: LDX #blue
        0xa9, 0x3f, 0x8d, 0x06, 0x20,       // color: address $3f00.
        0xa9, 0x00, 0x8d, 0x06, 0x20,
        0x8e, 0x07, 0x20,                   // Write the universal backdrop color.
        0x8d, 0x06, 0x20, 0x8d, 0x06, 0x20, // Restore address to $0000.
        0x4c, 0x29, 0x80,                   // JMP wait
    ];
    image[16..16 + program.len()].copy_from_slice(&program);
    image[16 + 0x3ffa..16 + 0x4000].copy_from_slice(&[0, 0x80, 0, 0x80, 0, 0x80]);
    image
}

pub fn snes() -> Vec<u8> {
    let mut image = vec![0; 0x8000];
    #[rustfmt::skip]
    let program = [
        0x78, 0xd8,                          // SEI; CLD. Stay in 8-bit emulation mode.
        0xa9, 0x80, 0x8d, 0x00, 0x21,        // Force blank during setup.
        0x9c, 0x2c, 0x21, 0x9c, 0x2d, 0x21,  // Turn off all main/subscreen layers.
        0x9c, 0x00, 0x42,                    // No interrupts or automatic joypad reads.
        0x9c, 0x21, 0x21,                    // Address CGRAM color 0.
        0xa9, 0x1f, 0x8d, 0x22, 0x21,
        0x9c, 0x22, 0x21,                    // Initial BGR555 color $001f (red).
        0xa9, 0x0f, 0x8d, 0x00, 0x21,        // Unblank, full brightness.
        // Wait for a fresh VBlank to update CGRAM safely.
        0xad, 0x12, 0x42, 0x30, 0xfb,        // LDA $4212; BMI back (while in VBlank).
        0xad, 0x12, 0x42, 0x10, 0xfb,        // LDA $4212; BPL back (until VBlank).
        0xa9, 0x01, 0x8d, 0x16, 0x40,
        0x9c, 0x16, 0x40,
        0xad, 0x16, 0x40, 0x29, 0x01,        // Is B (first serial bit) held?
        0xf0, 0x06,                          // BEQ released
        0xa2, 0xe0, 0xa0, 0x03, 0x80, 0x04,  // Green $03e0; BRA color
        0xa2, 0x1f, 0xa0, 0x00,              // released: red $001f
        0x9c, 0x21, 0x21,                    // color: address CGRAM 0.
        0x8e, 0x22, 0x21, 0x8c, 0x22, 0x21,  // Write color low byte, then high byte.
        0x80, 0xd2,                          // BRA wait for a fresh VBlank
    ];
    image[..program.len()].copy_from_slice(&program);
    image[0x7fc0..0x7fd5].copy_from_slice(b"RETRO CONSOLE INPUT  ");
    image[0x7fd5] = 0x20; // Slow LoROM
    image[0x7fd7] = 5; // 32 KiB
    image[0x7ffa..].copy_from_slice(&[0, 0x80, 0, 0x80, 0, 0x80]);
    let checksum = image
        .iter()
        .fold(0x1feu16, |sum, byte| sum.wrapping_add(u16::from(*byte)));
    image[0x7fdc..0x7fde].copy_from_slice(&(!checksum).to_le_bytes());
    image[0x7fde..0x7fe0].copy_from_slice(&checksum.to_le_bytes());
    image
}
