#!/usr/bin/env bash
# seal-util 容器入口：先起 Ollama(CPU) 再起 Flask，任一退出则整体退出。
set -euo pipefail

export OLLAMA_HOST="${OLLAMA_HOST:-127.0.0.1:11434}"
export OLLAMA_MODELS="${OLLAMA_MODELS:-/opt/ollama/models}"

# 强制 HTTPS：启动前先校验证书
: "${TLS_CERT_FILE:?FATAL: TLS_CERT_FILE 未设置}"
: "${TLS_KEY_FILE:?FATAL: TLS_KEY_FILE 未设置}"
[[ -f "$TLS_CERT_FILE" ]] || { echo "FATAL: 证书文件不存在: $TLS_CERT_FILE"; exit 1; }
[[ -f "$TLS_KEY_FILE" ]] || { echo "FATAL: 私钥文件不存在: $TLS_KEY_FILE"; exit 1; }

mkdir -p /opt/ollama

echo "[entrypoint] starting ollama (CPU)..."
/usr/bin/ollama serve >/opt/ollama/ollama.log 2>&1 &
OLLAMA_PID=$!

cleanup() {
  echo "[entrypoint] shutting down..."
  kill "$OLLAMA_PID" 2>/dev/null || true
  wait "$OLLAMA_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# 等待 ollama 就绪
echo "[entrypoint] waiting for ollama..."
for _ in $(seq 1 120); do
  if curl -sf "http://${OLLAMA_HOST}/api/version" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
curl -sf "http://${OLLAMA_HOST}/api/version" >/dev/null 2>&1 || {
  echo "[entrypoint] ERROR: ollama failed to start"; exit 1;
}
echo "[entrypoint] ollama ready: $(curl -s http://${OLLAMA_HOST}/api/version)"

# 确保模型存在（离线镜像内已内置，此处仅打印信息）
echo "[entrypoint] available models:"
/usr/bin/ollama list 2>&1 || true

echo "[entrypoint] starting Flask (HTTPS) on :${PORT:-20003}"
# gunicorn：单 worker 多线程（gthread），与 Flask threaded=True 语义一致但线程数可控；
# 原生 --certfile/--keyfile 提供 TLS，满足强制 HTTPS 约束。
exec python3 -m gunicorn app:app \
  --bind "0.0.0.0:${PORT:-20003}" \
  --workers "${WORKERS:-1}" \
  --worker-class gthread \
  --threads "${THREADS:-8}" \
  --certfile "$TLS_CERT_FILE" \
  --keyfile "$TLS_KEY_FILE" \
  --timeout 600 \
  --graceful-timeout 30 \
  --error-logfile -
