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

if ! docker image inspect "$IMAGE" &>/dev/null; then
  echo "错误：镜像 $IMAGE 不存在，请先执行 ./build/build.sh"
  exit 1
fi

docker stop "$CONTAINER" 2>/dev/null || true
docker rm "$CONTAINER" 2>/dev/null || true

echo "正在创建容器 $CONTAINER (--network host) ..."
docker run -dit --name "$CONTAINER" \
  --restart unless-stopped \
  --network host \
  -e PORT="$PORT" \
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
