# Virtual console and Raspberry Pi deployment

## First-time QEMU setup

On Apple Silicon macOS, install QEMU and cdrtools, then run these commands from the repository root. QEMU uses local disk and binds the SSH and product port forwards to loopback.

```sh
brew install qemu cdrtools
scripts/vm setup
scripts/vm boot
```

In a second terminal, provision the guest and install the product. Provisioning needs Internet access for the pinned base image, Cargo dependencies and Debian packages. Playing a game and sharing it on the local network are offline.

```sh
scripts/vm provision
scripts/vm sync
scripts/vm install
scripts/vm ssh 'cd retro-console && scripts/guest fixtures'
```

The installation enables `retro-display.service`, `retro-console.service` and the QEMU-only `retro-virtual.service`. Reboot the guest to test startup, or quit SSH and start using the running product. The QEMU display shows the launcher and the product web UI listens at `http://127.0.0.1:8080` on the Mac. Set `SSH_PORT` and `PRODUCT_PORT` consistently across terminals if the defaults conflict. Use `VM_DISPLAY=none` with `scripts/qmp key` and `scripts/qmp screen` for headless checks. The native display uses the QEMU graphics device and audio uses the QEMU HDA device. QEMU can run with TCG when hardware acceleration is unavailable.

On AArch64 Linux, the same scripts need QEMU, `genisoimage` or a compatible `mkisofs`, and an AArch64 UEFI firmware path in `VM_FIRMWARE` if it is outside QEMU's lookup path. On Linux the default accelerator and display are KVM and GTK. Override with `VM_ACCEL=tcg VM_CPU=cortex-a72 VM_DISPLAY=none` where needed.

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
    dashboard["Host dashboard and CLI"] -->|boot, power button, USB and display| qemu["QEMU virt"]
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
| Dashboard | QMP plus QEMU test controls, product status and guest journal | Host-only loopback page and developer SSH for test operations | None for the dashboard |

The stream carries big-endian 32-bit packet lengths. Each frame includes width, height, audio rate/channels, peak, zlib-compressed RGBA size and data, then interleaved little-endian signed 16-bit PCM. A zero-length packet keeps an idle connection open. The browser uses `DecompressionStream`, Canvas and Web Audio. It reconnects after a game transition. The encoder runs only with sharing enabled and a receiver connected, and slow receivers skip stale frames. This keeps local output independent and preserves the existing receiver. At high visual complexity, full RGBA with per-frame DEFLATE can use much more bandwidth than an inter-frame codec and may drop video and its associated audio. H.264 would reduce network load while requiring a codec pipeline and device-specific hardware or a software CPU budget. See the measured fixture sample in [validation results](validation-issue-7.md).

## Test with and without the dashboard

Start the optional host dashboard with `scripts/dashboard`. Boot or send the VM its power button, open the product UI or viewing page, attach a controller or fixture, inject a pairing or cartridge fault, and inspect actual guest state and journal. Its product token field grants observation of the guest's management state for this browser session. Closing the dashboard leaves the guest running. The browser gamepad and dashboard pad generate guest uinput events only after the product connects to the virtual controller.

![Dashboard observing a guest cartridge CRC error](screenshots/product-dashboard.png)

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

Run the same cases with the dashboard's attach, insert, fault and pad controls. Reproduce browser, AP, cartridge protocol and product-power checks using the commands in [validation results](validation-issue-7.md). The included fixtures are original CC0 diagnostics. FC and SFC controller fixtures change their colors on input, FC also produces a pulse, FC Motion moves a sprite, and FC Battery increments cartridge PRG RAM on entry.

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
