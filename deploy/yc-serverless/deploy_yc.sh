#!/usr/bin/env bash
# Deploy the Xray XHTTP relay to Yandex Serverless Containers.
#
# Public side:  https://<container-id>.containers.yandexcloud.net (TLS by Yandex)
# Inside:       VLESS XHTTP packet-up on :8080 -> NL Reality TCP (default 444)
#
# Required environment:
#   YC_SERVERLESS_UUID   client UUID accepted by the container inbound
#   NL_UUID              VLESS UUID of the NL Reality inbound
#   NL_PUBLIC_KEY        NL Reality public key (pbk)
#
# Optional:
#   NL_SHORT_ID          Reality short id (empty is allowed)
#   NL_SNI               Reality serverName (default ya.ru)
#   NL_HOST              NL node address (default 78.17.16.23)
#   NL_PORT              NL Reality TCP port (default 444)
#   YC_SERVERLESS_PATH   XHTTP path (default /api/v1/stream)
#   XHTTP_MODE           XHTTP mode for container inbound (default packet-up)
#   NAME                 container name (default ko-yc-serverless)
#   REGISTRY_NAME        registry name (default ko-front)
#   SA_ID                service account with container-registry.images.puller
#   TAG                  image tag (default timestamp)
#
# Result: set YC_SERVERLESS_HOST / YC_SERVERLESS_PATH / YC_SERVERLESS_UUID
# in the bot .env — the value of YC_SERVERLESS_HOST is printed at the end.
set -euo pipefail

cd "$(dirname "$0")"

# Ключи берём из .env репозитория; уже заданные переменные окружения приоритетнее.
ENV_FILE="${ENV_FILE:-$(cd ../.. && pwd)/.env}"
if [ -f "$ENV_FILE" ]; then
  for key in YC_SERVERLESS_UUID YC_SERVERLESS_PATH NL_UUID NL_PUBLIC_KEY \
             NL_SHORT_ID NL_SNI NL_HOST NL_PORT XHTTP_MODE \
             NAME REGISTRY_NAME TAG SA_ID; do
    if [ -z "${!key:-}" ] && grep -q "^${key}=" "$ENV_FILE" 2>/dev/null; then
      value=$(grep "^${key}=" "$ENV_FILE" | tail -n 1 | cut -d'=' -f2-)
      value="${value%\"}"; value="${value#\"}"
      value="${value%\'}"; value="${value#\'}"
      export "$key=$value"
    fi
  done
fi

: "${YC_SERVERLESS_UUID:?YC_SERVERLESS_UUID is required}"
: "${NL_UUID:?NL_UUID is required}"
: "${NL_PUBLIC_KEY:?NL_PUBLIC_KEY is required}"

NL_HOST="${NL_HOST:-78.17.16.23}"
NL_PORT="${NL_PORT:-444}"
NL_SHORT_ID="${NL_SHORT_ID:-}"
NL_SNI="${NL_SNI:-ya.ru}"
YC_SERVERLESS_PATH="${YC_SERVERLESS_PATH:-/api/v1/stream}"
XHTTP_MODE="${XHTTP_MODE:-packet-up}"
NAME="${NAME:-ko-yc-serverless}"
REGISTRY_NAME="${REGISTRY_NAME:-ko-front}"
TAG="${TAG:-$(date +%Y%m%d%H%M%S)}"

yc config profile activate >/dev/null 2>&1 || true

REGISTRY_ID=$(yc container registry list --format json | python3 -c "
import sys, json
items = json.load(sys.stdin)
print(next((r['id'] for r in items if r['name'] == '${REGISTRY_NAME}'), ''))
")
if [ -z "$REGISTRY_ID" ]; then
  echo "==> create registry ${REGISTRY_NAME}"
  REGISTRY_ID=$(yc container registry create "$REGISTRY_NAME" --format json | python3 -c \
    "import sys,json; print(json.load(sys.stdin)['id'])")
fi

IMAGE="cr.yandex/${REGISTRY_ID}/${NAME}:${TAG}"
echo "==> build ${IMAGE}"
yc container image build --file Dockerfile --tag "$IMAGE" . >/dev/null
yc container image push "$IMAGE"

CID=$(yc serverless container list --format json | python3 -c "
import sys, json
items = json.load(sys.stdin)
print(next((c['id'] for c in items if c['name'] == '${NAME}'), ''))
")
if [ -z "$CID" ]; then
  echo "==> create container ${NAME}"
  yc serverless container create --name "$NAME" >/dev/null
  CID=$(yc serverless container list --format json | python3 -c "
import sys, json
items = json.load(sys.stdin)
print(next(c['id'] for c in items if c['name'] == '${NAME}'))
")
fi

SA_ID="${SA_ID:-$(yc iam service-account list --format json | python3 -c "
import sys, json
items = json.load(sys.stdin)
print(next((s['id'] for s in items if s['name'] == 'default-sa'), ''))
")}"
if [ -z "$SA_ID" ]; then
  echo "No service account found. Set SA_ID=<id> (role container-registry.images.puller)." >&2
  exit 1
fi

ENV_SPEC="YC_SERVERLESS_UUID=${YC_SERVERLESS_UUID},NL_UUID=${NL_UUID},NL_PUBLIC_KEY=${NL_PUBLIC_KEY},NL_HOST=${NL_HOST},NL_PORT=${NL_PORT},NL_SNI=${NL_SNI},YC_SERVERLESS_PATH=${YC_SERVERLESS_PATH},XHTTP_MODE=${XHTTP_MODE}"
if [ -n "$NL_SHORT_ID" ]; then
  ENV_SPEC="${ENV_SPEC},NL_SHORT_ID=${NL_SHORT_ID}"
fi

echo "==> revision deploy ${CID}"
yc serverless container revision deploy \
  --container-id "$CID" \
  --image "$IMAGE" \
  --cores 1 \
  --memory 512MB \
  --concurrency 16 \
  --execution-timeout 300s \
  --service-account-id "$SA_ID" \
  --environment "$ENV_SPEC"

# Subscription links must be reachable without an IAM token.
yc serverless container allow-unauthenticated-access "$CID" >/dev/null 2>&1 || true

DOMAIN=$(yc serverless container get "$CID" --format json | python3 -c "
import sys, json
data = json.load(sys.stdin)
print(data.get('domain') or (data['id'] + '.containers.yandexcloud.net'))
")
PUBLIC_URL="https://${DOMAIN}"
echo
echo "=== READY ==="
echo "YC_SERVERLESS_HOST=${DOMAIN}"
echo "YC_SERVERLESS_URL=${PUBLIC_URL}"
echo "YC_SERVERLESS_PATH=${YC_SERVERLESS_PATH}"
echo "YC_SERVERLESS_UUID=${YC_SERVERLESS_UUID}"
