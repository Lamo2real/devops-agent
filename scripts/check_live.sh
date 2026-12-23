#!/usr/bin/env bash
# Is the crew room really up? Opens the page, its code and the sign-in settings, and
# makes sure the data stays closed without a sign-in. Run by deploy.sh after an apply.
#   scripts/check_live.sh https://address/
# A new address can need a moment, so it tries for CHECK_LIVE_SECONDS (default 120).
source "$(dirname "$0")/lib.sh"
need curl
base="${1%/}"
deadline=$((SECONDS + ${CHECK_LIVE_SECONDS:-120}))
body="$(mktemp)"
trap 'rm -f "$body"' EXIT

# expect <path> <status> [text the answer must contain]
expect() {
  local status
  while :; do
    status="$(curl -sS --max-time 15 -o "$body" -w '%{http_code}' "$base$1" 2>/dev/null || true)"
    if [[ "$status" == "$2" ]] && { [[ -z "${3:-}" ]] || grep -qF "$3" "$body"; }; then
      log "live check: $1 answers $2"
      return 0
    fi
    ((SECONDS < deadline)) || die "live check: $base$1 answered ${status:-nothing}, expected $2${3:+ with \"$3\"}. The deploy itself finished; look at the crew Lambda's log in CloudWatch."
    sleep 3
  done
}

expect / 200 "<title>Crew Room</title>"
expect /app.js 200
expect /api/config 200 clientId
expect /api/board 401
