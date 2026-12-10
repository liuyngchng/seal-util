#!/usr/bin/env bash
set -euo pipefail

# ────────────────────────────────────────────────────────────────
# seal-util 交付脚本 —— 导出 Docker 镜像 + 打包部署文件
#   ./build/delivery.sh
#
# 前置条件：已执行 ./build/build.sh 构建出 seal-util:1.0.0 镜像。
# 产物：镜像 tar.gz + 部署配置包，输出到项目根目录。
# ────────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="1.0.0"
IMAGE_NAME="seal-util"
FULL_TAG="${IMAGE_NAME}:${VERSION}"

if ! docker image inspect "$FULL_TAG" &>/dev/null; then
  echo "ERROR: 镜像 $FULL_TAG 不存在，请先执行 ./build/build.sh" >&2
  exit 1
fi

EXPORT_TS="$(date +%Y%m%d%H%M%S)"

# ── 导出镜像 ────────────────────────────────────────────────────
echo "=== 导出 Docker 镜像 ==="
find "$SCRIPT_DIR" -maxdepth 1 -type f \
  \( -name "${IMAGE_NAME}.${VERSION}.*.tar" -o -name "${IMAGE_NAME}.${VERSION}.*.tar.gz" \) \
  -delete -print || true

TAR_FILE="$SCRIPT_DIR/${IMAGE_NAME}.${VERSION}.${EXPORT_TS}.tar"
echo "[export] docker save $FULL_TAG -> $TAR_FILE"
docker save "$FULL_TAG" -o "$TAR_FILE"
ls -lh "$TAR_FILE"
gzip -f "$TAR_FILE"
echo "[export] ${TAR_FILE}.gz"
ls -lh "${TAR_FILE}.gz"

# ── 打包部署文件 ────────────────────────────────────────────────
DEPLOY_BASENAME="${IMAGE_NAME}-deploy-config.${VERSION}"
DEPLOY_FILE="$SCRIPT_DIR/${DEPLOY_BASENAME}.${EXPORT_TS}.tar.gz"
find "$SCRIPT_DIR" -maxdepth 1 -type f -name "${IMAGE_NAME}-deploy-config.*.tar.gz" -delete -print || true

echo ""
echo "=== 打包部署文件 ==="
tar -czf "$DEPLOY_FILE" \
  -C "$SCRIPT_DIR" \
  deploy/deploy.sh \
  deploy/deploy-host.sh \
  deploy/common.sh \
  README.md \
  API.md
ls -lh "$DEPLOY_FILE"

echo ""
echo "============================================"
echo " 交付完成: $FULL_TAG"
echo " 镜像归档: ${TAR_FILE}.gz"
echo " 部署包:   $DEPLOY_FILE"
echo "============================================"
