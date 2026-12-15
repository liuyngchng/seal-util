#!/usr/bin/env bash
set -euo pipefail

# ────────────────────────────────────────────────────────────────
# seal-util 构建脚本 —— 构建 GLM-OCR 印章识别服务 Docker 镜像（CPU）
#
#   ./build/build.sh                 # 构建镜像（需联网下载模型/依赖）
#   ./build/build.sh --no-prune      # 构建成功后不清理悬空镜像
#   ./build/build.sh -x              # 输出详细构建日志
#
# 说明：
#   1. 模型 glm-ocr:q8_0(GGUF) 从 Ollama registry 下载（走国内可达 CDN，
#      不经过 HuggingFace），存到 models/，作为独立模型包离线分发，
#      运行时以目录挂载加载，不再打进镜像。
#   2. Ollama CPU 运行时二进制从官方镜像提取，剔除 CUDA/Vulkan/MLX。
#   3. 容器内外端口均为 20003。
# ────────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="1.0.0"
IMAGE="seal-util:${VERSION}"

cd "$SCRIPT_DIR"

usage() {
  cat <<'EOF'
用法: ./build/build.sh [参数...]

  -x | verbose       输出详细构建日志（--progress=plain）
  --no-prune         构建成功后不清理悬空镜像（默认清理）
  -h | --help        显示本帮助

代理参数（可选，不带 = 时继承环境变量 http_proxy/https_proxy/no_proxy，
仅构建期使用，不写入最终镜像）:
  http_proxy=<url>        设置 HTTP 代理
  https_proxy=<url>       设置 HTTPS 代理
  no_proxy=<url>          设置不走代理的地址列表

示例:
  ./build/build.sh
  ./build/build.sh http_proxy=http://proxy:8080 https_proxy=http://proxy:8080
EOF
}

PROGRESS=""
PRUNE=true
HTTP_PROXY_VAL=""
HTTPS_PROXY_VAL=""
NO_PROXY_VAL=""
for arg in "$@"; do
  case "$arg" in
    -x|verbose) PROGRESS="--progress=plain" ;;
    --no-prune) PRUNE=false ;;
    -h|--help|help) usage; exit 0 ;;
    http_proxy=*|HTTP_PROXY=*)   HTTP_PROXY_VAL="${arg#*=}" ;;
    https_proxy=*|HTTPS_PROXY=*) HTTPS_PROXY_VAL="${arg#*=}" ;;
    no_proxy=*|NO_PROXY=*)       NO_PROXY_VAL="${arg#*=}" ;;
    *) echo "WARNING: 未知参数 '$arg'，已忽略" ;;
  esac
done

# 不带 = 时继承环境变量（大写优先，与 Dockerfile ARG 命名一致）
HTTP_PROXY_VAL="${HTTP_PROXY_VAL:-${HTTP_PROXY:-${http_proxy:-}}}"
HTTPS_PROXY_VAL="${HTTPS_PROXY_VAL:-${HTTPS_PROXY:-${https_proxy:-}}}"
NO_PROXY_VAL="${NO_PROXY_VAL:-${NO_PROXY:-${no_proxy:-}}}"

# 自动补全 scheme（裸 IP:端口 → http://IP:端口）
add_scheme() {
  local v="$1"
  [[ -z "$v" || "$v" == *"://"* ]] && { printf '%s' "$v"; return; }
  printf 'http://%s' "$v"
}
HTTP_PROXY_VAL="$(add_scheme "$HTTP_PROXY_VAL")"
HTTPS_PROXY_VAL="$(add_scheme "$HTTPS_PROXY_VAL")"

# 仅构建期使用的代理导出（docker run 拉模型时传给容器内 ollama；不写进最终镜像）
export http_proxy="$HTTP_PROXY_VAL" https_proxy="$HTTPS_PROXY_VAL" no_proxy="$NO_PROXY_VAL"

if ! command -v docker &>/dev/null; then
  echo "ERROR: docker not found" >&2; exit 1
fi

# ── 1. 下载模型 GGUF（独立模型包，运行时挂载加载，不进镜像）─────
echo "=== [1/4] 准备 GLM-OCR 模型 (glm-ocr:q8_0) ==="
MODEL_DIR="$SCRIPT_DIR/models"
if [[ -f "$MODEL_DIR/manifests/registry.ollama.ai/library/glm-ocr/q8_0" ]]; then
  echo "  模型已存在，跳过下载。"
else
  echo "  从 Ollama registry 拉取 glm-ocr:q8_0 ..."
  mkdir -p "$MODEL_DIR"
  # --user $(id -u):$(id -g) 让模型以当前用户落盘，避免 root 属主导致后续
  # tar 打包时 Permission denied（此前 metadata/*.json 是 600 仅 root 可读）。
  # 容器内 ollama 直连 registry.ollama.ai，需显式注入代理（daemon 的代理
  # 只作用于 docker pull，不影响这里容器内进程）；用 -e 注入仅本次运行有效，
  # 不落盘、不进镜像。
  docker run --rm --entrypoint sh \
    --user "$(id -u):$(id -g)" \
    -e http_proxy="$http_proxy" \
    -e https_proxy="$https_proxy" \
    -e no_proxy="$no_proxy" \
    -e HTTP_PROXY="$http_proxy" \
    -e HTTPS_PROXY="$https_proxy" \
    -e NO_PROXY="$no_proxy" \
    -v "$MODEL_DIR:/models" \
    docker.m.daocloud.io/ollama/ollama:latest -c '
      export OLLAMA_MODELS=/models
      ollama serve >/tmp/olog 2>&1 &
      SVPID=$!
      sleep 3
      ollama pull glm-ocr:q8_0
      kill "$SVPID" 2>/dev/null || true
    ' 2>&1 | tail -20
fi

# ── 2. 提取 Ollama CPU 运行时（剔除 GPU 库，仍打进镜像）─────────
echo "=== [2/4] 提取 Ollama CPU 运行时 ==="
RT_DIR="$SCRIPT_DIR/.scratch"
if [[ ! -f "$RT_DIR/bin/ollama" ]]; then
  docker pull -q docker.m.daocloud.io/ollama/ollama:latest
  CID=$(docker create docker.m.daocloud.io/ollama/ollama:latest)
  mkdir -p "$RT_DIR/bin" "$RT_DIR/lib"
  docker cp "$CID:/usr/bin/ollama" "$RT_DIR/bin/ollama"
  docker cp "$CID:/lib/ollama" "$RT_DIR/lib/ollama"
  docker rm "$CID" >/dev/null
  # 剔除 GPU 专属目录（CPU-only 部署）
  rm -rf "$RT_DIR/lib/ollama/cuda_v12" \
         "$RT_DIR/lib/ollama/cuda_v13" \
         "$RT_DIR/lib/ollama/vulkan" \
         "$RT_DIR/lib/ollama/mlx_cuda_v13" \
         "$RT_DIR/lib/ollama/include"
  echo "  运行时提取完成：$(du -sh "$RT_DIR" | cut -f1)"
else
  echo "  运行时已存在，跳过。"
fi

# ── 3. 生成自签名证书（强制 HTTPS）──────────────────────────────
echo "=== [3/4] 生成自签名证书 ==="
"$SCRIPT_DIR/build/gen_cert.sh"
mkdir -p "$SCRIPT_DIR/certs"
# gen_cert.sh 已输出到 certs/，这里无需额外 staging

# ── 4. 构建镜像 ─────────────────────────────────────────────────
echo "=== [4/4] 构建镜像 $IMAGE ==="

# 代理以 --build-arg 传入 Dockerfile（ARG，非 ENV），构建期 apt/pip 走代理，
# 用完即删，不写入最终镜像。
DOCKER_BUILD_ARGS=()
if [[ -n "$HTTP_PROXY_VAL" || -n "$HTTPS_PROXY_VAL" ]]; then
  DOCKER_BUILD_ARGS=(
    --build-arg "HTTP_PROXY=$HTTP_PROXY_VAL"
    --build-arg "HTTPS_PROXY=$HTTPS_PROXY_VAL"
    --build-arg "NO_PROXY=$NO_PROXY_VAL"
  )
fi

docker buildx build --load \
  ${PROGRESS:+"$PROGRESS"} \
  "${DOCKER_BUILD_ARGS[@]}" \
  -t "$IMAGE" \
  -f "$SCRIPT_DIR/build/Dockerfile" \
  "$SCRIPT_DIR"

# ── 5. 清理悬空镜像 ─────────────────────────────────────────────
if $PRUNE; then
  docker image prune -f >/dev/null 2>&1 || true
fi

echo ""
echo "=== 构建完成 ==="
echo "  镜像: $IMAGE"
echo ""
echo "  运行:"
echo "    docker run -d --name seal-util -p 20003:20003 \\"
echo "      -v \$(pwd)/logs:/app/logs \\"
echo "      -v \$(pwd)/models:/opt/ollama/models \\"
echo "      $IMAGE"
echo "  测试:"
echo "    curl -k https://localhost:20003/health"
echo "    curl -k -X POST https://localhost:20003/parse -F 'file=@seal.png'"
echo "  日志:"
echo "    docker logs -f seal-util      # 控制台输出"
echo "    tail -f logs/server.log       # 文件日志（每日滚动，前一天 gzip）"
echo ""
echo "  交付（导出镜像 + 部署包）: ./build/delivery.sh"
