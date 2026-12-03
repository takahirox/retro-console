# Issue #9 browser console validation

The validation host used Apple Silicon, macOS 27.2.1, QEMU 11.1.3 with HVF, Python 3.13.13, Node 26.12.1 and Chrome 158.0.8127.89. The guest used the pinned Debian 12 AArch64 image, Linux 6.1.0-56-arm64, four vCPUs, 3 GiB RAM and Rust 1.99.1. The dashboard loaded noVNC 1.6.0 and websockets 15.0.1. [Issue #9](https://github.com/takahirox/retro-console/issues/9)

## Reproduce

Use a disposable guest for the tests, which import fixtures, attach test devices and power-cycle the VM. Starting a new guest uses the following repository commands. Click **Boot VM** in the dashboard before running the provisioning commands in a second terminal.

```sh
export SSH_PORT=26229 PRODUCT_PORT=28082
scripts/vm setup
scripts/dashboard setup
scripts/dashboard --port 28789 --no-browser
```

```sh
export SSH_PORT=26229 PRODUCT_PORT=28082
scripts/vm provision
scripts/vm sync
scripts/vm install
scripts/vm ssh 'cd retro-console && scripts/guest fixtures'
mkdir -p .dev/check/fixtures .dev/check/screenshots
scripts/vm ssh 'cd retro-console && tar -cf - -C .dev/roms .' |
  tar -xf - -C .dev/check/fixtures
(umask 077 && openssl rand -hex 24 > .dev/check/admin)
{ printf 'RETRO_ADMIN_TOKEN='; cat .dev/check/admin; } |
  scripts/vm ssh 'sudo install -m 600 /dev/stdin /etc/retro-console/service.env'
scripts/vm ssh 'sudo systemctl restart retro-console.service'
```

The test token above is for the disposable guest. The browser tests use an isolated Chrome profile. Run the product and browser checks serially so they do not change the same game state or devices at the same time.

```sh
retro_toolchain=$(rustup which --toolchain 1.99.1 cargo)
export PATH="${retro_toolchain%/*}:$PATH"
PKG_CONFIG_PATH="$(brew --prefix sdl2)/lib/pkgconfig" cargo fmt --all -- --check
PKG_CONFIG_PATH="$(brew --prefix sdl2)/lib/pkgconfig" cargo test --workspace --locked
scripts/vm ssh 'cd retro-console && scripts/guest build && scripts/guest check'
PYTHONPATH=product:deploy python3 tests/protocol_checks.py
python3 tests/product_check.py http://127.0.0.1:28082 .dev/check/admin .dev/check/fixtures
.dev/dashboard/venv/bin/python dashboard/test_display.py
bash -n scripts/dashboard scripts/vm
git diff --check
```

Run Chrome in another terminal, then run the browser check against the same dashboard and disposable VM.

```sh
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless --remote-debugging-port=29229 \
  --user-data-dir="$PWD/.dev/check/chrome" --no-first-run --disable-features=Translate about:blank
```

```sh
node dashboard/check.mjs http://127.0.0.1:28789 http://127.0.0.1:29229 \
  http://127.0.0.1:28082 .dev/check/admin .dev/check/fixtures .dev/check/screenshots
```

Run the existing isolated Wi-Fi check separately in the disposable guest. This run used Debian Chromium 156.0.8078.114 and Node 18.20.4.

```sh
scripts/vm sync
scripts/vm ssh 'sudo apt-get install -y --no-install-recommends chromium nodejs node-ws udhcpc xdotool'
cat .dev/check/admin |
  scripts/vm ssh 'cd retro-console && umask 077 && cat > .dev/admin'
scripts/vm ssh 'cd retro-console && sudo scripts/check-ap .dev/admin ".dev/roms/FC Controller.nes"'
```

## Observed results

| Criterion | Procedure and result |
| --- | --- |
| AC1 · Browser boot | Clicked **Boot VM** in Chrome. The QEMU process used `-machine virt,accel=hvf -cpu host -device virtio-gpu-pci,xres=640,yres=480 -device qemu-xhci -device usb-kbd -device usb-tablet -audiodev none,id=audio -display none -vnc unix:.dev/vm/browser/display.sock,connections=1`. SSH and product forwards were `127.0.0.1:26229` and `127.0.0.1:28082`. Quartz reported zero on-screen QEMU windows. With the product and display units disabled for a repeat boot, the live TV showed the 640×480 Debian console while product HTTP was unavailable. The dashboard's service control then started the product and the SDL launcher appeared. Restored startup with `scripts/vm ssh 'sudo systemctl enable retro-console.service retro-display.service'`. The normal browser check verified the launcher with sharing off and the same WebSocket across a product restart. |
| AC2 · Actual console input | The same browser page imported the original ROM fixtures under temporary names, then selected both through the guest SDL picker via RFB keyboard events. FC displayed blue → green → blue and SFC red → green → red. The function row opened F1 Settings, performed F2 discovery and sent F5 reset. Esc returned to selection. While Z was held, focus moved to a dashboard control and, separately, the WebSocket was closed and reconnected. Both cases restored the FC released frame. |
| AC3 · Panels and peripherals | At 1440×900 the lifecycle, function keys, cartridge fault selector, controller and USB buttons were in view, with aspect ratio preserved in both normal and fullscreen TV. The dashboard paired the virtual controller through guest BlueZ, tested pairing failure and link drop, and drove an FC frame change via the separate uinput pad. The browser attached/ejected a cartridge, observed guest CRC and empty-slot errors, and read the CRC from the guest journal. The USB controls attached a 16 MiB FAT image labeled `RETROUPDATE` to guest `/dev/sda` and removed it, verified with `lsblk -nrpo NAME,TRAN,LABEL`. The guest management iframe imported both ROMs and the guest phone iframe decoded FC video. Stopping sharing closed the phone stream and preserved the TV. |
| AC4 · Browser and local audio | The phone receiver used Web Audio after a user gesture and reported 3.8% RMS while Z drove the original FC pulse with the Virtual TV panel selected. The guest reported one stream viewer. The receiver's Mute control worked. Browser audio comes from the guest sharing PCM. Independently, the guest Xvfb/SDL test captured 79,872 bytes of local FC PCM with peak 0.1399. |
| AC5 · Lifecycle and access | Dashboard poweroff and boot restored the TV and the same guest ROM library. After a dashboard process SIGTERM and restart, the VM kept the same PID and the new browser page reconnected. The CLI boot lock rejected a duplicate boot. A Cocoa VM reported that its browser endpoint was unavailable and the dashboard left it running. An occupied dashboard port gave an address-in-use error. A Python HTTP listener bound to the guest's configured product-forward port made QEMU fail with a specific forwarding error and left the disk available for the next boot. Loopback listener inspection and QMP `query-vnc` confirmed the developer ports and Unix VNC endpoint. Bridge tests rejected missing or guest-viewer credentials and requests from the wrong origin. The browser confirmed denied guest and dashboard management calls with viewer credentials and frame restrictions on the direct product origin. |
| AC6 · Regression | Host and guest format and locked tests passed. The guest produced an AArch64 ELF and passed the Xvfb test. Protocol, product/device, dashboard/browser and bridge checks passed. The isolated Wi-Fi station rejected unauthorized access, decoded video and audio, and rejoined the renamed WPA2 AP with the original game still running. `VM_DISPLAY=cocoa scripts/vm boot` selected CoreAudio and presented one native QEMU window. Ran `scripts/install-product pi "$root"` as root in an isolated AArch64 staging root. It installed the SDL executable, product Python modules and guest web assets, and enabled the Pi's console and display units. The staged release contained no host bridge, WebSocket package or noVNC assets. README and guide links resolved, and `git diff --check` passed. |

For the pre-HTTP check, disable the product and display units on the disposable guest without stopping the current session, power off and boot from the dashboard, and watch the TV before restoring product startup. When SSH is available, click **Restart guest service** to start the service for the current boot. Re-enable both units for subsequent boots.

```sh
scripts/vm ssh 'sudo systemctl disable retro-console.service retro-display.service'
# Power off and Boot VM in the dashboard. Check the framebuffer and the unavailable HTTP port.
# Once SSH is ready, click Restart guest service and return to the TV.
scripts/vm ssh 'sudo systemctl enable retro-console.service retro-display.service'
```

While the VM is running, the following commands report the product forward and the configured VNC endpoint. Compare the QEMU PID before and after restarting the dashboard.

```sh
scripts/qmp status
lsof -nP -iTCP:28082 -sTCP:LISTEN
PYTHONPATH=dashboard python3 - <<'PY'
from qmp import Monitor

with Monitor() as monitor:
    print(monitor.call("query-vnc"))
PY
```

## Browser captures

- [Virtual TV during guest boot](screenshots/dashboard-boot.png)
- [Guest SDL launcher on the Virtual TV](screenshots/dashboard-launcher.png)
- [FC fixture, virtual devices and guest state](screenshots/dashboard-live-fc.png)
- [SFC fixture on the Virtual TV](screenshots/dashboard-live-sfc.png)
- [Guest phone receiver in the dashboard](screenshots/dashboard-phone.png)
