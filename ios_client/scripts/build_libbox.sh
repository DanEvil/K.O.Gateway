#!/usr/bin/env bash
# Собирает Libbox.xcframework из исходников sing-box.
# Запуск только на macOS с установленным Xcode и Go 1.23+.
set -euo pipefail

SING_BOX_VERSION="${SING_BOX_VERSION:-v1.12.8}"
GOMOBILE_VERSION="${GOMOBILE_VERSION:-v0.1.8}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
FRAMEWORK_DIR="${ROOT_DIR}/ios_client/Frameworks"
BUILD_DIR="${ROOT_DIR}/ios_client/build/libbox"

echo "==> Libbox ${SING_BOX_VERSION} (gomobile ${GOMOBILE_VERSION})"
mkdir -p "${BUILD_DIR}" "${FRAMEWORK_DIR}"

if [ ! -d "${BUILD_DIR}/sing-box/.git" ]; then
  rm -rf "${BUILD_DIR}/sing-box"
  git clone --depth 1 --branch "${SING_BOX_VERSION}" \
    https://github.com/SagerNet/sing-box "${BUILD_DIR}/sing-box"
fi

export PATH="$(go env GOPATH)/bin:${PATH}"
go install "github.com/sagernet/gomobile/cmd/gomobile@${GOMOBILE_VERSION}"
go install "github.com/sagernet/gomobile/cmd/gobind@${GOMOBILE_VERSION}"

cd "${BUILD_DIR}/sing-box"
go run ./cmd/internal/build_libbox -target apple -platform ios

if [ ! -d "Libbox.xcframework" ]; then
  echo "Libbox.xcframework не появился после сборки" >&2
  exit 1
fi

rm -rf "${FRAMEWORK_DIR}/Libbox.xcframework"
cp -R "Libbox.xcframework" "${FRAMEWORK_DIR}/Libbox.xcframework"
echo "==> Готово: ${FRAMEWORK_DIR}/Libbox.xcframework"
