# syntax=docker/dockerfile:1
# ================================================================
# seal-util — GLM-OCR 印章识别服务（CPU 精简版，端口 20003）
#
# 架构：
#   Ollama(CPU / llama.cpp) 加载 GLM-OCR GGUF(q8_0) 模型
#   + Flask 服务(seal-util) 做红章定位裁剪 + 调用 Ollama 识别
#
# 全程离线：Python 依赖在构建期下载进镜像；模型(GGUF)在构建期下载到
# models/，作为独立包离线分发，运行时以目录挂载加载（不进镜像）。
#
# 构建：
#   ./build/build.sh          # 联网构建（模型下载到 models/，运行时挂载）
#
# 运行（容器内外端口均 20003）：
#   docker run -d --name seal-util -p 20003:20003 \
#     -v $PWD/models:/opt/ollama/models \
#     seal-util:1.0.0
#
# 说明：GLM-OCR 是 VLM，CPU 推理较慢（单张印章约数秒~数十秒），
#       建议服务器预留 >=16GB 内存；首次请求加载模型到内存。
# ================================================================

# ── 运行基础镜像 ────────────────────────────────────────────────
FROM python:3.12-slim

# 代理仅构建期使用：由 build.sh 通过 --build-arg 传入（ARG，非 ENV，不写入最终镜像）。
# apt/pip 用完即删/仅本层生效，确保代理信息不会残留在交付镜像里。
ARG HTTP_PROXY=""
ARG HTTPS_PROXY=""
ARG NO_PROXY=""
ARG http_proxy="$HTTP_PROXY"
ARG https_proxy="$HTTPS_PROXY"
ARG no_proxy="$NO_PROXY"

# 时区/基础环境
ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 系统依赖：libgomp1 供 ggml CPU 运行时使用；libgl1/libglib2.0 供 opencv
RUN if [ -n "$HTTP_PROXY" ]; then \
        echo 'Acquire::http::Proxy "'$HTTP_PROXY'";' > /etc/apt/apt.conf.d/01proxy; \
    fi; \
    if [ -n "$HTTPS_PROXY" ]; then \
        echo 'Acquire::https::Proxy "'$HTTPS_PROXY'";' >> /etc/apt/apt.conf.d/01proxy; \
    fi; \
    sed -i 's/deb.debian.org/mirrors.tuna.tsinghua.edu.cn/g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true \
    && apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 \
        libglib2.0-0 \
        libgl1 \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/apt/apt.conf.d/01proxy

# ── Python 依赖（用清华源加速，构建期下载）────────────────────
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN if [ -n "$http_proxy" ]; then \
        export http_proxy="$http_proxy"; \
        export https_proxy="$https_proxy"; \
        export no_proxy="$no_proxy"; \
    fi; \
    pip install --no-cache-dir \
        -i https://pypi.tuna.tsinghua.edu.cn/simple \
        -r /app/requirements.txt

# ── Ollama CPU 运行时（已剔除 CUDA/Vulkan/MLX，纯 CPU）────────
# 注意：ollama 按相对二进制位置的 ../lib/ollama 搜索 CPU 推理库。
# 二进制放 /usr/bin/ollama，库放 /usr/lib/ollama（已验证）。
COPY .scratch/bin/ollama /usr/bin/ollama
COPY .scratch/lib/ollama /usr/lib/ollama
RUN chmod +x /usr/bin/ollama

# ── GLM-OCR 模型（GGUF q8_0）：已从镜像分离 ────────────────────
# 模型不再打进镜像，运行时由宿主机目录挂载到 /opt/ollama/models
#（OLLAMA_MODELS 指向该目录，部署脚本 / 手动运行负责挂载）。

# ── 服务代码 ───────────────────────────────────────────────────
COPY app.py /app/app.py
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# ── 自签名证书（强制 HTTPS，构建期由 gen_cert.sh 生成）────────
# 无证书时服务直接退出，不回退 HTTP。
COPY certs/cert.pem certs/key.pem /app/certs/
ENV TLS_CERT_FILE=/app/certs/cert.pem \
    TLS_KEY_FILE=/app/certs/key.pem

# Ollama 运行时搜索 CPU 库的目录
ENV OLLAMA_MODELS=/opt/ollama/models \
    OLLAMA_HOST=127.0.0.1:11434 \
    OLLAMA_KEEP_ALIVE=-1 \
    OLLAMA_NUM_PARALLEL=2 \
    PORT=20003 \
    LOG_DIR=/app/logs \
    WORKERS=1 \
    THREADS=8

# 日志目录（宿主机可挂载 ./logs 到这里，避免日志随容器销毁）
RUN mkdir -p /app/logs

# 显式声明端口（容器内外均 20003）
EXPOSE 20003

# 健康检查：Flask /health（HTTPS，自签证书需 -k）
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD curl -sfk https://127.0.0.1:20003/health || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
