#!/usr/bin/env bash
set -euo pipefail

# ────────────────────────────────────────────────────────────────
# 部署 seal-util 容器（host 网络模式，端口 20003）
#
#   ./deploy/deploy-host.sh
#
# 说明：
#   - --network host：容器与宿主机共享网络栈，端口即宿主机 20003。
#   - Linux 有效；Docker Desktop(Windows/macOS) 不支持 host 模式。
# ────────────────────────────────────────────────────────────────

CONTAINER="seal-util"
SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="1.0.0"
IMAGE="seal-util:$VERSION"
PORT="${PORT:-20003}"

# 探测宿主机资源，默认分配一半 CPU 给本服务。
# 注意：host 网络模式下 Docker 不隔离 CPU（--cpus 会被忽略），
# 因此 NUM_PARALLEL 按「总核数一半」推导，实际用核由 llama.cpp 自行收敛。
source "$SCRIPT_DIR/deploy/common.sh"

if ! docker image inspect "$IMAGE" &>/dev/null; then
  echo "错误：镜像 $IMAGE 不存在，请先执行 ./build/build.sh"
  exit 1
fi

docker stop "$CONTAINER" 2>/dev/null || true
docker rm "$CONTAINER" 2>/dev/null || true

echo -e "\033[1;31m资源分配：宿主机 ${TOTAL_CPUS} 核 / 可用内存 ${MEM_AVAIL_GB}GB，本服务并发 OLLAMA_NUM_PARALLEL=${NUM_PARALLEL}（host 模式不限制 CPU 配额）\033[0m"

# 模型已从镜像分离：部署前先确认 models/ 已下载，再挂载进容器。
MODEL_DIR="$SCRIPT_DIR/models"
if [[ ! -f "$MODEL_DIR/manifests/registry.ollama.ai/library/glm-ocr/q8_0" ]]; then
  echo "错误：未找到模型目录 $MODEL_DIR，请先在联网环境执行 ./build/build.sh 下载模型" >&2
  exit 1
fi

echo "正在创建容器 $CONTAINER (--network host) ..."
mkdir -p "$SCRIPT_DIR/logs"
docker run -dit --name "$CONTAINER" \
  --restart unless-stopped \
  --network host \
  -e PORT="$PORT" \
  -e OLLAMA_NUM_PARALLEL="$NUM_PARALLEL" \
  -v "$SCRIPT_DIR/logs:/app/logs" \
  -v "$MODEL_DIR:/opt/ollama/models" \
  "$IMAGE"

echo "容器 $CONTAINER 已启动"
docker ps | grep "$CONTAINER" --color=always || true

echo -e "\n\033[1;32m══════════════════════════════════════════════════════════════\033[0m"
echo -e "\033[1;32m  host 网络模式访问地址（HTTPS 自签证书）：                  \033[0m"
echo -e "\033[1;32m      https://localhost:${PORT}/health                       \033[0m"
echo -e "\033[1;32m  注意：证书为自签名（SAN: localhost,seal-util），需 -k      \033[0m"
echo -e "\033[1;32m      curl -k https://localhost:${PORT}/health               \033[0m"
echo -e "\033[1;32m══════════════════════════════════════════════════════════════\033[0m\n"

docker logs -f "$CONTAINER"
