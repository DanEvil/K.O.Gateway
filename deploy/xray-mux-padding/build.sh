#!/usr/bin/env bash
# Build patched Xray-core v26.11.9 with VLESS mux KeepAlive downlink padding.
# Usage: ./build.sh [output-path]
# Requires: git, go (1.27+ recommended), patch.
set -euo pipefail

TAG="v26.11.9"
REPO="https://github.com/XTLS/Xray-core.git"
OUT="${1:-./xray-pad}"
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

git clone --depth 1 --branch "$TAG" "$REPO" "$WORK/xray"
git -C "$WORK/xray" apply "$HERE/xray-$TAG-mux-padding.patch"

(
  cd "$WORK/xray"
  CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o "$OUT" ./main
)
echo "built: $OUT"
