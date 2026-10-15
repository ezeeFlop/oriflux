#!/bin/bash

# Oriflux — Portainer deployment script (pattern: cliphaven/neokanban).
# Builds the single multi-arch api image (3 entrypoints), pushes it to the
# registry, and triggers the Portainer stack webhook for redeploy.
#
# Usage:
#   ./deploy-portainer.sh [options]
#
# Options:
#   --no-push     Build only (validation), skip push and deploy
#   --no-deploy   Push but don't trigger the Portainer webhook
#   --no-cache    Build without Docker cache
#   --verify-only Recheck an existing deployment (requires BUILD_ID)
#   --tag TAG     Image tag (default: latest)
#   --help        Show this help
#
# Environment:
#   REGISTRY           registry URL       (default: registry.sponge-theory.dev)
#   TARGET_PLATFORM    build platforms    (default: linux/amd64,linux/arm64 —
#                      x86 nodes + the DGX Spark arm64 node)
#   BUILDX_BUILDER     buildx builder     (default: oriflux-multiarch)
#   PORTAINER_WEBHOOK  stack webhook URL — required to deploy. Never committed
#                      (public repo): export it, or put it in deploy/.env
#                      (gitignored), which this script sources if present.

set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'

REGISTRY=${REGISTRY:-"registry.sponge-theory.dev"}
TARGET_PLATFORM=${TARGET_PLATFORM:-"linux/amd64,linux/arm64"}
BUILDX_BUILDER=${BUILDX_BUILDER:-"oriflux-multiarch"}
# Load local, gitignored overrides (PORTAINER_WEBHOOK lives there, never in git).
ENV_FILE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/.env"
[ -f "${ENV_FILE}" ] && . "${ENV_FILE}"
PORTAINER_WEBHOOK=${PORTAINER_WEBHOOK:-}
MAX_RETRIES=${MAX_RETRIES:-5}

DO_PUSH="true"; DO_DEPLOY="true"; NO_CACHE=""; TAG=${TAG:-"latest"}
VERIFY_ONLY="false"

while [[ $# -gt 0 ]]; do
    case $1 in
        --help|-h) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        --no-push) DO_PUSH="false"; shift ;;
        --no-deploy) DO_DEPLOY="false"; shift ;;
        --no-cache) NO_CACHE="--no-cache"; shift ;;
        --verify-only) VERIFY_ONLY="true"; shift ;;
        --tag) TAG="$2"; shift 2 ;;
        *) echo -e "${RED}Unknown option: $1${NC}"; exit 1 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "${SCRIPT_DIR}")"
API_DIR="${REPO_ROOT}/api"

if [ ! -f "${API_DIR}/Dockerfile" ]; then
    echo -e "${RED}Error: ${API_DIR}/Dockerfile not found${NC}"
    exit 1
fi

APP_VERSION=$(grep -m1 '^version = ' "${API_DIR}/pyproject.toml" | sed 's/version = "\(.*\)"/\1/' 2>/dev/null || echo "0.1.0")
GIT_COMMIT=$(git -C "${REPO_ROOT}" rev-parse --short HEAD 2>/dev/null || echo "unknown")
IMAGE="${REGISTRY}/oriflux-api"
if [ "$VERIFY_ONLY" = "true" ] && [ -z "${BUILD_ID:-}" ]; then
    echo "BUILD_ID required for --verify-only"; exit 1
fi
BUILD_ID=${BUILD_ID:-"$(date -u +%Y%m%dT%H%M%SZ)-${GIT_COMMIT}"}
[[ "$BUILD_ID" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "Invalid BUILD_ID"; exit 1; }
export BUILD_ID PORTAINER_WEBHOOK
export ORIFLUX_DEPLOY_SSH=${ORIFLUX_DEPLOY_SSH:-spt-node3}
export ORIFLUX_VERIFY_API=${ORIFLUX_VERIFY_API:-https://api.oriflux.sponge-theory.dev}
export ORIFLUX_VERIFY_INGEST=${ORIFLUX_VERIFY_INGEST:-https://in.oriflux.sponge-theory.dev}
export ORIFLUX_VERIFY_WEB=${ORIFLUX_VERIFY_WEB:-https://app.oriflux.sponge-theory.dev}
export ORIFLUX_VERIFY_LANDING=${ORIFLUX_VERIFY_LANDING:-https://oriflux.sponge-theory.dev}
export ORIFLUX_ANNOTATE_KEY=${ORIFLUX_ANNOTATE_KEY:-}
export ORIFLUX_ANNOTATE_PROJECT=${ORIFLUX_ANNOTATE_PROJECT:-}
export ORIFLUX_ANNOTATE_URL=${ORIFLUX_ANNOTATE_URL:-https://api.oriflux.sponge-theory.dev}
if [ "$VERIFY_ONLY" = "true" ]; then
    python3 "$SCRIPT_DIR/verify-rollout.py" --build-id "$BUILD_ID"
    echo "Existing rollout verified. No image push or webhook request."
    exit 0
fi
if [ "$DO_PUSH" = "true" ] && [ "$DO_DEPLOY" = "true" ]; then
    [ -n "$PORTAINER_WEBHOOK" ] || { echo "PORTAINER_WEBHOOK required"; exit 1; }
    python3 "$SCRIPT_DIR/verify-rollout.py" --preflight
fi

echo -e "${GREEN}Oriflux — Portainer deployment${NC}"
echo "  Registry:  ${REGISTRY}"
echo "  Image:     ${IMAGE}:${TAG} (+ :${APP_VERSION})"
echo "  Platforms: ${TARGET_PLATFORM}"
echo "  Build:     ${BUILD_ID}"
echo "  Push: ${DO_PUSH} | Deploy: ${DO_DEPLOY}"
echo ""

# Multi-arch builds require buildx and must be pushed directly to the
# registry — they cannot be loaded into the local image store.
if ! docker buildx inspect "${BUILDX_BUILDER}" &>/dev/null; then
    echo "Creating buildx builder '${BUILDX_BUILDER}'..."
    docker buildx create --name "${BUILDX_BUILDER}" --driver docker-container --use
else
    docker buildx use "${BUILDX_BUILDER}"
fi

WEB_IMAGE="${REGISTRY}/oriflux-web"
WEB_DIR="${REPO_ROOT}/web"
LANDING_IMAGE="${REGISTRY}/oriflux-landing"
LANDING_DIR="${REPO_ROOT}/landing"

if [ "${DO_PUSH}" = "true" ]; then
    echo -e "${CYAN}Building + pushing ${IMAGE} for ${TARGET_PLATFORM}...${NC}"
    attempt=1; delay=10
    until docker buildx build \
            --platform "${TARGET_PLATFORM}" \
            --build-arg BUILD_ID="${BUILD_ID}" \
            ${NO_CACHE} \
            --push \
            -f "${API_DIR}/Dockerfile" \
            -t "${IMAGE}:${TAG}" \
            -t "${IMAGE}:${APP_VERSION}" \
            "${API_DIR}"; do
        if [ ${attempt} -ge ${MAX_RETRIES} ]; then
            echo -e "${RED}✗ build/push failed after ${MAX_RETRIES} attempts${NC}"; exit 1
        fi
        attempt=$((attempt + 1))
        echo -e "${YELLOW}⚠ build/push failed, retrying in ${delay}s (attempt ${attempt}/${MAX_RETRIES})${NC}"
        sleep ${delay}; delay=$(( delay * 2 > 60 ? 60 : delay * 2 ))
    done
    echo -e "${GREEN}✓ pushed ${IMAGE}:${TAG}${NC}"

    echo -e "${CYAN}Building + pushing ${WEB_IMAGE} for ${TARGET_PLATFORM}...${NC}"
    docker buildx build \
        --platform "${TARGET_PLATFORM}" \
            --build-arg BUILD_ID="${BUILD_ID}" \
        ${NO_CACHE} \
        --push \
        -f "${WEB_DIR}/Dockerfile" \
        -t "${WEB_IMAGE}:${TAG}" \
        -t "${WEB_IMAGE}:${APP_VERSION}" \
        "${REPO_ROOT}"
    echo -e "${GREEN}✓ pushed ${WEB_IMAGE}:${TAG}${NC}"

    echo -e "${CYAN}Building + pushing ${LANDING_IMAGE} for ${TARGET_PLATFORM}...${NC}"
    docker buildx build \
        --platform "${TARGET_PLATFORM}" \
            --build-arg BUILD_ID="${BUILD_ID}" \
        ${NO_CACHE} \
        --push \
        --build-arg PUBLIC_LIVE_DEMO_URL="${PUBLIC_LIVE_DEMO_URL:-}" \
        -f "${LANDING_DIR}/Dockerfile" \
        -t "${LANDING_IMAGE}:${TAG}" \
        -t "${LANDING_IMAGE}:${APP_VERSION}" \
        "${REPO_ROOT}"
    echo -e "${GREEN}✓ pushed ${LANDING_IMAGE}:${TAG}${NC}"
else
    echo -e "${CYAN}Building ${IMAGE} for ${TARGET_PLATFORM} (no push)...${NC}"
    docker buildx build \
        --platform "${TARGET_PLATFORM}" \
            --build-arg BUILD_ID="${BUILD_ID}" \
        ${NO_CACHE} \
        -f "${API_DIR}/Dockerfile" \
        -t "oriflux-api:${APP_VERSION}" \
        "${API_DIR}"
    echo -e "${GREEN}✓ build validated${NC}"
fi

if [ "${DO_PUSH}" = "true" ] && [ "${DO_DEPLOY}" = "true" ]; then
    python3 "$SCRIPT_DIR/notify-deploy.py" webhook
    python3 "$SCRIPT_DIR/verify-rollout.py" --build-id "$BUILD_ID"
    # Only a verified rollout can create a release annotation. Separate ofx_ann_ key.
    python3 "$SCRIPT_DIR/notify-deploy.py" annotation || echo "Annotation failed; rollout is verified."
fi

echo -e "${GREEN}Done.${NC}"
