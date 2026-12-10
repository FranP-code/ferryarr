#!/usr/bin/env bash
# Runs the CI e2e job locally or in CI. Needs a built image (FERRYARR_IMAGE, default ferryarr:e2e).
#   COMPOSE_PROJECT_NAME  compose project (default ferryarr-e2e)
#   E2E_HOST              where the published ports are reachable from here (default 127.0.0.1)
#   EXPECT_COMMIT         commit /api/system must report (optional)
#   SKIP_PLAYWRIGHT=1     skip the UI smoke
set -euo pipefail
cd "$(dirname "$0")/../.."

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-ferryarr-e2e}"
export FERRYARR_E2E_PORT="${FERRYARR_E2E_PORT:-28484}"
export FAKEHOST_E2E_PORT="${FAKEHOST_E2E_PORT:-28080}"
E2E_HOST="${E2E_HOST:-127.0.0.1}"
DC=(docker ${DOCKER_CONTEXT:+--context "$DOCKER_CONTEXT"} compose -f tests/e2e/compose.yml)

# Empty state dirs, writable by uid 1000 (the runner's uid differs): this is the "empty /config bind
# mount" case. When the docker host is remote, E2E_STATE_DIR must already exist there.
if [[ -z "${DOCKER_CONTEXT:-}" ]]; then
  export E2E_STATE_DIR="${E2E_STATE_DIR:-$PWD/tests/e2e/.state}"
  rm -rf "$E2E_STATE_DIR"
  mkdir -p "$E2E_STATE_DIR/config" "$E2E_STATE_DIR/data"
  chmod 0777 "$E2E_STATE_DIR/config" "$E2E_STATE_DIR/data"
fi

cleanup() {
  status=$?
  if [[ $status -ne 0 ]]; then
    echo "::group::compose logs"
    "${DC[@]}" logs --no-color --tail=300 || true
    echo "::endgroup::"
  fi
  "${DC[@]}" down -v --remove-orphans || true
  exit $status
}
trap cleanup EXIT

"${DC[@]}" up -d --wait --wait-timeout 120

echo "==> container identity"
"${DC[@]}" exec -T ferryarr id

echo "==> API driver"
COMPOSE="${DC[*]}" E2E_URL="http://$E2E_HOST:$FERRYARR_E2E_PORT" FAKEHOST_PUBLIC="http://$E2E_HOST:$FAKEHOST_E2E_PORT" \
  uv run --frozen python -m tests.e2e.driver

if [[ "${SKIP_PLAYWRIGHT:-0}" != "1" ]]; then
  echo "==> Playwright smoke"
  (cd web && FERRYARR_E2E_URL="http://$E2E_HOST:$FERRYARR_E2E_PORT/" FAKEHOST_URL="http://fakehost:8080" \
    EXPECT_COMMIT="${EXPECT_COMMIT:-}" pnpm exec playwright test)
fi

echo "==> selftest inside the container"
"${DC[@]}" exec -T ferryarr python -c '
import json
payload = {"Pelicula.2024.LATINO.1080p.mkv": 150000, "Extras/Featurette.mkv": 40000, "readme.txt": 22}
samples = [
    {"name": "fake-cd", "url": "http://fakehost:8080/f/2048/x?cd=1&cd_name=Selftest%20CD.bin", "filename": "Selftest CD.bin", "size": 2048},
    {"name": "fake-range", "url": "http://fakehost:8080/f/3000000/selftest-range.bin", "filename": "selftest-range.bin", "size": 3000000},
    {"name": "fake-norange", "url": "http://fakehost:8080/f/100000/selftest-norange.bin?range=0", "size": 100000},
    {"name": "fake-mediafire-folder", "kind": "folder", "url": "https://www.mediafire.com/folder/mfE2Efolder01", "count": 2, "size": 131072},
    {"name": "fake-rar5-multipart", "kind": "archive", "archive_set": "test-assets", "decoy_passwords": 1, "expect_files": payload,
     "urls": [f"http://fakehost:8080/a/multi5.part{i}.rar" for i in (1, 2, 3)]},
    {"name": "fake-7z-split", "kind": "archive", "expect_files": payload,
     "urls": [f"http://fakehost:8080/a/split.7z.00{i}" for i in (1, 2, 3)]},
]
open("/config/e2e-samples.json", "w").write(json.dumps({"samples": samples}))
'
out="$("${DC[@]}" exec -T ferryarr ferryarr selftest --json --samples /config/e2e-samples.json)"
echo "$out"
test "$(printf '%s\n' "$out" | wc -l | tr -d ' ')" = "1"
printf '%s' "$out" | python3 -c '
import json, os, sys
r = json.load(sys.stdin)
assert r["ok"] is True, r
names = {c["name"] for c in r["checks"]}
assert {"tool:megadl", "tool:7z", "tool:unrar", "tool:yt_dlp", "download_dir", "sample:fake-cd", "sample:fake-range",
        "sample:fake-mediafire-folder", "sample:fake-rar5-multipart", "sample:fake-7z-split", "cleanup"} <= names, names
assert all(c["required"] for c in r["checks"] if c["name"].startswith("tool:")), "image tools must be required"
exp = os.environ.get("EXPECT_COMMIT")
assert not exp or r["commit"] == exp, (r["commit"], exp)
print("selftest: ok")
'
echo "==> e2e: all checks passed"
