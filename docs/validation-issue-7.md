# Issue #7 validation

The test machine ran QEMU 11.1.3 with HVF on Apple Silicon. The clean Debian 12 guest used AArch64 Linux 6.1.0-56, four virtual CPUs and 3 GiB RAM. Headless Chrome 158 ran the host browser and dashboard checks. Headless Chromium 156 ran inside the guest's isolated Wi-Fi station. Each check used separate browser contexts for management and viewing. [Issue #7](https://github.com/takahirox/retro-console/issues/7)

The PR #8 follow-up tested implementation commit `76289928424a8aec5a490643ce8122c7b11129c0`. The AC4 and AC7 rows below record the new isolated Wi-Fi and clean-builder image runs. Host and guest Rust checks, protocol checks, `tests/product_check.py`, the dashboard browser check, local documentation links and `git diff --check` also passed for this follow-up. The signed-update and power results are from the earlier validation run.

## Reproduce the checks

Start and install a clean guest as described in the [virtual console guide](virtual-console.md#first-time-qemu-setup). The commands below use the example nondefault ports from the validation run. Run application and power tests serially against a disposable VM. The test suite imports fixtures, changes guest network configuration and credentials, installs signed test releases and powers off the guest.

```sh
export SSH_PORT=26229 PRODUCT_PORT=28082
# Host arguments for the "scripts/vm boot" terminal
export VM_DISPLAY=none
# Confirm guest build, format, tests and Xvfb/disk audio playback
scripts/vm ssh 'cd retro-console && scripts/guest build && scripts/guest check'
# Generate identical fixtures for host and guest clients
cargo run --locked --example make-fixtures -- .dev/check/fixtures
scripts/vm ssh 'cd retro-console && scripts/guest fixtures'
PYTHONPATH=product:deploy python3 tests/protocol_checks.py
```

For unattended checks, provision a **disposable** management token into the guest systemd environment. Store it in files with owner-only access. Production generates its own token.

```sh
mkdir -p .dev/check
(umask 077 && openssl rand -hex 24 > .dev/check/admin)
{ printf 'RETRO_ADMIN_TOKEN='; cat .dev/check/admin; } |
  scripts/vm ssh 'sudo install -m 600 /dev/stdin /etc/retro-console/service.env'
scripts/vm ssh 'sudo systemctl restart retro-console.service'
cat .dev/check/admin |
  scripts/vm ssh 'cd retro-console && umask 077 && cat > .dev/admin'
```

Leave the dashboard closed for the first command. It drives the local keyboard over QMP and uses short-lived SSH calls for virtual devices. The guest AP check joins over virtual wireless with `wpa_supplicant` and `udhcpc`. It starts its own Chromium in the station namespace and checks access, upload, Canvas frames and Web Audio there. It also submits a new SSID and passphrase from the management form over the original AP, cycles the AP with F6 in the local launcher, and joins again to verify the existing game still responds to local input. The host browser check uses a separate Chrome profile running with `--headless --remote-debugging-port=29229 --user-data-dir=<isolated-directory>`. The check stages fresh FC and SFC filenames and requires each browser upload to succeed before launch.

```sh
python3 tests/product_check.py http://127.0.0.1:28082 .dev/check/admin .dev/check/fixtures
scripts/vm ssh 'cd retro-console &&
  sudo apt-get install -y --no-install-recommends chromium nodejs node-ws udhcpc xdotool &&
  sudo scripts/check-ap .dev/admin ".dev/roms/FC Controller.nes"'
scripts/dashboard --port 28789 --no-browser
# In another terminal while Chromium and the dashboard are running
node dashboard/check.mjs http://127.0.0.1:28789 http://127.0.0.1:29229 \
  http://127.0.0.1:28082 .dev/check/admin .dev/check/fixtures .dev/check/screenshots
```

The dashboard check powers off the guest and boots it again. For the subsequent update and power check, install `dosfstools` in the guest. Create the images and copy them to the host through SSH. The test private key is generated inside the guest and removed after signing. The removal check pauses the installed updater after the first payload chunk, detaches USB through QMP and resumes the same read. Another signed candidate holds the product port open without serving HTTP, exercising rollback after systemd readiness.

```sh
scripts/vm ssh 'cd retro-console && sudo apt-get install -y dosfstools &&
  sudo bash tests/update_media.sh .dev/check-update'
mkdir -p .dev/check/media
scripts/vm ssh 'cd retro-console && tar -czf - -C .dev/check-update .' |
  tar -xzf - -C .dev/check/media
python3 tests/update_check.py http://127.0.0.1:28082 .dev/check/admin \
  .dev/check/fixtures .dev/check/media
```

## Observations

| Criterion | Method and observed result |
| --- | --- |
| AC1 | Cold boot from the pinned Debian image and enable the production units. Boot the installed VM with the dashboard closed. QMP USB keyboard selected FC/SFC in the local launcher, changed rendered frames, reset and stopped both games. The guest-only service restarted independently. `ps -eo user,pid,ppid,args` showed the dedicated user running Python under PID 1 and the product engine under Python. `sudo ss -ltnp` showed guest Python listening on port 8080. The Xvfb/disk audio test captured 79,872 bytes of FC SDL output, peak 0.1399. |
| AC2 | Both newly named FC and SFC ROMs were absent before the browser imported them and were present before launch. Chrome decoded blue/green FC and red/green SFC frames plus nonzero FC Web Audio. Both uploads persisted across the dashboard power cycle. The independent HTTP check rejected a wrong token, viewer management, traversal, duplicate and malformed ROMs, and over-limit Content-Length. Sharing stop/reconnect and local output passed. The four-second FC Motion sample measured 60.1 FPS, 170.2 KiB/s, 211 distinct frames, 11.8% aggregate guest CPU and 308 MiB of 2,980 MiB guest memory. This is a small moving-sprite fixture. More complex games can consume substantially more bandwidth and local ALSA reported underruns under concurrent guest build load. |
| AC3 | Product issued real D-Bus messages to the guest's private BlueZ test double. Logs reported discovery, injected pairing rejection, successful pair and uinput connection. Native SDL input changed FC and SFC frames on press and release. Forced link drop removed the native device and cleared the held button, and reconnect restored input. The Debian guest kernel had no `hci_vhci` module or `/dev/vhci` for the packaged `btvirt`. Pairing used the D-Bus double, with physical Bluetooth/RF deferred. |
| AC4 | The product built the WPA2 NetworkManager profile. Starting with Wi-Fi disabled failed and retry activated `wlan0` in AP mode. Chromium in an isolated `mac80211_hwsim` station namespace received 403 for unauthorized state, upload and configuration requests, imported an FC ROM and decoded changing Canvas frames and nonzero Web Audio. The same browser saved a new SSID and WPA2 passphrase over the active AP and received confirmation while still connected. Invalid input returned 400 and left the saved settings intact. The local launcher stopped and started the AP with F6. The station rejoined `Retro-Test-Renamed` using the new passphrase and received a fresh DHCP lease at `192.168.77.150/24`. Both associations used `wlan1` on channel 6 with no default route. After rejoining, the same game responded to native keyboard press and release with blue/green/blue frames and nonzero decoded audio, without a game launch. Stopping sharing and the AP preserved the local game. The station emitted an rfkill namespace warning during association. |
| AC5 | Four protocol/AP profile checks passed. The full product QEMU test read and launched both original images over serialized messages. Empty/ejected, unsupported, reply CRC, image CRC, timeout and mid-read removal returned specific errors. A subsequent valid insertion launched successfully. The spidev adapter and MCU transfer assumptions are in the [protocol guide](cartridge-protocol.md#from-simulated-mcu-to-spi). |
| AC6 | The FC battery counter advanced from 0 to 3 across local reset and product reboot. QMP detached the mounted USB FAT device after the updater read the first payload chunk. Installation failed with the active version, library and save preserved. Reattaching the same signed image activated version 0.2.0. Bad signature, incompatible bundle and missing medium were rejected. Both a signed app that failed startup and a signed app that reached systemd readiness with an occupied HTTP port rolled back. After the port failure, the previous release served management and viewer pages and streamed a decoded FC frame. Killing the updater after activating a staged trial left a durable journal. Guest reboot recovered 0.2.0 and cleared the journal. ROMs and battery data survived each case. The local launcher requested systemd poweroff and QEMU exited. |
| AC7 | The documented prerequisites, `scripts/guest toolchain`, `scripts/guest build`, and `scripts/pi-image {fetch,build,verify}` passed on a fresh Debian 12 AArch64 QEMU guest using the pinned 2026-12-01 Raspberry Pi OS Lite base. The 4.9 GiB image had a 512 MiB FAT boot partition (`589c204b-01`) and a 4.4 GiB ext4 root (`589c204b-02`). Offline verification found `kernel8.img`, the Zero 2 W DTB and boot firmware, a matching root PARTUUID, 64-bit mode, the VC4 KMS overlay and SPI settings, the AArch64 ELF with resolved libraries, enabled console and display units and the `wlan0`/spidev platform profile. Additional read-only checks confirmed NetworkManager and BlueZ were enabled and the Wi-Fi helper and web assets matched the validated source. The Pi executable matched the installed QEMU executable byte for byte (ELF build ID `8e738ce04e1aa20deb25939fc0045cbfa41318a3`). The SHA-256 for `retro-console-zero-2.img` is `d2d2f5891fd6a3d632784da90d51f23bbb793952540123ea03a224043de6c85a`. Physical boot is outstanding hardware verification. |
| AC8 | The dashboard browser check observed guest metrics, attached and dropped the virtual controller, produced native game input from the dashboard pad, injected pairing and reader CRC errors, displayed the resulting state and journal, and restarted the service with the library preserved. The dashboard power button changed the reported VM state to `QEMU off`. The boot button returned it to `QEMU running` and the guest product responded with the same library. The [guide](virtual-console.md) includes the architecture, fidelity matrix and screenshots. |

## Regression commands

- `cargo fmt --all -- --check` and `cargo test --workspace --locked` passed. The guest ran the same checks via `scripts/guest check`, including the isolated Xvfb SDL audio/display regression.
- `scripts/guest build` produced an AArch64 ELF in the guest. `PYTHONPATH=product:deploy python3 tests/protocol_checks.py` passed.
- `python3 tests/product_check.py`, `scripts/check-ap`, `node dashboard/check.mjs` and `python3 tests/update_check.py` passed with the arguments above.
- `git diff --check` and the README and guide link checks passed.
