#!/usr/bin/env bash
# CI e2e, M5 ops: runs the built image in its own throwaway containers (no other service needed).
#   1. FERRYARR_AUTH=form: /healthz open; UI redirects to /login; API and SSE 401; login sets a cookie that opens
#      the UI, API and SSE; the API key (header and ?apikey=) works without a session; regenerating it revokes
#      the old one.
#   2. FERRYARR_AUTH=basic: 401 + WWW-Authenticate without credentials, 200 with them, SSE streams.
#   3. Backups: `ferryarr backup` while the server runs, `ferryarr restore` refused while it runs, then a
#      restore with the server stopped brings back the backed-up state.
# Env: FERRYARR_IMAGE (default ferryarr:e2e), DOCKER_CONTEXT (optional), OPS_PORT (default 28585),
#      E2E_HOST (where OPS_PORT is reachable, default 127.0.0.1), E2E_BIND (default 127.0.0.1).
set -euo pipefail
IMAGE="${FERRYARR_IMAGE:-ferryarr:e2e}"
PORT="${OPS_PORT:-28585}"
HOST="${E2E_HOST:-127.0.0.1}"
BIND="${E2E_BIND:-127.0.0.1}"
NAME="${COMPOSE_PROJECT_NAME:-ferryarr-e2e}-ops"
VOL="${NAME}-config"
D=(docker ${DOCKER_CONTEXT:+--context "$DOCKER_CONTEXT"})
BASE="http://$HOST:$PORT"
USER_NAME=admin
PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')"
JAR="$(mktemp)"

log() { printf '[e2e-ops %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
fail() { log "FAIL: $*"; "${D[@]}" logs "$NAME" 2>&1 | tail -50 || true; exit 1; }
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

cleanup() {
  "${D[@]}" rm -f "$NAME" >/dev/null 2>&1 || true
  "${D[@]}" volume rm -f "$VOL" >/dev/null 2>&1 || true
  rm -f "$JAR"
}
trap cleanup EXIT
cleanup
"${D[@]}" volume create "$VOL" >/dev/null

start() {  # start <auth mode> [extra docker args...]
  local mode="$1"; shift
  "${D[@]}" rm -f "$NAME" >/dev/null 2>&1 || true
  "${D[@]}" run -d --name "$NAME" -p "$BIND:$PORT:8484" -v "$VOL:/config" \
    -e FERRYARR_AUTH="$mode" -e FERRYARR_AUTH_USERNAME="$USER_NAME" -e FERRYARR_AUTH_PASSWORD="$PASSWORD" \
    -e FERRYARR_DOWNLOAD_DIR=/tmp/downloads "$@" "$IMAGE" >/dev/null
  for _ in $(seq 1 60); do
    [[ "$(code "$BASE/healthz")" == 200 ]] && return 0
    sleep 1
  done
  fail "ferryarr ($mode) did not become healthy"
}

sse_first_event() {  # prints the first "event:" line of the SSE stream (or nothing)
  { curl -sN --max-time 5 "$@" 2>/dev/null || true; } | tr -d '\r' | grep -m1 '^event:' || true
}

log "1. form auth"
start form
[[ "$(code "$BASE/healthz")" == 200 ]] || fail "/healthz must stay open"
loc="$(curl -s -o /dev/null -w '%{redirect_url}' "$BASE/queue")"
[[ "$loc" == "$BASE/login?next=%2Fqueue" ]] || fail "UI should redirect to the login page, got '$loc'"
[[ "$(code "$BASE/api/v1/packages")" == 401 ]] || fail "API without a session must be 401"
[[ "$(code --max-time 5 "$BASE/api/v1/events")" == 401 ]] || fail "SSE without a session must be 401"
curl -s "$BASE/login" | grep -q 'name="password"' || fail "no login form"
[[ "$(code -d "username=$USER_NAME&password=wrong" "$BASE/login")" == 401 ]] || fail "wrong password accepted"
[[ "$(code -c "$JAR" --data-urlencode "username=$USER_NAME" --data-urlencode "password=$PASSWORD" "$BASE/login")" == 303 ]] \
  || fail "login failed"
[[ "$(code -b "$JAR" "$BASE/queue")" == 200 ]] || fail "UI with a session"
[[ "$(code -b "$JAR" "$BASE/api/v1/packages")" == 200 ]] || fail "API with a session"
[[ "$(sse_first_event -b "$JAR" "$BASE/api/v1/events")" == "event: hello" ]] || fail "SSE with a session"
key="$(curl -s -b "$JAR" "$BASE/api/v1/settings/api_key" | python3 -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')"
[[ "${#key}" == 32 ]] || fail "API key not generated"
[[ "$(code -H "X-Api-Key: $key" "$BASE/api/v1/packages")" == 200 ]] || fail "API key header"
[[ "$(code "$BASE/api/v1/packages?apikey=$key")" == 200 ]] || fail "API key query"
[[ "$(sse_first_event "$BASE/api/v1/events?apikey=$key")" == "event: hello" ]] || fail "SSE with the API key"
[[ "$(code -X POST -H "X-Api-Key: $key" -H 'Content-Type: application/json' \
  -d '{"name":"ops-before-backup","links":["http://127.0.0.1:9/never.bin"],"start":false}' "$BASE/api/v1/packages")" == 201 ]] \
  || fail "create a package with the API key"
new="$(curl -s -X POST -H "X-Api-Key: $key" "$BASE/api/v1/settings/api_key/regenerate" | python3 -c 'import json,sys; print(json.load(sys.stdin)["api_key"])')"
[[ "$new" != "$key" && "$(code -H "X-Api-Key: $key" "$BASE/api/v1/packages")" == 401 ]] || fail "old key still works"
[[ "$(code -H "X-Api-Key: $new" "$BASE/api/v1/packages")" == 200 ]] || fail "new key"
log "   form auth ok (UI, API, SSE, API key, regenerate)"

log "2. backups: ferryarr backup while running; restore refused while running"
"${D[@]}" exec "$NAME" ferryarr backup | grep -q "backed up" || fail "ferryarr backup"
bk="$("${D[@]}" exec "$NAME" sh -c 'ls /config/backups/ferryarr-*.db | head -1')"
[[ -n "$bk" ]] || fail "no backup file"
curl -s -o /dev/null -X POST -H "X-Api-Key: $new" -H 'Content-Type: application/json' \
  -d '{"name":"ops-after-backup","links":["http://127.0.0.1:9/never2.bin"],"start":false}' "$BASE/api/v1/packages"
if "${D[@]}" exec "$NAME" ferryarr restore "$bk" 2>/tmp/ferryarr-ops-restore.err; then fail "restore ran while the server runs"; fi
grep -q "running" /tmp/ferryarr-ops-restore.err || fail "restore refusal message: $(cat /tmp/ferryarr-ops-restore.err)"
"${D[@]}" stop -t 10 "$NAME" >/dev/null
"${D[@]}" run --rm -v "$VOL:/config" --entrypoint ferryarr "$IMAGE" restore "$bk" | grep -q restored || fail "restore"

log "3. basic auth (and the restored database)"
start basic
[[ "$(code "$BASE/healthz")" == 200 ]] || fail "/healthz must stay open"
hdrs="$(curl -s -o /dev/null -D - "$BASE/")"
grep -qi '^www-authenticate: Basic' <<<"$hdrs" || fail "no Basic challenge"
[[ "$(code "$BASE/api/v1/packages")" == 401 ]] || fail "API without credentials"
[[ "$(code -u "$USER_NAME:$PASSWORD" "$BASE/")" == 200 ]] || fail "UI with Basic"
[[ "$(sse_first_event -u "$USER_NAME:$PASSWORD" "$BASE/api/v1/events")" == "event: hello" ]] || fail "SSE with Basic"
names="$(curl -s -u "$USER_NAME:$PASSWORD" "$BASE/api/v1/packages" | python3 -c 'import json,sys; print(",".join(p["name"] for p in json.load(sys.stdin)["items"]))')"
[[ "$names" == "ops-before-backup" ]] || fail "restored packages: '$names'"
log "   basic auth ok; restore brought back the backed-up state ($names)"
log "e2e ops: all checks passed"
