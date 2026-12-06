#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="${PROJECT_ROOT}/deploy/docker-compose.yml"

command -v docker >/dev/null 2>&1 || {
    echo "Docker is required to deploy the bot." >&2
    exit 1
}
if [ ! -f "${PROJECT_ROOT}/.env" ]; then
    echo "Missing ${PROJECT_ROOT}/.env; copy .env.example and configure it first." >&2
    exit 1
fi

docker compose \
    --project-directory "${PROJECT_ROOT}" \
    --file "${COMPOSE_FILE}" \
    up -d --build
