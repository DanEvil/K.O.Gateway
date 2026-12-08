#!/usr/bin/env bash
# Собирает WdttCore.xcframework — iOS-движок WDTT (Go, gomobile).
#
# Внутри: wg-turn-client/core (raw-режим поверх VK TURN) + userspace netstack
# из wireguard-go + SOCKS5 CONNECT/UDP ASSOCIATE на 127.0.0.1:19001.
# Запуск только на macOS с Xcode 15.4+ и Go 1.25+.
set -euo pipefail

GOMOBILE_VERSION="${GOMOBILE_VERSION:-v0.1.8}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
FRAMEWORK_DIR="${ROOT_DIR}/ios_client/Frameworks"
MODULE_DIR="${ROOT_DIR}/ios_client/wdtt"

echo "==> WdttCore (gomobile ${GOMOBILE_VERSION})"
mkdir -p "${FRAMEWORK_DIR}"

export PATH="$(go env GOPATH)/bin:${PATH}"
if ! command -v gomobile >/dev/null 2>&1; then
  go install "github.com/sagernet/gomobile/cmd/gomobile@${GOMOBILE_VERSION}"
  go install "github.com/sagernet/gomobile/cmd/gobind@${GOMOBILE_VERSION}"
fi

cd "${MODULE_DIR}"
go mod tidy
go test ./...
gomobile bind -target ios -prefix WdttCore -o "${FRAMEWORK_DIR}/WdttCore.xcframework" .

if [ ! -d "${FRAMEWORK_DIR}/WdttCore.xcframework" ]; then
  echo "WdttCore.xcframework не появился после сборки" >&2
  exit 1
fi
echo "==> Готово: ${FRAMEWORK_DIR}/WdttCore.xcframework"
