# Issue #7 validation

The test machine ran QEMU 11.1.3 with HVF on Apple Silicon. The clean Debian 12 guest used AArch64 Linux 6.1.0-56, four virtual CPUs and 3 GiB RAM. Headless Chromium 158 ran separate browser contexts for management and viewing. The GitWeave result identifies the validated implementation commit. [Issue #7](https://github.com/takahirox/retro-console/issues/7)

## Reproduce the checks

Start and install a clean guest as described in the [virtual console guide](virtual-console.md#first-time-qemu-setup). The commands below use the example nondefault ports from the validation run. Run application and power tests serially against a disposable VM. The test suite imports fixtures, changes guest network configuration and credentials, installs signed test releases and powers off the guest.

```sh
export SSH_PORT=26227 PRODUCT_PORT=28080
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

Leave the dashboard closed for the first command. It drives the local keyboard over QMP and uses short-lived SSH calls for virtual devices. The separate guest AP check uses real virtual wireless devices, `wpa_supplicant` and `udhcpc`. The browser check uses a new Chrome profile running with `--headless --remote-debugging-port=29223 --user-data-dir=<isolated-directory>`.

```sh
python3 tests/product_check.py http://127.0.0.1:28080 .dev/check/admin .dev/check/fixtures
scripts/vm ssh 'cd retro-console && sudo apt-get install -y udhcpc xdotool &&
  sudo scripts/check-ap .dev/admin ".dev/roms/FC Controller.nes"'
scripts/dashboard --port 28787 --no-browser
# In another terminal while Chromium and the dashboard are running
node dashboard/check.mjs http://127.0.0.1:28787 http://127.0.0.1:29223 \
  http://127.0.0.1:28080 .dev/check/admin .dev/check/fixtures docs/screenshots
```

For the update and power check, install `dosfstools` in the guest. Create the images and copy them to the host through SSH. The test private key is generated inside the guest and removed after signing.

```sh
scripts/vm ssh 'cd retro-console && sudo bash tests/update_media.sh .dev/check-update'
mkdir -p .dev/check/media
scripts/vm ssh 'cd retro-console && tar -czf - -C .dev/check-update .' |
  tar -xzf - -C .dev/check/media
python3 tests/update_check.py http://127.0.0.1:28080 .dev/check/admin \
  .dev/check/fixtures .dev/check/media
```

## Observations

| Criterion | Method and observed result |
| --- | --- |
| AC1 | Cold boot from the pinned Debian image and enable the production units. Boot the installed VM with the dashboard closed. QMP USB keyboard selected FC/SFC in the local launcher, changed rendered frames, reset and stopped both games. The guest-only service restarted independently. `ps -eo user,pid,ppid,args` showed the dedicated user running Python under PID 1 and the product engine under Python. `sudo ss -ltnp` showed guest Python listening on port 8080. The Xvfb/disk audio test captured 79,872 bytes of FC SDL output, peak 0.1399. |
| AC2 | Chromium uploaded and launched both ROM formats and decoded blue/green FC and red/green SFC frames, plus nonzero FC Web Audio. The independent packet check confirmed library persistence across guest reboot and rejected a wrong token, viewer management, traversal, duplicate and malformed ROMs, and over-limit Content-Length. Sharing stop/reconnect and local output passed. FC Motion measured 60.0 FPS and 170.0 KiB/s in both four-second samples, with 210–211 distinct frames, 13.2–20.6% aggregate guest CPU and 284–287 MiB of 2,980 MiB guest memory. This is a small moving-sprite fixture. More complex games can consume substantially more bandwidth and local ALSA reported underruns under concurrent guest build load. |
| AC3 | Product issued real D-Bus messages to the guest's private BlueZ test double. Logs reported discovery, injected pairing rejection, successful pair and uinput connection. Native SDL input changed FC and SFC frames on press and release. Forced link drop removed the native device and cleared the held button, and reconnect restored input. The Debian guest kernel had no `hci_vhci` module or `/dev/vhci` for the packaged `btvirt`. Pairing used the D-Bus double, with physical Bluetooth/RF deferred. |
| AC4 | The product built the actual WPA2 NetworkManager profile. Starting with Wi-Fi disabled failed and retry activated `wlan0` in AP mode. A separate namespace joined with `wlan1` over `mac80211_hwsim` on channel 6, authenticated with WPA2 and obtained `192.168.77.186/24` from the guest's DHCP service. It had no default route. The namespace client rejected unauthorized requests and imported a ROM over the AP. It decoded FC frames and PCM from `192.168.77.1:8080`. AP and sharing stop preserved the local game. Chromium separately exercised the guest endpoints through the QEMU Ethernet/loopback forward. The station's rfkill query emitted a namespace warning while association and traffic still passed. |
| AC5 | Four protocol/AP profile checks passed. The full product QEMU test read and launched both original images over serialized messages. Empty/ejected, unsupported, reply CRC, image CRC, timeout and mid-read removal returned specific errors. A subsequent valid insertion launched successfully. The spidev adapter and MCU transfer assumptions are in the [protocol guide](cartridge-protocol.md#from-simulated-mcu-to-spi). |
| AC6 | The FC battery counter advanced from 0 to 3 across local reset and product reboot. QEMU USB FAT installation activated signed version 0.2.0. Bad signature, incompatible bundle and missing medium were rejected. A signed app that failed startup rolled back. Killing the updater after activating a staged trial left a durable journal, and a subsequent guest reboot recovered the previous release. ROMs and battery data survived each case. The local launcher requested systemd poweroff and QEMU exited. |
| AC7 | `scripts/pi-image build` and `scripts/pi-image verify` passed inside the AArch64 Linux builder using the official 2026-12-01 Trixie Lite base. The build used the same locked engine as QEMU (ELF build ID `8e738ce04e1aa20deb25939fc0045cbfa41318a3`). The read-only inspection found a 512 MiB FAT boot partition and a 4.4 GiB ext4 root, Zero 2 W DTB/firmware, matching root PARTUUID, AArch64 executable with resolved shared libraries, enabled product/display units, NetworkManager/BlueZ profile and spidev policy. The output SHA-256 is `73ac64e1aa31fe07de5d50308b0b7c209cf10a7cdfe5c725dc3169e4e4d13dd0`. The generated image and checksum were copied into the worktree under `.dev/pi/release/` and the copy matched the checksum. Physical boot is outstanding hardware verification. |
| AC8 | The dashboard browser check observed guest metrics, attached and dropped the virtual controller, produced native game input from the dashboard pad, injected pairing and reader CRC errors, displayed the resulting state and journal, restarted the guest service with library preservation, and booted and powered down QEMU through its dashboard controls. Chromium occasionally received a reset while loading scripts through QEMU forwarding and recovered on reload. The [guide](virtual-console.md) includes the architecture, fidelity matrix and screenshots. |

## Regression commands

- `cargo fmt --all -- --check` and `cargo test --workspace --locked` passed. The guest ran the same checks via `scripts/guest check`, including the isolated Xvfb SDL audio/display regression.
- `scripts/guest build` produced an AArch64 ELF in the guest. `PYTHONPATH=product:deploy python3 tests/protocol_checks.py` passed.
- `python3 tests/product_check.py`, `scripts/check-ap`, `node dashboard/check.mjs` and `python3 tests/update_check.py` passed with the arguments above.
- `git diff --check` and the README and guide link checks passed.
