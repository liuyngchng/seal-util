#!/usr/bin/env python3
"""seal-util — 印章识别服务（GLM-OCR，CPU 精简版）。

对外端口 20003。内部起一个 Ollama（CPU / llama.cpp）加载 GLM-OCR GGUF 模型，
Flask 提供 HTTP 接口：接收整页文档/图片，定位红色印章区域 → 裁剪 → GLM-OCR
识别环形/中心文字，返回印章文字。

依赖（全部为 CPU、无 PyTorch / 无 GPU）：
    flask  opencv-python-headless  numpy  pillow  requests  pymupdf

环境变量（均已内置默认值，无需配置即可离线运行）：
    PORT              Flask 对外端口          默认 20003
    OLLAMA_HOST       Ollama 内部地址         默认 127.0.0.1:11434
    OLLAMA_MODELS     Ollama 模型目录         默认 /opt/ollama/models
    GLM_OCR_MODEL     Ollama 模型名           默认 glm-ocr:q8_0
    SEAL_MIN_AREA     印章最小面积(像素)       默认 300
    GLM_NUM_PREDICT   单次识别最大 token 数     默认 512
"""

from __future__ import annotations

import base64
import io
import os
import sys
import time
from typing import List, Optional

import cv2
import numpy as np
import requests
from flask import Flask, jsonify, request
from PIL import Image

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
PORT = int(os.environ.get("PORT", "20003"))
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
OLLAMA_MODELS = os.environ.get("OLLAMA_MODELS", "/opt/ollama/models")
GLM_OCR_MODEL = os.environ.get("GLM_OCR_MODEL", "glm-ocr:q8_0")
SEAL_MIN_AREA = int(os.environ.get("SEAL_MIN_AREA", "300"))
GLM_NUM_PREDICT = int(os.environ.get("GLM_NUM_PREDICT", "512"))
SEAL_PROMPT = "Text Recognition:"
TLS_CERT_FILE = os.environ.get("TLS_CERT_FILE", "")
TLS_KEY_FILE = os.environ.get("TLS_KEY_FILE", "")

OLLAMA_BASE = f"http://{OLLAMA_HOST}"

app = Flask(__name__)
# 关闭 Werkzeug 的终端颜色探测，避免 docker logs 里出现 ^[[... 控制码
import flask.cli
flask.cli.show_server_banner = lambda *a, **k: None  # 同时去掉启动 banner 噪音


# ---------------------------------------------------------------------------
# 印章检测（红色像素 → 连通域 → 邻近合并）
# ---------------------------------------------------------------------------
def detect_red_seals(img_bgr: np.ndarray, min_area: int = SEAL_MIN_AREA) -> List[dict]:
    """在整页 BGR 图像中定位红色印章区域，返回 [{x,y,w,h,area}, ...]（按面积降序）。"""
    h, w = img_bgr.shape[:2]
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    m1 = cv2.inRange(hsv, (0, 50, 50), (10, 255, 255))
    m2 = cv2.inRange(hsv, (160, 50, 50), (180, 255, 255))
    mask = cv2.bitwise_or(m1, m2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))

    n, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    boxes: List[list] = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if int(area) < min_area:
            continue
        boxes.append([int(x), int(y), int(bw), int(bh), int(area)])

    if not boxes:
        return []

    boxes.sort(key=lambda b: b[4], reverse=True)

    # 合并相邻连通域（环形文字与中心文字、以及断裂的圆弧）
    merged: List[list] = []
    for b in boxes:
        x, y, bw, bh, area = b
        placed = False
        for m in merged:
            mx, my, mw, mh, ma = m
            gap = 0.25 * max(mw, mh, bw, bh)
            if (x >= mx - gap and y >= my - gap
                    and x + bw <= mx + mw + gap and y + bh <= my + mh + gap):
                nx2 = max(mx + mw, x + bw)
                ny2 = max(my + mh, y + bh)
                m[0] = min(m[0], x)
                m[1] = min(m[1], y)
                m[2] = nx2 - m[0]
                m[3] = ny2 - m[1]
                m[4] += area
                placed = True
                break
        if not placed:
            merged.append([x, y, bw, bh, area])

    return [
        {"x": m[0], "y": m[1], "w": m[2], "h": m[3], "area": m[4]}
        for m in merged
    ]


def crop_seal(img_bgr: np.ndarray, box: dict, pad_ratio: float = 0.12) -> np.ndarray:
    """按检测框裁剪并加边距。"""
    h, w = img_bgr.shape[:2]
    x, y, bw, bh = box["x"], box["y"], box["w"], box["h"]
    pad = int(pad_ratio * max(bw, bh))
    x1, y1 = max(0, x - pad), max(0, y - pad)
    x2, y2 = min(w, x + bw + pad), min(h, y + bh + pad)
    return img_bgr[y1:y2, x1:x2], (x1, y1, x2, y2)


# ---------------------------------------------------------------------------
# Ollama 客户端（内部 HTTP）
# ---------------------------------------------------------------------------
def _img_to_b64(img_bgr: np.ndarray) -> str:
    """BGR ndarray → JPEG base64（GLM-OCR 输入）。"""
    ok, buf = cv2.imencode(".jpg", img_bgr)
    if not ok:
        raise ValueError("failed to encode image to JPEG")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def _wait_ollama(timeout: float = 120.0) -> None:
    """等待 Ollama 就绪（首次加载模型前会用到）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(f"{OLLAMA_BASE}/api/version", timeout=3)
            if r.status_code == 200:
                return
        except requests.exceptions.RequestException:
            pass
        time.sleep(1)
    raise TimeoutError(f"Ollama at {OLLAMA_HOST} not ready after {timeout}s")


def glm_ocr(image_bgr: np.ndarray) -> str:
    """调用 GLM-OCR 识别单张图片，返回文本。"""
    payload = {
        "model": GLM_OCR_MODEL,
        "prompt": SEAL_PROMPT,
        "images": [_img_to_b64(image_bgr)],
        "stream": False,
        "options": {
            "num_predict": GLM_NUM_PREDICT,
            "temperature": 0,
        },
    }
    r = requests.post(
        f"{OLLAMA_BASE}/api/generate",
        json=payload,
        timeout=int(os.environ.get("GLM_TIMEOUT", "300")),
    )
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"ollama error: {data['error']}")
    return (data.get("response") or "").strip()


def _split_seal_text(text: str) -> List[str]:
    """把模型输出的多行文本清洗为行列表（对齐 doc-util 的 seal_text 语义）。"""
    lines = [ln.strip() for ln in text.splitlines()]
    return [ln for ln in lines if ln]


# ---------------------------------------------------------------------------
# 图片加载（支持 multipart file / JSON base64 / JSON 路径）
# ---------------------------------------------------------------------------
def _load_image_bgr() -> Optional[np.ndarray]:
    """从请求中解析出一张图片（BGR ndarray）。"""
    # 1) multipart/form-data: file 字段
    if "file" in request.files:
        raw = request.files["file"].read()
        if raw[:5] == b"%PDF-":
            return _pdf_first_page_bgr(raw)
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

    data = request.get_json(silent=True) or {}

    # 2) JSON: image 字段（纯 base64 或 data URI）
    for key in ("image", "images", "file", "base64"):
        val = data.get(key)
        if isinstance(val, list) and val:
            val = val[0]
        if not isinstance(val, str) or not val:
            continue
        if val.startswith("data:image"):
            val = val.split(",", 1)[1]
        if val.startswith("http://") or val.startswith("https://"):
            raise ValueError("远程 URL 输入不支持（离线运行），请上传文件或 base64")
        # 本地路径
        if os.path.isfile(val):
            raw = open(val, "rb").read()
        else:
            try:
                raw = base64.b64decode(val)
            except Exception:
                raw = val.encode("utf-8")
        if raw[:5] == b"%PDF-":
            return _pdf_first_page_bgr(raw)
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

    raise ValueError("未提供图片（multipart file 或 JSON image/base64/file）")


def _pdf_first_page_bgr(pdf_bytes: bytes) -> np.ndarray:
    """PDF → 第一页（或首页）BGR 图像。印章识别场景一般取首页。"""
    import pymupdf  # type: ignore

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    page = doc[0]
    pix = page.get_pixmap(dpi=200)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    doc.close()
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------
@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "model": GLM_OCR_MODEL}), 200


@app.route("/glmocr/parse", methods=["POST"])
@app.route("/parse", methods=["POST"])
def parse():
    """印章识别主接口。返回 has_seal / seal_text / full_text。"""
    try:
        img = _load_image_bgr()
    except Exception as e:
        return jsonify({"error": f"输入错误: {e}"}), 400

    try:
        seals = detect_red_seals(img)
        seal_texts: List[str] = []
        regions: List[dict] = []

        if seals:
            # 有红章：逐个裁剪识别
            for box in seals[:8]:  # 单页最多识别 8 个印章，够用
                crop, (x1, y1, x2, y2) = crop_seal(img, box)
                text = glm_ocr(crop)
                lines = _split_seal_text(text)
                seal_texts.extend(lines)
                regions.append({
                    "bbox": [x1, y1, x2, y2],
                    "text": text,
                    "text_lines": lines,
                })
            full_text = "\n".join(seal_texts)
        else:
            # 无红章（可能是已裁剪的印章图，或蓝/黑章）：直接整图识别
            text = glm_ocr(img)
            seal_texts = _split_seal_text(text)
            full_text = text
            if seal_texts:
                regions.append({"bbox": [0, 0, img.shape[1], img.shape[0]], "text": text,
                                "text_lines": seal_texts})

        return jsonify({
            "has_seal": bool(seal_texts),
            "seal_text": seal_texts,
            "seal_regions": regions,
            "full_text": full_text,
            "model": GLM_OCR_MODEL,
        }), 200
    except Exception as e:
        return jsonify({"error": f"识别失败: {e}"}), 500


@app.errorhandler(404)
def not_found(_e):
    return jsonify({"error": "not found"}), 404


if __name__ == "__main__":
    _wait_ollama()
    # 强制 HTTPS：必须有证书，缺证书直接报错退出，不回退 HTTP
    if not (TLS_CERT_FILE and TLS_KEY_FILE):
        print("FATAL: TLS_CERT_FILE / TLS_KEY_FILE 未设置，seal-util 必须启用 HTTPS", flush=True)
        sys.exit(1)
    if not os.path.isfile(TLS_CERT_FILE):
        print(f"FATAL: 证书文件不存在: {TLS_CERT_FILE}", flush=True)
        sys.exit(1)
    if not os.path.isfile(TLS_KEY_FILE):
        print(f"FATAL: 私钥文件不存在: {TLS_KEY_FILE}", flush=True)
        sys.exit(1)
    app.run(host="0.0.0.0", port=PORT, threaded=True, ssl_context=(TLS_CERT_FILE, TLS_KEY_FILE))
