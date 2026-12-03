# Virtual console and Raspberry Pi deployment

## First-time QEMU setup

On Apple Silicon macOS, install QEMU, cdrtools and Python 3.11 or newer. Use a current browser with WebSockets, Canvas, Web Audio and the Fullscreen API. From the repository root:

```sh
brew install qemu cdrtools python
scripts/vm setup
scripts/dashboard setup
scripts/dashboard
```

Open the loopback dashboard at `http://127.0.0.1:8787` if it does not open automatically. Click **Boot VM**. The Virtual TV starts displaying QEMU during boot. On a new disk, use a second terminal once to provision the guest and install the product:

```sh
scripts/vm provision
scripts/vm sync
scripts/vm install
scripts/vm ssh 'cd retro-console && scripts/guest fixtures'
```

Setup downloads the pinned Debian image, guest tools and host browser dependencies. The installation enables `retro-display.service`, `retro-console.service` and the QEMU-only `retro-virtual.service`. Once installed, the guest boots straight to the SDL launcher. The virtual TV, local play and device testing work offline. The product and SSH port forwards bind to loopback. Set `SSH_PORT` and `PRODUCT_PORT` consistently across terminals if their defaults (2222 and 8080) are occupied. Set `scripts/dashboard --port PORT` for a dashboard port conflict.

On AArch64 Linux, use QEMU and `genisoimage` or a compatible `mkisofs`, and set `VM_FIRMWARE` to an AArch64 UEFI firmware path if it is outside QEMU's lookup path. Linux defaults to KVM and GTK for native CLI operation. Use `VM_ACCEL=tcg VM_CPU=cortex-a72` where hardware acceleration is unavailable.

## Operate the browser dashboard

![Virtual TV playing the FC fixture alongside guest and device controls](screenshots/dashboard-live-fc.png)

1. Click the **Virtual TV** or **Focus keyboard** to send keyboard and pointer events to the guest. Use the launcher and Settings keys below. Click the F1–F12 buttons to send keys that macOS or the browser intercepts. Clicking elsewhere releases the TV keyboard. **Fullscreen** enlarges the guest framebuffer while retaining its aspect ratio and the function-key row.
2. In **Guest management**, enter the management token shown by F1 in the TV. Import a fixture or use the product's library, controller and sharing controls. To display guest metrics on the dashboard, enter the same token in **Observe**. The management panel and the dashboard's observation form each hold their token in page memory.
3. Use **Virtual controller** to attach a Bluetooth test device, then discover and pair it in guest Settings (F2, F3) or Guest management. Use the pad or browser gamepad to send uinput events through the virtual controller. You can also focus the pad and use its keyboard bindings. The TV keyboard uses the QEMU virtual USB keyboard.
4. Insert a fixture in **Virtual cartridge reader**, read it with F7 in local Settings or **Read cartridge** in Guest management, and test faults with the reader selector. **Refresh** in **Guest journal** reads the actual service journal. For updates, prepare the FAT image as described below, then use **Attach image**, F8 in Settings, and **Detach**. The default image is `.dev/update.img`. Set a different host path with `scripts/dashboard --update-image PATH`.
5. Use **Power button** for orderly guest shutdown. **Boot VM** starts the same disk and the TV reconnects. Closing the page or dashboard process leaves the VM running. Restart `scripts/dashboard` with the same VM configuration and reload the page to restore the display. If another dashboard page has the TV open, close it or wait for its connection to time out, then use **Reconnect**.

### Browser game audio and phone viewer

![Embedded guest phone receiver playing an FC fixture](screenshots/dashboard-phone.png)

In Guest management, enable sharing and click **Open viewer**, or enter a viewing token in **Phone viewer & audio**. The receiver opens in the dashboard. Click **Enable audio** once to start Web Audio and use **Mute** to silence it. The receiver keeps playing when you return to Virtual TV. Keep other phone receivers muted if you are listening through the dashboard. For the virtual TV alone, leave sharing and the Wi-Fi AP off.

Browser audio is the emulator PCM from the guest's phone stream. It requires the guest service, product sharing and a connected viewer, and can skip samples if frames are dropped. The dashboard boot profile gives the guest its normal virtual HDA device and routes host HDA playback to QEMU's silent backend. To hear the guest's local SDL/ALSA path through QEMU host audio, shut down gracefully and use `VM_DISPLAY=cocoa scripts/vm boot` on macOS. Use the guest frontend regression in `scripts/guest check` to verify the local SDL audio path independently of browser sharing. The native CLI also supports `VM_DISPLAY=none` with `scripts/qmp key` and `scripts/qmp screen` for headless checks.

### Connection and recovery

- **Browser display unavailable** means the current VM does not advertise the dashboard's private VNC endpoint. Continue using its existing display or shut it down with **Power button** (or `scripts/qmp power`) and click **Boot VM** when QEMU is off. This reuses the same disk. The dashboard keeps an already-running VM in place.
- **Boot failed** shows the end of `.dev/vm/dashboard-vm.log`. Correct any occupied SSH or product port before retrying. Use the port values of the running VM when restarting the dashboard.
- If a guest panel opens before HTTP is ready, use its **Reload** button after the launcher and guest service start. Use the current viewing token after stopping and restarting sharing.
- If the TV has focus and a browser shortcut intercepts a function key, click the corresponding TV button. Use **Reconnect** after a display transport failure. For a shortcut the host reserves, use the keyboard controls in the fullscreen toolbar.

## Use the product

- In the local launcher use Up/Down and Enter to pick a game. Z/X are the primary buttons and Q/W, A/S, Right Shift, Enter and arrows cover the rest. An SDL game controller can navigate the picker and play. F5 resets a running game and Esc stops it.
- F1 opens settings. F2 discovers Bluetooth HID devices. F3 pairs the next discovered unpaired controller, F4 disconnects and F5 reconnects. The management page can select a specific device. It shows BlueZ connection state and the native SDL device separately.
- F6 starts or stops the Wi-Fi AP. On first use, it generates a per-console WPA2 passphrase and displays it in local Settings when the network is active. Join the AP, browse to `http://192.168.77.1:8080` and save the new network name and passphrase in the management page. The page confirms the save while the current connection stays up. In local Settings, press F6 to stop the AP, then F6 to start it with the saved credentials. Rejoin using the new name and passphrase shown locally. NetworkManager assigns addresses using its shared IPv4 mode. The offline test station uses no default route. A configured upstream network can be shared by NetworkManager.
- Use the management token shown in local settings to import and select `.nes` or `.sfc` files, stop or reset games, manage controllers and configure sharing. Uploads carry a single plain filename, are limited to 4 MiB + 512 bytes, are parsed by the appropriate core and are atomically added to the guest library. Duplicate names are rejected. F7 reads the reader slot through the cartridge protocol and launches the result.
- Sharing starts off. Enable it with F9 or the management page. Open the viewing link or enter the viewing token at `/watch`. The viewing token authorizes only media. Disable sharing to close streams and rotate the viewing token. Product tokens use HTTP on an operator-controlled local network. A token is visible to parties who can inspect traffic on that network. Use the console AP with a private WPA2 passphrase or the loopback QEMU forward. Avoid exposing the service on public networks.
- F8 checks the attached update volume. Press F10 twice in settings to reboot or F12 twice to shut down. Both operations use systemd and flush game saves before exit.

The SDL command-line workflow is available without product service setup. Run `scripts/guest play` inside a QEMU guest with its product display and console services stopped. It uses the directory picker and keyboard with the original CLI behavior.

## Architecture and fidelity

```mermaid
flowchart LR
    dashboard["Host dashboard and CLI"] -->|boot, power button and USB| qemu["QEMU virt"]
    dashboard <-->|noVNC via loopback WebSocket and Unix VNC socket| qemu
    dashboard <-->|isolated loopback preview| web
    dashboard -->|test peripheral control| virtual["Guest BlueZ double, uinput and virtual MCU"]
    browser["Phone or PC browser"] -->|LAN or loopback port forward| web["Guest HTTP and DEFLATE / PCM encoder"]
    web <-->|local command and frame pipes| console["Rust console and shared FC / SFC cores"]
    console -->|SDL video and ALSA audio| display["Linux display and audio"]
    console <--> storage["Guest ROMs and battery RAM"]
    console <-->|SDL native input| input["Linux input devices"]
    web <-->|D-Bus and NetworkManager| network["BlueZ and Linux AP control"]
    web <-->|cartridge framing| reader["spidev or simulated MCU"]
    usb["FAT removable medium"] --> updater["Signed update and systemd recovery"]
    updater --> web
    updater --> console
    virtual --> input
    virtual --> network
    virtual --> reader
```

`retro-console.service` runs Python and the Rust console as the dedicated `retro-console` user. SDL owns the window, game loop, controller events and local audio. The service reads bounded IPC frames from that same SDL process, compresses video on demand and fans out a latest-frame buffer. The platform config lives under `/etc/retro-console`. Root-owned display and update helpers run as systemd units. The sudo allowlist exposes fixed platform operations with validated arguments.

| Feature | Production code exercised in QEMU | Virtual boundary | Physical-board checks |
| --- | --- | --- | --- |
| Launcher, gameplay and local audio | systemd startup, shared Rust SDL launcher/cores, SDL audio queue and ALSA | QEMU virtio GPU, QEMU USB keyboard and HDA, SDL disk capture in the frontend regression | KMS/HDMI display modes, HDMI audio and board performance |
| ROMs and browser sharing | Guest validation, persistent library, capability checks, encoder and Chromium receiver | Slirp loopback forwarding and isolated WLAN client | LAN throughput, thermal and memory limits with real games |
| Controller | BlueZ adapter/device/agent D-Bus calls, native SDL Linux input and detach cleanup | QEMU-only private D-Bus test double plus actual kernel uinput, without virtual HCI | BlueZ daemon/HID pairing, real controller link budgets and reconnect |
| Wi-Fi | Product-generated NetworkManager AP profile, guest WPA2 association, dnsmasq leases and HTTP path | Guest `mac80211_hwsim` radios and a separate station network namespace | Country/channel settings, firmware, client compatibility and RF/coexistence |
| Cartridge | Shared serialized reader, bounds, CRCs, progress and errors, Rust emulator load | QEMU-only simulated MCU serving original fixtures | spidev transfer timing, MCU firmware, physical FC/SFC cartridge buses and electrical validation |
| Saves, update and power | Content-addressed atomic FC battery RAM, signed application release install and rollback, systemd power control | Guest ext4, QEMU USB FAT block device and virtual power | Removable-media behavior, SD durability and power interruption on the physical board |
| Pi deployment | Same locked AArch64 executable and application source, enabled services and Pi settings | Offline partition, boot, ELF and dependency inspection | Actual Zero 2 W/WH boot and hardware qualification |
| Dashboard | QEMU display and USB input, QMP, product UI and guest journal | Loopback noVNC bridge, isolated guest web panels and developer SSH | None for the dashboard |

The stream carries big-endian 32-bit packet lengths. Each frame includes width, height, audio rate/channels, peak, zlib-compressed RGBA size and data, then interleaved little-endian signed 16-bit PCM. A zero-length packet keeps an idle connection open. The browser uses `DecompressionStream`, Canvas and Web Audio. It reconnects after a game transition. The encoder runs only with sharing enabled and a receiver connected, and slow receivers skip stale frames. This keeps local output independent and preserves the existing receiver. At high visual complexity, full RGBA with per-frame DEFLATE can use much more bandwidth than an inter-frame codec and may drop video and its associated audio. H.264 would reduce network load while requiring a codec pipeline and device-specific hardware or a software CPU budget. See the measured fixture sample in [validation results](validation-issue-7.md).

### Host dashboard boundaries and dependencies

Dashboard boot selects `-display none -vnc unix:.dev/vm/browser/display.sock,connections=1`. The Unix socket lives in a worktree directory with owner-only access. The bridge binds to an ephemeral IPv4 loopback port and requires the dashboard's exact HTTP origin, target host and per-process session token. It admits one TV connection, bounds handshake and message resources and closes the Unix connection on browser or server disconnect. QEMU releases its held VNC keys on disconnect. noVNC is patched to release keys on canvas blur as well as window blur.

The two guest panels use another ephemeral loopback HTTP origin. The host forwards a fixed set of paths to the product port, preserves the guest's token checks, and permits framing of just the proxied management and viewer documents by the dashboard origin. The guest listens as before. Its direct production frames are still disallowed. The embedded management links route to the dashboard's single phone receiver. The viewer receives no dashboard credentials.

`scripts/dashboard setup` verifies and extracts [noVNC 1.6.0](https://github.com/novnc/noVNC/tree/v1.6.0) (MPL 2.0 core and bundled pako under MIT), applies the local focus patch, and installs [websockets 15.0.1](https://github.com/python-websockets/websockets/tree/15.0.1) (BSD-3-Clause) into an isolated Python environment under `.dev/dashboard`. These dependencies are host-only. The Pi installation still uses the existing guest web assets and standalone services.

## Test with and without the dashboard

Without the dashboard, use the native QEMU display or QMP and pass device commands over the development SSH connection. This controls the QEMU-only hardware double. The guest launcher, management page and viewer continue to operate when SSH disconnects.

```sh
printf '%s\n' '{"action":"attach"}' | scripts/vm device
printf '%s\n' '{"action":"pair-failure","enabled":true}' | scripts/vm device
printf '%s\n' '{"action":"pair-failure","enabled":false}' | scripts/vm device
printf '%s\n' '{"action":"buttons","pressed":["South"]}' | scripts/vm device
printf '%s\n' '{"action":"drop"}' | scripts/vm device
{ printf '%s\n' '{"action":"insert","kind":"nes"}'; cat '.dev/roms/FC Controller.nes'; } | scripts/vm device
printf '%s\n' '{"action":"reader-fault","fault":"timeout"}' | scripts/vm device
printf '%s\n' '{"action":"reader-fault","fault":""}' | scripts/vm device
printf '%s\n' '{"action":"eject"}' | scripts/vm device
scripts/qmp key f1
scripts/qmp screen .dev/product-display.png
```

Run the same cases with the dashboard's attach, insert, fault and pad controls. Reproduce the embedded TV and browser checks using [Issue #9 validation](validation-issue-9.md). The [Issue #7 results](validation-issue-7.md) cover the original AP, cartridge protocol and product power checks. The included fixtures are original CC0 diagnostics. FC and SFC controller fixtures change their colors on input, FC also produces a pulse, FC Motion moves a sprite, and FC Battery increments cartridge PRG RAM on entry.

![Actual QEMU SDL output](screenshots/product-local-fc.png)

![Guest-hosted viewer decoding the same game](screenshots/product-viewer-fc.png)

## Persistent data and offline updates

The guest maintains `/var/lib/retro-console/roms` and `/var/lib/retro-console/saves`, separate from the root-owned `/opt/retro-console/releases` application directory. FC cartridge battery RAM uses a save keyed by the SHA-256 ROM content and console type. The console persists changed RAM during play and flushes before reset, stop and orderly shutdown. The pinned SFC core does not expose an SRAM export API.

Provision the Ed25519 **public** key as root at `/etc/retro-console/update-public.pem`. Keep its private key on an offline signing machine. The updater requires a signed manifest with a monotonically increasing sequence, a display version, the `retro-console-aarch64-linux-v1` compatibility identifier and SHA-256 digests for a fixed payload allowlist. The payload is the release executable, Python application and web assets.

```sh
# On the offline signer with a staged copy of the installed release
python3 deploy/update.py bundle ./application ./signed-update ./signing-private.pem 0.2.0 1
# On Linux, create a FAT medium that can be attached to QEMU or copied to USB
sudo scripts/update-disk ./signed-update .dev/update.img
# On the QEMU host
scripts/qmp attach-update .dev/update.img
# Use F1 then F8 on the product display
scripts/qmp detach-update
```

For USB, copy the signed directory contents to the root of a FAT volume named `RETROUPDATE`. The console mounts it read-only. After complete verification and file synchronization, the updater journals the previous release, atomically switches the active symlink and starts the service. The updater commits the release after the same systemd invocation answers a loopback HTTP health check with the expected release identity. If startup or the health check fails, the updater restores the previous release. The boot recovery service uses the same journal after interrupted activation. Removing the medium before the data is verified prevents activation. Successful updates leave game data in place. The mechanism updates the application and web/device logic contained in the application release. Kernel, bootloader, Python runtime, low-level helper and systemd unit changes require separate deployment.

## Raspberry Pi Zero 2 W/WH SD image

Start from a fresh AArch64 Debian Linux builder, such as the Debian 12 QEMU guest from `scripts/vm setup` and `scripts/vm boot`. Allow at least 8 GiB of free disk space before building and use an account with sudo access for package installation, loop devices, filesystem mounts and a native chroot. Copy or clone the repository and run the commands below from its root. Internet access is required for the Rust toolchain, Cargo dependencies, the pinned image and the signed OS package repositories. The script verifies the official Raspberry Pi OS Lite 64-bit Trixie image from 1 December 2026 and records the base image digest, engine digest and resolved package versions. Pass the same built executable to `scripts/install-product qemu` when installing the QEMU profile. [Official images and Zero 2 W support](https://www.raspberrypi.com/software/operating-systems/)

```sh
sudo apt-get update
sudo apt-get install --no-install-recommends \
  build-essential pkg-config libsdl2-dev file ca-certificates curl git \
  binutils dosfstools e2fsprogs mount parted systemd udev util-linux xz-utils
export PATH="$HOME/.cargo/bin:$PATH"
scripts/guest toolchain
scripts/guest build
scripts/pi-image fetch
sudo scripts/pi-image build .dev/pi/2026-12-01-raspios-trixie-arm64-lite.img.xz .dev/pi/retro-console-zero-2.img
sudo scripts/pi-image verify .dev/pi/retro-console-zero-2.img
(cd .dev/pi && sha256sum -c retro-console-zero-2.img.sha256)
```

The build gives the calling builder account ownership of the image and checksum when run through sudo. Run the checksum command as that account and use Raspberry Pi Imager's custom-image workflow to write the verified SD image. Set up a local administrator with the OS provisioning flow, keep SSH opt-in, set the WLAN regulatory country for the device's location and provision the update public key. The image starts the product services at boot and selects BlueZ, `wlan0`, VC4 KMS HDMI, ALSA and `/dev/spidev0.0`. The SD image contains no deployment Bluetooth pairing, local AP password or signing private key. On first use, press F1 then F6 with a local keyboard to bring up the AP and obtain the passphrase and management token.

The verifier inspects the FAT boot and ext4 root partitions, Zero 2 W DTB and firmware, boot config and root PARTUUID, AArch64 engine and linked libraries, service enablement and Pi profile. Physical boot and HDMI, RF, cartridge wiring/MCU and real-board frame rate are separate hardware follow-ups. The Debian QEMU `virt` disk under `.dev/vm` is for QEMU.
