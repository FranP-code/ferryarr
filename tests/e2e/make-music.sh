#!/usr/bin/env bash
# Generates the e2e music files (a few seconds of sine, real FLAC/MP3) for Nine Inch Nails - The Slip (2008,
# Creative Commons) into the fake host's assets dir: tests/e2e/make-music.sh <dir>
# The FLACs are tagged (title, track, disc, album, artist) like a real rip; the MP3 has no tags and a name
# without a track number, so neither Lidarr nor ferryarr can match it (the review case).
set -euo pipefail
out="${1:?usage: make-music.sh <dir>}"
mkdir -p "$out"
command -v ffmpeg >/dev/null || { echo "make-music: ffmpeg is required" >&2; exit 1; }

flac() {  # flac <name> <track> <title> <tone Hz>
  [[ -s "$out/$1" ]] && return 0
  ffmpeg -nostdin -loglevel error -y -f lavfi -i "sine=frequency=$4:sample_rate=44100" -t 3 \
    -metadata title="$3" -metadata track="$2" -metadata disc=1 -metadata album="The Slip" \
    -metadata artist="Nine Inch Nails" -metadata album_artist="Nine Inch Nails" -metadata date=2008 \
    -c:a flac "$out/$1"
}

flac "01-999999.flac" 1 "999,999" 440
flac "02-1000000.flac" 2 "1,000,000" 494
flac "03-Letting_You.flac" 3 "Letting You" 523
[[ -s "$out/Pista-sin-nombre.mp3" ]] || ffmpeg -nostdin -loglevel error -y \
  -f lavfi -i "sine=frequency=587:sample_rate=44100" -t 3 -map_metadata -1 -c:a libmp3lame -b:a 128k \
  "$out/Pista-sin-nombre.mp3"
ls -la "$out"/*.flac "$out"/*.mp3
