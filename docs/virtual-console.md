# Virtual console development

The virtual console runs NTSC FC/NES and SFC/SNES cartridges on AArch64 Linux. Developers can use a host browser dashboard or open the product's SDL cartridge picker in QEMU. Use the original fixtures or ROMs you have permission to use.

## First-time dashboard setup

Use Apple Silicon macOS with Homebrew, QEMU (including its AArch64 UEFI firmware), `mkisofs` from cdrtools, Python 3.10 or later, and a current Chrome browser. Setup uses Bash, curl, shasum, tar, and OpenSSH. Allow internet access for the Debian image, Debian packages, Rust toolchain, and Cargo dependencies. Allow several GiB for the VM and builds.

From a clean checkout, run the following in one terminal.

```sh
brew install qemu cdrtools python
scripts/vm setup
VM_DISPLAY=none VM_AUDIO=none scripts/vm boot
```

In a second terminal, run the existing provisioning and build commands once SSH is available. The last two commands copy the generated fixtures to the host for upload and shut down the setup VM.

```sh
scripts/vm provision
scripts/vm sync
scripts/vm ssh 'cd retro-console && scripts/guest toolchain && scripts/guest build && scripts/guest fixtures'
mkdir -p .dev/fixtures
scripts/vm ssh 'tar -C retro-console/.dev/roms -cf - .' | tar -xf - -C .dev/fixtures
scripts/vm ssh 'sudo poweroff'
```

The setup verifies a pinned Debian disk image and creates a persistent copy-on-write disk under `.dev/vm`. Setup reuses an existing disk. Shut down the CLI VM before launching the dashboard. After changing Rust sources, sync and rebuild them with the same commands while the guest is running, then stop and boot or restart it from the dashboard to start the rebuilt console.

## Launch the dashboard

```sh
scripts/dashboard
```

Open `http://127.0.0.1:8765` if the browser does not open automatically. `--no-browser`, `--port`, and `--ssh-port` are available for headless testing and port conflicts. Use the same SSH port for `scripts/vm` commands via `SSH_PORT`. Run one dashboard per worktree.

- **Boot VM** starts headless QEMU, waits for SSH, verifies `aarch64`, and starts the Rust console. **Shut down** requests a clean guest poweroff and waits for QEMU to exit. **Restart VM** performs both operations with the same disk. **Stop game** releases the current emulation session while the VM stays up. **Reset game** reopens the running source and constructs a new emulator instance.
- **Virtual cartridge** accepts one uploaded `.nes` or `.sfc` image. Insert and launch are separate operations. Ejecting a playing cartridge stops it and empties the slot. A digital game continues playing when the slot is ejected. The inserted image remains available across VM restarts during the dashboard session. It clears when the dashboard exits.
- **Game library** imports ROMs into `.dev/dashboard/library`. Pick a ROM and click Launch. The library survives both VM restarts and dashboard restarts. Select a different name to import another copy of an existing entry. Upload accepts files of up to 4 MiB + 512 bytes with a plain filename. The guest core checks format and mapper support before an import or insertion is committed. Invalid names, directories, symlinks and out-of-library paths are excluded. Core errors encountered during emulation appear in the log.
- **Input** uses the keys listed below once the main viewport has focus. Connect a browser-standard gamepad, press a button to expose it to the browser, and keep the dashboard tab active. The browser's standard layout places the DUALSHOCK 4 Cross button at South. The on-screen pad works with pointer input. The device and button display follows forwarded input, including release when focus is lost or the controller disconnects. The guest releases input after a missed heartbeat.
- **SDL GameController mapping** accepts a mapping line in `GUID,name,a:b1,...` form for raw browser button and axis indexes. For example, `030000004c050000c405000000010000,PS4 Controller,a:b1,b:b2,dpup:-a1,` maps button 1 to South, button 2 to East, and negative axis 1 to Up. Check actual indexes on the host, since SDL and the browser can enumerate devices differently. The mapping applies to the first exposed raw pad. Browser Gamepad does not expose native SDL hats and the parser reports unsupported bindings. Use browser-standard mode for a pad that Chrome has already mapped.
- **Video** offers fit, integer and native scaling. Fullscreen focuses the viewport. The displayed width for SFC hires uses the same picture aspect policy as the SDL frontend. **Audio** enables browser playback with a click and provides volume and mute. The local dashboard starts muted. The phone receiver has its own audio control.
- **Logs** records timestamped VM, cartridge, game, controller and sharing events. Clear empties the view. VM serial output and guest console stderr are stored in `.dev/dashboard/qemu.log` and `.dev/dashboard/guest.log`.

If boot or shutdown fails, check the status and event log first. An occupied SSH port leaves the existing VM alone. If a managed VM is still running after a console connection failure, **Boot VM** retries the console connection, and **Restart VM** requests a clean restart. The dashboard requests a clean poweroff when it exits. If a forced host termination leaves QEMU running, use `scripts/vm ssh 'sudo poweroff'` with its configured port before relaunching the dashboard. Keep the disk and overlay in place if you want to retain guest files.

## Browser and LAN streaming

With the VM running, click **Start stream**. The embedded phone preview immediately opens the real receiver. Use the preview's Connect/Disconnect button to exercise the receiver lifecycle, or copy the viewer URL from **Streaming**. Click **Enable audio** inside each receiver if you want to hear it. **Stop stream** disconnects viewers, closes the LAN listener, and invalidates the viewing URL. The main dashboard viewport has its own private feed.

The host forwards SSH to the guest through QEMU's existing `127.0.0.1:2222` mapping (or `--ssh-port`). SSH carries framed control, metrics, raw RGBA framebuffer bytes and signed 16-bit PCM from the Rust console. The Python host compresses each video frame with DEFLATE and sends the lossless pixels and PCM in a length-prefixed HTTP response. The browser decodes frames with DecompressionStream, draws to a canvas, and schedules PCM through Web Audio. Independent frames and a latest-frame queue allow receivers to skip old frames when writes lag. Web Audio limits how far ahead it queues samples. This transport needs only the host and browser on a local connection. TCP can add delay on a congested network, and complex video uses more bandwidth than a dedicated inter-frame codec.

Both the dashboard and its default receiver are bound to loopback. For a second device on a trusted LAN, enter the host's private IPv4 address (for example, from `ipconfig getifaddr en0`) and an unused port in **Streaming**, then choose **Enable LAN**. The optional listener binds only that IPv4 address and serves the read-only receiver. Share its URL, including the fragment with the viewing capability. Requests to the media feed require that capability. The LAN server exposes no upload, VM, game or controller controls. Local administration requires a same-origin request and a separate dashboard token. LAN HTTP is plaintext and the link grants access to gameplay video and audio. Disable LAN or stop the stream once finished. There is no relay or internet service involved in playback.

The monitor shows guest CPU from deltas of aggregate `/proc/stat` counters and RAM used from `MemTotal - MemAvailable`. Guest FPS counts actual frames received from the console over a rolling two-second window. Audio peak is derived from guest samples before browser gain. Sharing throughput is the aggregate number of bytes written to the viewers in the last two seconds, including the phone preview. Each receiver also reports its own decoded FPS and received bytes per second. These sources do not measure end-to-end latency or Raspberry Pi performance. Unavailable guest and receiver values are labeled accordingly.

## Boot and play with the SDL picker

The validated host is Apple Silicon macOS with Homebrew QEMU, the bundled AArch64 UEFI firmware, and `mkisofs` from `cdrtools`. The scripts also use Bash, curl, shasum, tar, and OpenSSH. Allow internet access for the image, Debian packages, Rust toolchain, and Cargo dependencies, and allow several GiB for the VM and build.

From the repository root, start QEMU in one terminal.

```sh
brew install qemu cdrtools
scripts/vm setup
scripts/vm boot
```

Setup verifies the SHA-512 of the dated Debian 12 AArch64 generic cloud image, creates a local copy-on-write disk, and seeds a key-only SSH account. The disk and keys live under `.dev/vm`. Boot uses HVF on Apple Silicon with a Cocoa display and Core Audio. SSH is forwarded on host loopback port 2222. [Debian image and checksums](https://cloud.debian.org/images/cloud/bookworm/20261117-2665/)

Once the guest reaches its login prompt, provision and build it from a second host terminal.

```sh
scripts/vm provision
scripts/vm sync
scripts/vm ssh 'cd retro-console && scripts/guest toolchain && scripts/guest build'
scripts/vm ssh 'cd retro-console && scripts/guest fixtures'
scripts/vm ssh 'cd retro-console && scripts/guest play'
```

The build prints `aarch64`, the Rust version, and the AArch64 ELF executable details. `play` starts Xorg on the virtual GPU and runs the console as the guest user. In the QEMU window, click inside the console if needed to give it keyboard focus. Use Up and Down to choose a cartridge and Enter to play. In a game, Esc returns to the picker, and Esc in the picker exits the app.

| Keys | FC/NES pad | SFC/SNES pad |
| --- | --- | --- |
| Arrow keys | D-pad | D-pad |
| Z, X | A, B | B, A |
| A, S | | Y, X |
| Q, W | | L, R |
| Right Shift, Enter | Select, Start | Select, Start |

For your own ROMs, copy a directory into the guest and pass the guest path to `play`.

```sh
tar -C /path/to/roms -cf - . | scripts/vm ssh 'mkdir -p roms && tar -xf - -C roms'
scripts/vm ssh 'cd retro-console && scripts/guest play "$HOME/roms"'
```

Use `scripts/vm ssh 'sudo poweroff'` to shut down. Repeat `scripts/vm sync` and `scripts/guest build` after source changes. Reuse the verified base image and move `.dev/vm` aside before `setup` if you need a fresh disk and keys.

For serial-only builds and tests, start with `VM_DISPLAY=none VM_AUDIO=none scripts/vm boot`. To use a local VNC viewer on port 5907, start with `VM_DISPLAY=vnc=127.0.0.1:7 scripts/vm boot`. If port 2222 is occupied, set the same `SSH_PORT` for host VM commands in both terminals. Use `VM_ACCEL=tcg VM_CPU=cortex-a72` for hosts without ARM hardware acceleration. Other QEMU installations may require `VM_FIRMWARE` to point to their AArch64 UEFI firmware and `VM_DISPLAY` or `VM_AUDIO` to select installed backends.

## Run the acceptance checks

With the guest provisioned and sources synced, run the checks from the host.

```sh
scripts/vm ssh 'cd retro-console && scripts/guest build && scripts/guest check'
git diff --check
```

The guest scripts run `cargo build --release --workspace --locked`, `cargo fmt --all -- --check`, and `cargo test --workspace --locked -- --nocapture`. The additional frontend test needs X11 and SDL disk audio. Run it using the command below with the pinned Rust tools on PATH.

```sh
audio_log=$(mktemp)
xvfb-run -a env SDL_VIDEODRIVER=x11 SDL_AUDIODRIVER=disk SDL_DISKAUDIOFILE="$audio_log" \
  cargo test --locked frontend::tests::play_fixtures -- --ignored --nocapture
rm -f "$audio_log"
```

The core tests run 18 frames per cartridge and check every pixel of the idle, held, and released frames. The frontend test goes through the picker, sends SDL keyboard events, renders the actual frame to an X11 window, and checks the displayed colors and return to selection. Before launching the working cartridges it verifies that the picker displays malformed and missing ROM errors. The SDL disk playback stream must contain the FC fixture's non-silent PCM. The default workspace tests also check an unsupported extension and mapper.

The fixtures are original cartridge programs generated by [the fixture source](../tests/fixtures/mod.rs) under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). The repository contains their source and generator, with no commercial ROMs. For a manual check in the QEMU window, use the following sequence after generating the fixtures.

| Cartridge | At launch | Hold Z | Release Z |
| --- | --- | --- | --- |
| FC Controller | Blue | Green with a pulse tone | Blue and silent |
| SFC Controller | Red | Green | Red |

For the manual audio check, hold Z for two seconds to allow the guest playback buffer to start. After each fixture, press Esc and verify that the same cartridge is highlighted in the picker.

## Dashboard validation

[FC fixture running from the virtual cartridge](screenshots/dashboard-fc.png) · [SFC fixture running from the digital library](screenshots/dashboard-sfc.png). Both captures are 1440×900 Chrome screenshots with the live QEMU frame in the main viewport and the phone receiver.

### Repeat the browser check

Run on a disposable worktree with first-time setup complete, an empty dashboard library, and the fixture files in `.dev/fixtures`. The check uploads fixtures and briefly enables the viewing listener on the supplied private IPv4 address. Use a trusted local network. It also needs Node.js 22 or later for its WebSocket client and a separate Chrome profile for DevTools.

Start the dashboard and Chrome in separate terminals.

```sh
scripts/dashboard --no-browser --port 24224 --ssh-port 24225
```

```sh
mkdir -p .dev/validation
'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' \
  --headless --remote-debugging-port=24226 \
  --user-data-dir="$PWD/.dev/validation/chrome" \
  --disable-background-timer-throttling --disable-renderer-backgrounding \
  --disable-backgrounding-occluded-windows --no-first-run about:blank
```

Run the browser check from the repository root. If `en0` is inactive, substitute the private IPv4 address of the active interface. The screenshot destination below is an ignored directory.

```sh
node dashboard/check.mjs http://127.0.0.1:24224 http://127.0.0.1:24226 \
  .dev/fixtures .dev/validation/screenshots "$(ipconfig getifaddr en0)" 24227 24225
```

Run the Rust regression checks with the pinned Rust toolchain and SDL2 development libraries available on the host. Boot the dashboard VM again to sync and run the guest check.

```sh
cargo fmt --all -- --check
cargo test --workspace --locked
SSH_PORT=24225 scripts/vm sync
SSH_PORT=24225 scripts/vm ssh 'cd retro-console && scripts/guest build && scripts/guest check'
git diff --check
git rev-parse HEAD
```

### Observed results for Issue #5

Validated on Apple Silicon macOS 27.2.1 with QEMU 11.1.3, Python 3.13.13, Chrome 158.0.8127.38 and Node.js 26.12.1. The fresh Debian 12.15 guest reported `aarch64`. Its Rust 1.99.1 release build produced an AArch64 ELF executable.

| Check | Observed result |
| --- | --- |
| AC1 · VM and game lifecycle | An occupied SSH port produced a visible failure. Retrying after freeing the port booted QEMU and started the guest console. Game reset and stop completed. Dashboard VM restart preserved a file written inside the guest, and clean shutdown reached Off after QEMU exited. |
| AC2 · Dashboard and output | At 1440×900, both captures include the toolbar, navigation, gameplay, source controls, monitor, controller, phone preview and log. Canvas bounds matched the guest picture aspect. The tested game frames came from the fixture ROMs. |
| AC3 · Cartridge and library | Both original formats inserted, launched, and ejected. Eject cleared a running cartridge session. Browser uploads of both fixtures supplied working digital games and survived VM and dashboard process restarts. Malformed inputs, an unsupported mapper and extension, a traversal filename, and an upload above the limit were rejected. A later valid launch succeeded. |
| AC4 · Input and audio | Chrome keyboard input, deterministic standard gamepad events, and the raw SDL mapping path drove the emulator. The checks observed the expected FC blue → green → blue and SFC red → green → red pixel sequences, including release and disconnect. The FC pulse measured 2.0% RMS at 70% volume and 0.8% at 15% volume in sampled browser output. Mute reduced it to zero. A physical DUALSHOCK 4 was untested. |
| AC5 · Browser streaming | The iframe decoded the same stream as a second Chrome context on the host's private IPv4 listener. Both received the FC picture change and pulse. The LAN address refused connections before opt-in and after stop, and invalid tokens and administrative requests were refused. Both receivers disconnected and reconnected. One FC LAN receiver sample reported 61.8 fps and 171.4 KiB/s. |
| AC6 · Runtime and logs | The dashboard read numeric guest CPU and RAM, actual frames, guest audio activity and changing device and viewer states. Rejected ROM requests produced timestamped errors. Clearing the log, setting native scale and using fullscreen passed. |
| AC7 · Regression | Host formatting and locked workspace tests passed. The guest build and check passed, including its X11 picker and SDL disk audio test. The browser check and diff whitespace check passed. |

## Architecture and Raspberry Pi path

- [ROM provider](../src/rom.rs) lists cartridges and supplies a system ID and bytes. A future physical reader can implement `RomProvider` alongside the directory provider.
- [Emulator adapter](../src/emulator.rs) takes a ROM image and controller state and returns frames and audio. It uses the real `nes-core` iNES and `snes-core` cartridge APIs, with their Git revisions in [Cargo.toml](../Cargo.toml) and all Rust dependencies in `Cargo.lock`. The two upstream cores retain their existing format and mapper support. [nes-rust-neo revision](https://github.com/takahirox/nes-rust-neo/tree/83d0aa4c32910d0ba134dc229fcf7b4b3b11b3dc), [snes-rust revision](https://github.com/takahirox/snes-rust/tree/040a057c7ac7dd620d2f07e1bf455889802c44e7)
- [Dashboard guest mode](../src/dashboard.rs) runs in the same Rust product executable. It takes ROM images through the shared provider and steps the same emulator adapter. [The host bridge](../dashboard/runtime.py) manages QEMU and the virtual inputs, and [the browser receiver](../dashboard/media.js) presents product output. The cartridge slot and controllers are software devices.
- [SDL frontend](../src/frontend.rs) handles the picker, keyboard, RGBA presentation, and queued audio. It opens the NES stream as 48 kHz mono and the SNES stream as 32 kHz stereo. If audio cannot open, the session remains playable and reports the audio error.
- The VM scripts own provisioning and Xorg startup. The checked-in Rust toolchain selects 1.99.1, and the guest installer verifies the pinned rustup bootstrap before use. Debian packages come from the configured Bookworm repositories. [Toolchain pin](../rust-toolchain.toml)

QEMU `virt` provides generic virtual hardware. Its disk is for this VM, and Zero 2 W needs a separate board-specific SD image. The VM exercises functional behavior without qualifying Pi timing, performance, physical display and audio, GPIO/SPI, Bluetooth, or cartridge hardware. TCG may run below real time. Game saves, physical cartridge electronics, electrical and Pi GPU behavior, Pi HDMI/Wi-Fi AP/Bluetooth validation, production update and recovery, the enclosure and portable accessory all belong to separate hardware or product work. [QEMU virt platform](https://www.qemu.org/docs/master/system/arm/virt.html)

For deployment, start with a Raspberry Pi OS Lite 64-bit image for Zero 2 W. Install the AArch64 build dependencies and use the same locked Cargo release build against the image's SDL2 and libc. Package the resulting application and SDL2 runtime with a local video session such as the Xorg setup used here. A Pi-specific launcher can start the app with a ROM directory, while the emulator adapter and picker stay portable. Board boot and device validation belong to the Pi image follow-up. [Raspberry Pi OS images](https://www.raspberrypi.com/software/operating-systems/)
