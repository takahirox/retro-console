# retro-console

Play FC/NES and SFC/SNES games in a standalone AArch64 Linux console. The guest runs the SDL launcher, game sessions, ROM library, device integration and optional browser sharing. The same locked Rust build and Linux services are packaged for QEMU and Raspberry Pi Zero 2 W/WH.

On Apple Silicon macOS, use `scripts/vm setup`, `scripts/dashboard setup` and `scripts/dashboard` to start the development dashboard. The [virtual console guide](docs/virtual-console.md#first-time-qemu-setup) lists prerequisites and guest installation steps. Once installed, use **Boot VM** to play on the embedded QEMU Virtual TV and open guest management, the phone receiver and virtual device controls from the same page.

![Guest SDL launcher in the development dashboard](docs/screenshots/dashboard-launcher.png)

- [Virtual console guide](docs/virtual-console.md) covers the single-page workflow, keyboard and audio controls, troubleshooting and the Pi SD image.
- [Browser dashboard validation](docs/validation-issue-9.md) records the QEMU framebuffer, input and guest panel checks.
- [Architecture and fidelity](docs/virtual-console.md#architecture-and-fidelity) maps each product feature to its QEMU interface and remaining board checks.
- [Cartridge reader protocol](docs/cartridge-protocol.md) specifies the Linux-to-MCU wire format.
- [Validation results](docs/validation-issue-7.md) record the guest, browser and image checks for Issue #7.

## Contributing

- [Development workflow](docs/development-flow.md)
- [Review guidelines](docs/review-guidelines.md)
