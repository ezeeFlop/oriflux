#!/usr/bin/env bash
# Redeem an Oriflux claim and write the ingest keys into an env file.
#
#   printf %s "$CLAIM" | claim-keys.sh --api URL --env-file FILE
#                                      [--web-prefix VITE_] [--replace]
#
# The claim (ofx_claim_...) is read on standard input. It works once and for ten
# minutes, so every local condition is checked before it is spent. Keys are never
# printed: only the names of the variables written are.
set -euo pipefail

die() {
  echo "$*" >&2
  exit 1
}

api="" file="" prefix="" replace=0
while [ $# -gt 0 ]; do
  case "$1" in
    --api) api="${2:-}"; shift 2 ;;
    --env-file) file="${2:-}"; shift 2 ;;
    --web-prefix) prefix="${2:-}"; shift 2 ;;
    --replace) replace=1; shift ;;
    *) die "unknown option: $1" ;;
  esac
done
[ -n "$api" ] && [ -n "$file" ] || die "--api and --env-file are required"
[[ "$prefix" =~ ^([A-Z][A-Z0-9_]*_)?$ ]] || die "--web-prefix must look like VITE_"

url_re='^(https://[A-Za-z0-9.-]+|http://(localhost|127\.0\.0\.1))(:[0-9]+)?(/[A-Za-z0-9._/-]*)?$'
api="${api%/}"
[[ "$api" =~ $url_re ]] || die "--api must be an https URL (http is accepted on localhost only)"

claim="$(cat)"
[[ "$claim" =~ ^ofx_claim_[A-Za-z0-9_-]+$ ]] || die "standard input must hold a claim (ofx_claim_...)"

dir="$(dirname "$file")"
[ -d "$dir" ] && [ -w "$dir" ] || die "cannot write in $dir"
[ ! -e "$file" ] || { [ -f "$file" ] && [ -r "$file" ] && [ -w "$file" ]; } || die "cannot write $file"
if git -C "$dir" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  # check-ignore also refuses a file that is ignored but already tracked
  git -C "$dir" check-ignore -q "$(basename "$file")" ||
    die "$file is not ignored by git: a key written there could be published"
fi

# A line that assigns an ingest key, whatever the front-end prefix.
keys='^[[:space:]]*(export[[:space:]]+)?([A-Z][A-Z0-9_]*_)?ORIFLUX_(WEB|API)_KEY[[:space:]]*=.*ofx_'
if [ "$replace" -eq 0 ] && [ -f "$file" ] && grep -qE "$keys" "$file"; then
  die "$file already holds Oriflux keys; --replace overwrites those of the claimed surfaces"
fi

response="$(
  printf 'header = "Authorization: Bearer %s"\n' "$claim" |
    curl -q -sS --max-time 20 -K - -X POST -w '\n%{http_code}' "$api/api/v1/products/claim"
)" || die "Oriflux is unreachable at $api"
status="${response##*$'\n'}"
body="${response%$'\n'*}"
case "$status" in
  200) ;;
  401) die "claim unknown, expired or already used: call prepare_product again" ;;
  *) die "Oriflux refused the claim (HTTP $status)" ;;
esac

field() { printf '%s' "$body" | sed -nE "s/.*\"$1\" *: *\"([^\"]*)\".*/\\1/p"; }
web_key="$(field web)" api_key="$(field api)" endpoint="$(field endpoint)"
key_re='^ofx_ing_[A-Za-z0-9_-]+$'
[ -n "$web_key$api_key" ] || die "unexpected answer from Oriflux: no key"
[ -z "$web_key" ] || [[ "$web_key" =~ $key_re ]] || die "unexpected answer from Oriflux: web key"
[ -z "$api_key" ] || [[ "$api_key" =~ $key_re ]] || die "unexpected answer from Oriflux: api key"
[[ "$endpoint" =~ $url_re ]] || die "unexpected answer from Oriflux: endpoint"

names=() lines=()
put() {
  names+=("$1")
  lines+=("$1=$2")
}
if [ -n "$web_key" ]; then
  put "${prefix}ORIFLUX_WEB_KEY" "$web_key"
  [ -z "$prefix" ] || put "${prefix}ORIFLUX_ENDPOINT" "$endpoint"
fi
[ -z "$api_key" ] || put ORIFLUX_API_KEY "$api_key"
[ -n "$prefix" ] && [ -z "$api_key" ] || put ORIFLUX_ENDPOINT "$endpoint"

umask 077
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
if [ -f "$file" ]; then
  # Drop only the variables rewritten below; awk restores a missing final newline.
  written="$(IFS='|' && printf '%s' "${names[*]}")"
  grep -vE "^[[:space:]]*(export[[:space:]]+)?($written)[[:space:]]*=" "$file" | awk 1 >"$tmp" || true
fi
printf '%s\n' "${lines[@]}" >>"$tmp"

# Written in place, to keep the file's own permissions or link.
cat "$tmp" >"$file"
echo "written to $file: ${names[*]}"
