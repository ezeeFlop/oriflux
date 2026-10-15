#!/usr/bin/env bash
# Reproducible MCPB ZIP with pinned dependencies; no unpinned packaging CLI.
set -euo pipefail
cd "$(dirname "$0")"
VERSION="$(node -p "require('./manifest.json').version")"
OUT="oriflux-${VERSION}.mcpb"
BUNDLE_DIR="$(mktemp -d)"
trap 'rm -rf "$BUNDLE_DIR"' EXIT
npm ci --ignore-scripts --no-fund
node validate-manifest.mjs
cp manifest.json index.mjs package.json package-lock.json "$BUNDLE_DIR/"
cp ../../LICENSE "$BUNDLE_DIR/LICENSE"
(cd "$BUNDLE_DIR" && npm ci --omit=dev --ignore-scripts --no-audit --no-fund)
npm sbom --omit=dev --sbom-format cyclonedx > "$BUNDLE_DIR/sbom.json"
python3 pack.py "$BUNDLE_DIR" "$OUT"
shasum -a 256 "$OUT" > "$OUT.sha256"
echo "Built and validated $OUT"
