#!/usr/bin/env bash
set -euo pipefail

# ────────────────────────────────────────────────────────────────
# seal-util 交付脚本 —— 导出 Docker 镜像 + 打包模型 + 打包部署文件
#   ./build/delivery.sh
#
# 前置条件：已执行 ./build/build.sh 构建出 seal-util:1.0.0 镜像，
#           并下载了 models/ 模型目录。
# 产物（项目根目录）：
#   seal-util.1.0.0.<ts>.tar.gz           — Docker 镜像归档（不含模型）
#   seal-util.models.1.0.0.<ts>.tar       — 模型归档（独立交付，解压得 models/）
#   seal-util-deploy-config.1.0.0.<ts>.tar.gz — 部署脚本 + 文档
# ────────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="1.0.0"
IMAGE_NAME="seal-util"
FULL_TAG="${IMAGE_NAME}:${VERSION}"

if ! docker image inspect "$FULL_TAG" &>/dev/null; then
  echo "ERROR: 镜像 $FULL_TAG 不存在，请先执行 ./build/build.sh" >&2
  exit 1
fi

MODEL_DIR="$SCRIPT_DIR/models"
if [[ ! -f "$MODEL_DIR/manifests/registry.ollama.ai/library/glm-ocr/q8_0" ]]; then
  echo "ERROR: 模型目录 $MODEL_DIR 不存在，请先执行 ./build/build.sh 下载模型" >&2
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

# ── 打包模型（独立归档，运行时挂载加载）─────────────────────────
# 命名与镜像归档保持一致风格：解压后得到 models/ 目录，与 deploy/ 同级，
# 部署脚本（deploy/deploy.sh 等）据此 -v 挂载加载。
# q8_0 量化权重已近似高熵数据，gzip 压缩率极低（~6%），故直接用 tar 不打 gzip。
MODEL_BASENAME="${IMAGE_NAME}.models.${VERSION}"
MODEL_FILE="$SCRIPT_DIR/${MODEL_BASENAME}.${EXPORT_TS}.tar"
find "$SCRIPT_DIR" -maxdepth 1 -type f -name "${IMAGE_NAME}.models.*.tar" -delete -print || true

echo ""
echo "=== 打包模型 ==="
tar -cf "$MODEL_FILE" -C "$SCRIPT_DIR" models
ls -lh "$MODEL_FILE"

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
echo " 模型归档: $MODEL_FILE"
echo " 部署包:   $DEPLOY_FILE"
echo "============================================"
