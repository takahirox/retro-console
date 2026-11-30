# retro-console

Play FC/NES and SFC/SNES cartridges in an AArch64 Linux virtual console. The developer dashboard on Apple Silicon macOS manages QEMU, virtual cartridges and the digital ROM library, game input, and browser streaming from the Rust console.

After [first-time VM setup](docs/virtual-console.md#first-time-dashboard-setup), launch the dashboard from the repository root.

```sh
scripts/dashboard
```

- [Virtual console guide](docs/virtual-console.md) covers setup, the SDL command-line workflow, controls, architecture, and the Raspberry Pi deployment path.
- [Dashboard screenshots and validation](docs/virtual-console.md#dashboard-validation) show the original FC and SFC fixtures running in QEMU.

## Contributing

- [Development workflow](docs/development-flow.md) for taking an Issue from planning through merge and closure.
- [Review guidelines](docs/review-guidelines.md) for verifying changes and reporting findings.
