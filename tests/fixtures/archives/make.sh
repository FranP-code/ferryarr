#!/usr/bin/env bash
# Rebuilds the archive fixtures in this directory. They are also the `test-assets` release assets used by
# the live samples, and the fake host serves them in the CI e2e stack.
#
# Needs `rar` (Debian non-free), `7z`/`7zz` and python3, so it runs in a Debian trixie container:
#
#   docker run --rm -v "$PWD/tests/fixtures/archives:/out" python:3.13-slim-trixie bash /out/make.sh
#
# The payload is deterministic (generated from its name), so the extracted sizes and hashes never change.
set -euo pipefail

OUT="${OUT:-/out}"
# The test archives' password is public on purpose: the project's name, built from parts here (the same value as
# archive_test_password() in src/ferryarr/selftest.py). Override with ARCHIVE_PW.
ARCHIVE_PW="${ARCHIVE_PW:-$(printf '%s%s' ferry arr)}"

export DEBIAN_FRONTEND=noninteractive
if ! command -v rar >/dev/null; then
  sed -i 's/^Components: main$/Components: main contrib non-free non-free-firmware/' /etc/apt/sources.list.d/debian.sources
  apt-get update -qq && apt-get install -y -qq --no-install-recommends rar 7zip >/dev/null
fi
SEVENZ="$(command -v 7zz || command -v 7z)"

work="$(mktemp -d)"
cd "$work"

gen() {  # gen <path> <size>: deterministic, incompressible bytes
  python3 - "$1" "$2" <<'EOF'
import hashlib, os, sys
path, size = sys.argv[1], int(sys.argv[2])
os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
seed = hashlib.sha256(os.path.basename(path).encode()).digest()
out = bytearray()
i = 0
while len(out) < size:
    out += hashlib.sha256(seed + i.to_bytes(8, "big")).digest()
    i += 1
open(path, "wb").write(out[:size])
EOF
}

# --- payload ---------------------------------------------------------------------------------------------
mkdir -p payload/Extras
gen payload/Pelicula.2024.LATINO.1080p.mkv 150000
gen payload/Extras/Featurette.mkv 40000
printf 'ferryarr test archive\n' > payload/readme.txt

# 1. password-protected multi-part RAR5 (compressed: needs the RAR5 codec), encrypted headers (-hp), new
#    volume naming (.partN.rar)
(cd payload && rar a -r -ma5 -m3 -md4m -hp"$ARCHIVE_PW" -v64k -idq ../multi5.rar .)
# 2. old-style volume names (.rar, .r00, ...) only exist for RAR4, which rar 7 can no longer create: the
#    volume grouping for them is unit-tested by name only.
# 3. a 7z split into volumes (.7z.001, ...), no password
(cd payload && "$SEVENZ" a -bd -mx0 -v64k ../split.7z . >/dev/null)
# 4. a zip split into volumes (.zip.001, ...)
(cd payload && "$SEVENZ" a -bd -tzip -mx0 -v64k ../split.zip . >/dev/null)
# 5. a single 7z with a password (encrypted headers)
(cd payload && "$SEVENZ" a -bd -mx1 -mhe=on -p"$ARCHIVE_PW" ../single.7z . >/dev/null)
# 6. nested: outer.zip > inner.7z > (deep.txt + innermost.zip). Only one nesting level is extracted.
mkdir -p nest/inner nest/innermost
printf 'deep file\n' > nest/inner/deep.txt
printf 'innermost file\n' > nest/innermost/innermost.txt
(cd nest/innermost && "$SEVENZ" a -bd -tzip ../inner/innermost.zip innermost.txt >/dev/null)
(cd nest/inner && "$SEVENZ" a -bd ../inner.7z deep.txt innermost.zip >/dev/null)
(cd nest && "$SEVENZ" a -bd -tzip ../nested.zip inner.7z >/dev/null)

rm -f "$OUT"/*.rar "$OUT"/*.7z "$OUT"/*.7z.0* "$OUT"/*.zip "$OUT"/*.zip.0*
cp multi5.part*.rar split.7z.0* split.zip.0* single.7z nested.zip "$OUT"/
(cd "$OUT" && ls -l -- *.rar *.7z *.7z.0* *.zip *.zip.0* && sha256sum -- *.rar *.7z *.7z.0* *.zip *.zip.0*)
