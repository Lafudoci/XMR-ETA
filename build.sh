#!/bin/bash
set -e

cd "$(dirname "$0")"
[ -f "./.deploy.env" ] && source "./.deploy.env"

IMAGE_NAME="xmr-eta"
DOCKER_REGISTRY="${DOCKER_REGISTRY:-}"
IMAGE_BACKUP_DIR="${IMAGE_BACKUP_DIR:-}"
WATCHTOWER_API_PORT="${WATCHTOWER_API_PORT:-}"
WATCHTOWER_SCHEME="${WATCHTOWER_SCHEME:-http}"
WATCHTOWER_URL="${WATCHTOWER_URL:-}"
WATCHTOWER_TOKEN="${WATCHTOWER_TOKEN:-}"

APP_VERSION=$(python3 -c "import re; print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', open('app/__init__.py').read()).group(1))")
CURRENT_DATE=$(date +%Y%m%d)

REGISTRY_PREFIX=""
if [ -n "${DOCKER_REGISTRY}" ]; then
    REGISTRY_PREFIX="${DOCKER_REGISTRY%/}/"
fi

IMAGE_TAG="${REGISTRY_PREFIX}${IMAGE_NAME}:${APP_VERSION}-${CURRENT_DATE}"
LATEST_TAG="${REGISTRY_PREFIX}${IMAGE_NAME}:latest"

echo "==========================================="
echo "  XMR-ETA Docker Image Build Script"
echo "==========================================="
echo "[1/3] Building Docker image:"
echo "      -> ${IMAGE_TAG}"
echo "      -> ${LATEST_TAG}"
docker build -t "${IMAGE_TAG}" -t "${LATEST_TAG}" .

echo "[2/3] Saving Docker image backup..."
if [ -n "${IMAGE_BACKUP_DIR}" ]; then
    mkdir -p "${IMAGE_BACKUP_DIR}"
    TAR_FILE="${IMAGE_BACKUP_DIR%/}/${IMAGE_NAME}_${APP_VERSION}-${CURRENT_DATE}.tar"
    docker save "${IMAGE_TAG}" "${LATEST_TAG}" > "${TAR_FILE}"
    echo "      -> Saved: ${TAR_FILE}"
else
    echo "      -> IMAGE_BACKUP_DIR not set. Skipping tar backup."
fi

echo "[3/3] Pushing image to registry..."
PUSH_SUCCESS=false
if [ "${SKIP_PUSH:-}" = "1" ] || [ -z "${DOCKER_REGISTRY}" ]; then
    echo "      -> Registry push skipped."
else
    REG_HOST="${DOCKER_REGISTRY%%:*}"
    REG_PORT="${DOCKER_REGISTRY##*:}"
    if [ "${REG_HOST}" = "${REG_PORT}" ]; then
        REG_PORT="443"
    fi
    if timeout 2 bash -c "</dev/tcp/${REG_HOST}/${REG_PORT}" 2>/dev/null; then
        docker push "${IMAGE_TAG}"
        docker push "${LATEST_TAG}"
        echo "      -> Image pushed to ${DOCKER_REGISTRY}."
        PUSH_SUCCESS=true
    else
        echo "      -> Registry unreachable. Skipping push."
    fi
fi

if [ "${PUSH_SUCCESS}" = "true" ] && [ -n "${WATCHTOWER_TOKEN}" ] && { [ -n "${WATCHTOWER_URL}" ] || [ -n "${WATCHTOWER_API_PORT}" ]; }; then
    case "${WATCHTOWER_TOKEN}" in
        *$'\n'*|*$'\r'*)
            echo "      -> Invalid WATCHTOWER_TOKEN (contains newline). Skipping Watchtower trigger."
            ;;
        *)
            WT_ENDPOINT="${WATCHTOWER_URL:-${WATCHTOWER_SCHEME}://${REG_HOST}:${WATCHTOWER_API_PORT}/v1/update}"
            WT_TOKEN_ESC="${WATCHTOWER_TOKEN//\\/\\\\}"
            WT_TOKEN_ESC="${WT_TOKEN_ESC//\"/\\\"}"
            if printf 'header = "Authorization: Bearer %s"\n' "${WT_TOKEN_ESC}" | \
                 curl -s -f --connect-timeout 10 --max-time 120 -X GET -K - "${WT_ENDPOINT}" > /dev/null 2>&1; then
                echo "      -> Watchtower update triggered successfully."
            else
                echo "      -> Failed to trigger Watchtower update."
            fi
            ;;
    esac
fi

echo "==========================================="
echo "  Build Complete!"
echo "  Image:    ${LATEST_TAG}"
echo "==========================================="
