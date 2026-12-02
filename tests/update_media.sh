#!/usr/bin/env bash
# Create signed scenarios on a disposable QEMU guest. Keep the test signing key there.
set -euo pipefail
cd "$(dirname "$0")/.."
test "$(id -u)" = 0
directory="$(realpath -m "${1:?Pass a new output directory}")"
test ! -e "$directory"
install -d -m 755 "$directory"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
key="$scratch/private.pem"
openssl genpkey -algorithm ED25519 -out "$key"
openssl pkey -in "$key" -pubout -out /etc/retro-console/update-public.pem
app=/opt/retro-console/current
python3 deploy/update.py bundle "$app" "$scratch/valid" "$key" 0.2.0 1
scripts/update-disk "$scratch/valid" "$directory/valid.img"

python3 deploy/update.py bundle "$app" "$scratch/bad" "$key" 0.3.0 2
printf 'not a signature\n' > "$scratch/bad/release.sig"
scripts/update-disk "$scratch/bad" "$directory/bad.img"

python3 deploy/update.py bundle "$app" "$scratch/incompatible" "$key" 0.3.0 2
python3 - "$scratch/incompatible/release.json" <<'PY'
import json
import sys
from pathlib import Path
path = Path(sys.argv[1])
manifest = json.loads(path.read_text())
manifest["compatibility"] = "incompatible-platform"
path.write_text(json.dumps(manifest))
PY
openssl pkeyutl -sign -inkey "$key" -rawin -in "$scratch/incompatible/release.json" \
    -out "$scratch/incompatible/release.sig"
scripts/update-disk "$scratch/incompatible" "$directory/incompatible.img"

cp -R -L "$app" "$scratch/broken-app"
printf 'raise RuntimeError("Intentional test startup failure")\n' > "$scratch/broken-app/console.py"
python3 deploy/update.py bundle "$scratch/broken-app" "$scratch/broken" "$key" 0.3.0 2
scripts/update-disk "$scratch/broken" "$directory/broken.img"

cp "$app/console.py" "$scratch/broken-app/console.py"
python3 - "$scratch/broken-app/console.py" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
source = path.read_text()
start = "            server = Server((args.bind, args.port), console)"
assert start in source
# Hold the product port open without serving HTTP. The real Server bind
# fails while the candidate still reaches systemd READY with local SDL.
source = source.replace(start, """            occupied = socket.socket()
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            occupied.bind(("127.0.0.1", args.port))
            occupied.listen()
""" + start, 1)
path.write_text(source)
PY
python3 deploy/update.py bundle "$scratch/broken-app" "$scratch/broken-http" "$key" 0.3.0 2
scripts/update-disk "$scratch/broken-http" "$directory/broken-http.img"

cat > "$scratch/broken-app/console.py" <<'PY'
import time
time.sleep(90)
PY
python3 deploy/update.py bundle "$scratch/broken-app" "$scratch/interrupted" "$key" 0.4.0 3
scripts/update-disk "$scratch/interrupted" "$directory/interrupted.img"
