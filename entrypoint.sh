#!/usr/bin/env bash
# seal-util 容器入口：先起 Ollama(CPU) 再起 Flask，任一退出则整体退出。
set -euo pipefail

export OLLAMA_HOST="${OLLAMA_HOST:-127.0.0.1:11434}"
export OLLAMA_MODELS="${OLLAMA_MODELS:-/opt/ollama/models}"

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

echo "[entrypoint] starting Flask on :${PORT:-20003}"
exec python3 /app/app.py
