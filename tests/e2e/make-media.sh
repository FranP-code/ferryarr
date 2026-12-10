#!/usr/bin/env bash
# Generates the e2e test videos (a few seconds each, real H.264/AAC in Matroska) named like real Spanish
# (Latino) releases, into the fake host's assets dir: tests/e2e/make-media.sh <dir>
set -euo pipefail
out="${1:?usage: make-media.sh <dir>}"
mkdir -p "$out"
command -v ffmpeg >/dev/null || { echo "make-media: ffmpeg is required" >&2; exit 1; }

gen() {  # gen <name> <seconds> <tone Hz> <pattern>
  [[ -s "$out/$1" ]] && return 0
  ffmpeg -nostdin -loglevel error -y \
    -f lavfi -i "$4=size=1280x720:rate=24" -f lavfi -i "sine=frequency=$3:sample_rate=48000" \
    -t "$2" -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac -b:a 64k \
    -metadata:s:a:0 language=spa -metadata title="ferryarr e2e" -shortest "$out/$1"
}

# Same pattern for all, so the sizes are comparable (a much smaller video in a package counts as a sample).
gen "Big.Buck.Bunny.2008.1080p.WEB-DL.Latino.x264-FERRY.mkv" 4 440 testsrc
gen "Superman.1941.S01E01.The.Mad.Scientist.720p.WEB-DL.Latino.x264-FERRY.mkv" 3 520 testsrc
gen "Superman.1941.S01E02.The.Mechanical.Monsters.720p.WEB-DL.Latino.x264-FERRY.mkv" 3 600 testsrc
# The review case: no episode in the name, so neither Sonarr nor ferryarr can match it.
gen "Superman.Corto.Especial.Latino.mkv" 3 700 testsrc
# M4 UI flows (Playwright): an episode that auto-imports, and one more file without an episode for review.
gen "Superman.1941.S01E04.Billion.Dollar.Limited.720p.WEB-DL.Latino.x264-FERRY.mkv" 3 760 testsrc
gen "Superman.Especial.Navidad.Latino.mkv" 3 820 testsrc
ls -la "$out"/*.mkv
