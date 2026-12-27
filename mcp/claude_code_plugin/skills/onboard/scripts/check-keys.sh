#!/usr/bin/env bash
# Check Oriflux ingest keys without recording anything.
#
#   check-keys.sh [env-file]
#
# Reads ORIFLUX_ENDPOINT, ORIFLUX_WEB_KEY and ORIFLUX_API_KEY from the env file,
# or from the environment. The endpoint and web key are also accepted with a VITE_,
# NEXT_PUBLIC_ or PUBLIC_ prefix. Keys are never printed and never appear in a process
# argument list. The web check sends "DNT: 1", which Oriflux authenticates and
# then ignores; the API check sends an empty batch.
set -euo pipefail

file="${1:-}"
if [ -n "$file" ] && [ ! -r "$file" ]; then
  echo "cannot read $file" >&2
  exit 2
fi

# The env file is parsed, not sourced: nothing in it is executed.
value() {
  local raw
  if [ -z "$file" ]; then
    printf '%s' "${!1:-}"
    return
  fi
  raw="$(sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*//p" "$file" | tail -n 1 | tr -d '\r')"
  case "$raw" in
    \"*) raw="${raw#\"}"; raw="${raw%%\"*}" ;;
    \'*) raw="${raw#\'}"; raw="${raw%%\'*}" ;;
    *) raw="${raw%%[[:space:]]#*}"; raw="${raw%"${raw##*[![:space:]]}"}" ;;
  esac
  printf '%s' "$raw"
}

# public_value <name> -> the variable, or its framework-prefixed form
public_value() {
  local prefix found
  for prefix in "" VITE_ NEXT_PUBLIC_ PUBLIC_; do
    found="$(value "$prefix$1")"
    if [ -n "$found" ]; then
      printf '%s' "$found"
      return
    fi
  done
}

endpoint="$(public_value ORIFLUX_ENDPOINT)"
endpoint="${endpoint:-https://in.oriflux.sponge-theory.dev}"
endpoint="${endpoint%/}"
if ! [[ "$endpoint" =~ ^(https://[A-Za-z0-9.-]+|http://(localhost|127\.0\.0\.1))(:[0-9]+)?(/[A-Za-z0-9._/-]*)?$ ]]; then
  echo "ORIFLUX_ENDPOINT must be an https URL (http is accepted on localhost only)" >&2
  exit 2
fi

# post <path> <key> <json> [extra header] -> HTTP status, 000 if unreachable
post() {
  {
    printf 'header = "Authorization: Bearer %s"\n' "$2"
    printf 'header = "Content-Type: application/json"\n'
    [ -z "${4:-}" ] || printf 'header = "%s"\n' "$4"
  } | curl -q -s -o /dev/null -w '%{http_code}' --max-time 10 -K - \
    --data-raw "$3" "$endpoint$1" || true
}

explain() {
  case "$1" in
    000) echo "endpoint unreachable" ;;
    401) echo "key unknown or revoked" ;;
    403) echo "wrong kind of key for this source" ;;
    429) echo "rate limit or monthly quota reached" ;;
    *) echo "unexpected HTTP $1" ;;
  esac
}

pageview='{"type":"pageview","url":"https://example.com/"}'
batch='{"window_start":"2026-01-01T00:00:00Z","entries":[]}'
failed=0
checked=0

echo "endpoint: $endpoint"
for name in ORIFLUX_WEB_KEY ORIFLUX_API_KEY; do
  if [ "$name" = ORIFLUX_WEB_KEY ]; then
    key="$(public_value "$name")"
  else
    key="$(value "$name")"
  fi
  if [ -z "$key" ]; then
    echo "$name: not set, skipped"
    continue
  fi
  checked=$((checked + 1))
  if ! [[ "$key" =~ ^ofx_ing_[A-Za-z0-9_-]+$ ]]; then
    echo "$name: FAILED, not an ingest key (expected ofx_ing_...)"
    failed=1
    continue
  fi
  api_status="$(post /api/v1/api-metrics "$key" "$batch")"
  if [ "$name" = ORIFLUX_API_KEY ]; then
    if [ "$api_status" = 202 ]; then
      echo "$name: ok"
    else
      echo "$name: FAILED, $(explain "$api_status")"
      failed=1
    fi
    continue
  fi
  if [ "$api_status" = 202 ]; then
    echo "$name: FAILED, this is the key of an api source; do not expose it in the browser"
    failed=1
    continue
  fi
  web_status="$(post /api/v1/events "$key" "$pageview" "DNT: 1")"
  if [ "$web_status" = 202 ]; then
    echo "$name: ok"
  else
    echo "$name: FAILED, $(explain "$web_status")"
    failed=1
  fi
done

if [ "$checked" -eq 0 ]; then
  echo "no key to check" >&2
  exit 2
fi
exit "$failed"
