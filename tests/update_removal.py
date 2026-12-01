"""Pause the installed updater after reading the first chunk of the USB payload."""

import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, "/usr/lib/retro-console")
import update

fdopen = os.fdopen


def pause_payload(fd, mode):
    file = fdopen(fd, mode)
    if Path(os.readlink(f"/proc/self/fd/{fd}")).name == "retro-console":
        read = file.read

        def read_with_pause(size):
            first = read(4096)
            assert first, "Expected to read part of the USB payload"
            markers = update.STATUS.parent
            (markers / "removal-reading").touch()
            deadline = time.monotonic() + 40
            while not (markers / "removal-resume").exists():
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timed out waiting for the removal test")
                time.sleep(0.1)
            return first + read(size - len(first))

        file.read = read_with_pause
    return file


if __name__ == "__main__":
    with patch.object(update.os, "fdopen", pause_payload):
        update.main(["removable"])
