#!/usr/bin/env bash
set -euo pipefail

# ────────────────────────────────────────────────────────────────
# 部署 seal-util 容器（网桥模式，llm_net，端口 20003）
#
#   ./deploy/deploy.sh
#
# 说明：
#   - 复用 llm_net 网桥，容器名 seal-util 注册到网桥，供网桥内其他容器访问。
#   - 容器内外端口均 20003。
# ────────────────────────────────────────────────────────────────

CONTAINER="seal-util"
SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="1.0.0"
IMAGE="seal-util:$VERSION"

# 探测宿主机资源，默认分配一半 CPU/内存给本服务
source "$SCRIPT_DIR/deploy/common.sh"

if ! docker image inspect "$IMAGE" &>/dev/null; then
  echo "错误：镜像 $IMAGE 不存在，请先执行 ./build/build.sh"
  exit 1
fi

# 创建/复用 llm_net
if ! docker network inspect llm_net >/dev/null 2>&1; then
  echo "创建 llm_net 网桥"
  docker network create --driver bridge llm_net
fi

# 幂等重建容器
docker stop "$CONTAINER" 2>/dev/null || true
docker rm "$CONTAINER" 2>/dev/null || true

echo -e "\033[1;31m资源分配：宿主机 ${TOTAL_CPUS} 核 / 可用内存 ${MEM_AVAIL_GB}GB，本服务分配 ${CPUS_HALF} 核\033[0m"
if [[ -n "${MEM_HALF_MB:-}" && "$MEM_HALF_MB" != "0" ]]; then
  echo -e "          \033[1;31m内存上限 ${MEM_HALF_GB}GB，OLLAMA_NUM_PARALLEL=${NUM_PARALLEL}\033[0m"
else
  echo -e "          \033[1;31m不限制内存，OLLAMA_NUM_PARALLEL=${NUM_PARALLEL}\033[0m"
fi

MEM_ARGS=()
if [[ "${MEM_HALF_MB:-0}" != "0" ]]; then
  MEM_ARGS=(--memory "${MEM_HALF_MB}m")
fi

# 模型已从镜像分离：部署前先确认 models/ 已下载，再挂载进容器。
MODEL_DIR="$SCRIPT_DIR/models"
if [[ ! -f "$MODEL_DIR/manifests/registry.ollama.ai/library/glm-ocr/q8_0" ]]; then
  echo "错误：未找到模型目录 $MODEL_DIR，请先在联网环境执行 ./build/build.sh 下载模型" >&2
  exit 1
fi

echo "正在创建容器 $CONTAINER ..."
mkdir -p "$SCRIPT_DIR/logs"
docker run -dit --name "$CONTAINER" \
  --restart unless-stopped \
  --network llm_net \
  --cpus "$CPUS_HALF" \
  "${MEM_ARGS[@]}" \
  -e OLLAMA_NUM_PARALLEL="$NUM_PARALLEL" \
  -v "$SCRIPT_DIR/logs:/app/logs" \
  -v "$MODEL_DIR:/opt/ollama/models" \
  -p 20003:20003 \
  "$IMAGE"

echo "容器 $CONTAINER 已启动"
docker ps | grep "$CONTAINER" --color=always || true

echo -e "\n\033[1;32m══════════════════════════════════════════════════════════════\033[0m"
echo -e "\033[1;32m  访问地址（宿主机 / llm_net 网桥内，HTTPS 自签证书）：        \033[0m"
echo -e "\033[1;32m      https://localhost:20003/health                          \033[0m"
echo -e "\033[1;32m      https://seal-util:20003/health （网桥内）               \033[0m"
echo -e "\033[1;32m  注意：证书为自签名（SAN: localhost,seal-util），需 -k       \033[0m"
echo -e "\033[1;32m      curl -k https://localhost:20003/health                  \033[0m"
echo -e "\033[1;32m══════════════════════════════════════════════════════════════\033[0m\n"

docker logs -f "$CONTAINER"
