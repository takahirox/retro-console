# retro-console

Play FC/NES and SFC/SNES games in a standalone AArch64 Linux console. The guest runs the SDL launcher, game sessions, ROM library, device integration and optional browser sharing. The same locked Rust build and Linux services are packaged for QEMU and Raspberry Pi Zero 2 W/WH.

- [Virtual console guide](docs/virtual-console.md) covers guest setup, local controls, browser sharing, device tests and the Pi SD image.
- [Architecture and fidelity](docs/virtual-console.md#architecture-and-fidelity) maps each product feature to its QEMU interface and remaining board checks.
- [Cartridge reader protocol](docs/cartridge-protocol.md) specifies the Linux-to-MCU wire format.
- [Validation results](docs/validation-issue-7.md) record the guest, browser and image checks for Issue #7.

## Contributing

- [Development workflow](docs/development-flow.md)
- [Review guidelines](docs/review-guidelines.md)
