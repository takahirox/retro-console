#!/usr/bin/python3
"""Restricted privileged operations for the console's service account."""

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG = Path("/etc/retro-console/platform.json")
PENDING = CONFIG.with_name("ap-pending.nmconnection")
PROFILE = Path("/etc/NetworkManager/system-connections/retro-console-ap.nmconnection")
AP_UUID = "ab943be2-9bc1-42bb-bcff-8bd8653f47e0"
ADDRESS = "192.168.77.1"
NM = "/usr/bin/nmcli"
SYSTEMCTL = "/usr/bin/systemctl"


def call(*args, check=True, timeout=27):
    result = subprocess.run(args, check=False, text=True, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise ValueError(result.stderr.strip() or f"{Path(args[0]).name} failed")
    return result


def profile_text(interface, ssid, password):
    if not isinstance(ssid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,30}[A-Za-z0-9_-]|[A-Za-z0-9]", ssid):
        raise ValueError("SSID must be 1–32 letters, digits, spaces, underscores or hyphens")
    if not isinstance(password, str) or not re.fullmatch(r"[A-Za-z0-9_!@%+=:.,-]{8,63}", password):
        raise ValueError("Use an 8–63 digit, letter or punctuation WPA2 passphrase")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,15}", interface):
        raise ValueError("Invalid AP interface")
    return f"""[connection]
id=retro-console-ap
uuid={AP_UUID}
type=wifi
interface-name={interface}
autoconnect=false

[wifi]
mode=ap
band=bg
channel=6
ssid={ssid}

[wifi-security]
key-mgmt=wpa-psk
proto=rsn;
psk={password}

[ipv4]
method=shared
address1={ADDRESS}/24

[ipv6]
method=disabled
"""


def ap_status(*, local=False):
    state = call(NM, "-t", "-g", "GENERAL.STATE,GENERAL.DBUS-PATH",
                 "connection", "show", AP_UUID, check=False)
    lifecycle, _, activation = state.stdout.strip().partition("\n")
    active = state.returncode == 0 and lifecycle == "activated"
    profile = call(NM, "-t", "-e", "no", "-g", "802-11-wireless.ssid", "connection", "show",
                   AP_UUID, check=False)
    ssid = profile.stdout.strip() if profile.returncode == 0 else None
    status = {"active": active, "ssid": ssid, "address": ADDRESS if active else None,
              "pending": PENDING.is_file(), "activation": activation if active else None}
    if local and active:
        secret = call(NM, "--show-secrets", "-t", "-e", "no", "-g",
                      "802-11-wireless-security.psk", "connection", "show", AP_UUID, check=False)
        if secret.returncode == 0:
            status["password"] = secret.stdout.strip()
    return status


def write_profile(path, contents):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
        try:
            file.write(contents)
            file.flush()
            os.fsync(file.fileno())
            os.replace(file.name, path)
        finally:
            Path(file.name).unlink(missing_ok=True)


def ap_action(action, config, payload):
    interface = config.get("ap")
    if not interface:
        raise ValueError("AP interface is disabled")
    if action == "ap-local-status":
        return ap_status(local=True)
    if action == "ap-local":
        if not PROFILE.is_file():
            ap_action("ap-configure", config, {"ssid": "Retro Console", "password": secrets.token_hex(8)})
        return ap_action("ap-stop" if ap_status()["active"] else "ap-start", config, {})
    if action == "ap-configure":
        contents = profile_text(interface, payload.get("ssid"), payload.get("password"))
        if ap_status()["active"]:
            write_profile(PENDING, contents)
        else:
            write_profile(PROFILE, contents)
            call(NM, "connection", "load", str(PROFILE))
            PENDING.unlink(missing_ok=True)
    elif action == "ap-start":
        state = ap_status()
        if state["active"]:
            return state
        if state["pending"]:
            write_profile(PROFILE, PENDING.read_text())
        if not PROFILE.is_file():
            raise ValueError("Configure the access point first")
        call(NM, "connection", "load", str(PROFILE))
        call(NM, "--wait", "20", "connection", "up", "uuid", AP_UUID, "ifname", interface)
        PENDING.unlink(missing_ok=True)
    elif action == "ap-stop" and ap_status()["active"]:
        call(NM, "--wait", "10", "connection", "down", "uuid", AP_UUID)
    return ap_status()


def main():
    action, = sys.argv[1:]
    if action in ("ap-start", "ap-stop", "ap-status", "ap-configure", "ap-local", "ap-local-status"):
        config = json.loads(CONFIG.read_text())
        result = ap_action(action, config, json.loads(sys.stdin.read(4096)))
    elif action in ("shutdown", "reboot", "update"):
        command = {"shutdown": ("poweroff",), "reboot": ("reboot",),
                   "update": ("start", "retro-update.service")}[action]
        call(SYSTEMCTL, "--no-block", *command)
        result = {"accepted": True}
    else:
        raise ValueError("Operation is unavailable")
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
