#!/usr/bin/env bash
# Собирает S3Core.xcframework — iOS-движок S3 Bypass (Xray + fedarisha).
#
# Внутри: github.com/Fedarisha/Xray-core-fedarisha (тег v26.9.9-1.0.1fed)
# с outbound `fedarisha` поверх бакета Timeweb Cloud. Пакет поднимает
# SOCKS-inbound на 127.0.0.1:19002, куда sing-box шлёт `0-s3-bypass`.
# Запуск только на macOS с Xcode 15.4+ и Go 1.27+.
set -euo pipefail

GOMOBILE_VERSION="${GOMOBILE_VERSION:-v0.1.8}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
FRAMEWORK_DIR="${ROOT_DIR}/ios_client/Frameworks"
MODULE_DIR="${ROOT_DIR}/ios_client/s3"

echo "==> S3Core (gomobile ${GOMOBILE_VERSION})"
mkdir -p "${FRAMEWORK_DIR}"

export PATH="$(go env GOPATH)/bin:${PATH}"
if ! command -v gomobile >/dev/null 2>&1; then
  go install "github.com/sagernet/gomobile/cmd/gomobile@${GOMOBILE_VERSION}"
  go install "github.com/sagernet/gomobile/cmd/gobind@${GOMOBILE_VERSION}"
fi

cd "${MODULE_DIR}"
go mod download
go test ./...
rm -rf "${FRAMEWORK_DIR}/S3Core.xcframework"
gomobile bind -target ios -o "${FRAMEWORK_DIR}/S3Core.xcframework" .

if [ ! -d "${FRAMEWORK_DIR}/S3Core.xcframework" ]; then
  echo "S3Core.xcframework не появился после сборки" >&2
  exit 1
fi
echo "==> Готово: ${FRAMEWORK_DIR}/S3Core.xcframework"
