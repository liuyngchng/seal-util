#!/usr/bin/env python3
"""seal-util — 印章识别服务（GLM-OCR，CPU 精简版）。

对外端口 20003。内部起一个 Ollama（CPU / llama.cpp）加载 GLM-OCR GGUF 模型，
Flask 提供 HTTP 接口：接收整页文档/图片，定位圆形/椭圆印章区域（不限颜色，
红章走 HSV 检测、黑/蓝/复印章走灰度兜底）→ 裁剪 → GLM-OCR 识别环形/中心文字，
返回印章文字。

依赖（全部为 CPU、无 PyTorch / 无 GPU）：
    flask  opencv-python-headless  numpy  pillow  requests  pymupdf

环境变量（均已内置默认值，无需配置即可离线运行）：
    PORT              Flask 对外端口          默认 20003
    OLLAMA_HOST       Ollama 内部地址         默认 127.0.0.1:11434
    OLLAMA_MODELS     Ollama 模型目录         默认 /opt/ollama/models
    GLM_OCR_MODEL     Ollama 模型名           默认 glm-ocr:q8_0
    SEAL_MIN_AREA     印章最小面积(像素)       默认 300
    SEAL_MIN_CIRCULARITY 印章最小圆度         默认 0.6
    SEAL_MIN_FILL     印章最小外接圆填充率     默认 0.78
    GLM_NUM_PREDICT   单次识别最大 token 数     默认 512
    LOG_DIR           日志目录                 默认 /app/logs
    LOG_LEVEL         日志级别                 默认 INFO
    LOG_KEEP_DAYS     日志保留天数             默认 30
    MAX_CONTENT_LENGTH 请求体上限(字节)        默认 64MB
    WORKERS           gunicorn worker 数      默认 1
    THREADS           每 worker 线程数         默认 8

日志：同时写 stderr（docker logs 可用）与 LOG_DIR/server.log（按天滚动，
前一天压缩为 server.log.<日期>.gz）。每个请求生成 UUID v4 作为 task_id，
贯穿日志、响应头 X-Task-Id 与响应体 task_id 字段。

部署：entrypoint.sh 用 gunicorn（gthread 单 worker 多线程）提供 HTTPS，
满足强制 HTTPS 约束并限制线程数；Ollama 推理仍是串行（OLLAMA_NUM_PARALLEL=1）。
"""

from __future__ import annotations

import base64
import contextvars
import gzip
import io
import json
import logging
import os
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime
from typing import List, Optional

import cv2
import numpy as np
import requests
from flask import Flask, abort, g, jsonify, request
from PIL import Image

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
PORT = int(os.environ.get("PORT", "20003"))
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
OLLAMA_MODELS = os.environ.get("OLLAMA_MODELS", "/opt/ollama/models")
GLM_OCR_MODEL = os.environ.get("GLM_OCR_MODEL", "glm-ocr:q8_0")
SEAL_MIN_AREA = int(os.environ.get("SEAL_MIN_AREA", "300"))
# 圆形印章形状过滤阈值（红章路径与灰度兜底路径共用）：
# circularity 越接近 1 越圆；fill 是外轮廓面积 / 最小外接圆面积，实心圆形环接近 1。
SEAL_MIN_CIRCULARITY = float(os.environ.get("SEAL_MIN_CIRCULARITY", "0.6"))
SEAL_MIN_FILL = float(os.environ.get("SEAL_MIN_FILL", "0.78"))
GLM_NUM_PREDICT = int(os.environ.get("GLM_NUM_PREDICT", "512"))
SEAL_PROMPT = "Text Recognition:"
TLS_CERT_FILE = os.environ.get("TLS_CERT_FILE", "")
TLS_KEY_FILE = os.environ.get("TLS_KEY_FILE", "")
LOG_DIR = os.environ.get("LOG_DIR", "/app/logs")
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
LOG_KEEP_DAYS = int(os.environ.get("LOG_KEEP_DAYS", "30"))
MAX_CONTENT_LENGTH = int(os.environ.get("MAX_CONTENT_LENGTH", str(64 * 1024 * 1024)))  # 默认 64MB
WORKERS = int(os.environ.get("WORKERS", "1"))
THREADS = int(os.environ.get("THREADS", "8"))

OLLAMA_BASE = f"http://{OLLAMA_HOST}"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH
# 关闭 Werkzeug 的终端颜色探测，避免 docker logs 里出现 ^[[... 控制码
import flask.cli
flask.cli.show_server_banner = lambda *a, **k: None  # 同时去掉启动 banner 噪音


# ---------------------------------------------------------------------------
# 日志（对齐 doc-util：stderr + LOG_DIR/server.log 每日滚动，前一天 gzip 压缩）
# 格式：2026-12-10 11:28:46.123 level=INFO msg="request" task_id=... key=value ...
# ---------------------------------------------------------------------------
_task_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("task_id", default="")
_logger = logging.getLogger("seal-util")


class _SealFormatter(logging.Formatter):
    """自定义文本格式：本地时区毫秒时间戳 + level=... + task_id=... + msg=... + key=value。

    特殊处理：key 为 `json` 的字段原样输出（不做引号/换行转义），并另起一行，
    让 JSON 以多行可读形式出现在日志里。
    """

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S") \
            + f".{int(record.msecs):03d}"
        parts = [f"{ts} level={record.levelname}"]
        task_id = _task_id_var.get()
        if task_id:
            parts.append(f"task_id={_quote(task_id)}")
        parts.append(f"msg={_quote(str(record.msg))}")
        raw_json = None
        if record.args:
            for key, value in _attr_pairs(record.args):
                if key == "json":
                    raw_json = str(value)
                    continue
                parts.append(f"{key}={_quote(str(value))}")
        if record.exc_info:
            parts.append(f"error={_quote(self.formatException(record.exc_info))}")
        line = " ".join(parts)
        if raw_json is not None:
            line += "\n" + raw_json
        return line + "\n"


def _quote(s: str) -> str:
    """仅在必要时加引号（含空格/=/"\\/控制字符时），对齐 doc-util 的 quoting 规则。

    换行/制表符转成可见转义（\\n、\\r、\\t），保证一条日志始终占一行。
    """
    if not s:
        return '""'
    needs = any(ch <= " " or ch in '="\\' for ch in s)
    escaped = (s.replace("\\", "\\\\").replace('"', '\\"')
               .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    if needs:
        return '"' + escaped + '"'
    return escaped


def _attr_pairs(args) -> list:
    """把日志的额外参数解析成 (key, value) 列表。约定调用方传 dict 或成对 key,value。"""
    if isinstance(args, dict):
        return list(args.items())
    if args and isinstance(args, tuple):
        # 支持 logger.info("msg", "key", value, ...) 的成对形式
        pairs = []
        it = iter(args)
        for k in it:
            try:
                pairs.append((str(k), next(it)))
            except StopIteration:
                pairs.append((str(k), ""))
        return pairs
    return []


class _DailyRotatingFileHandler(logging.Handler):
    """写 LOG_DIR/server.log，跨天时把前一天的日志 gzip 压缩为 server.log.<日期>.gz。"""

    def __init__(self, log_dir: str, base: str = "server.log", keep_days: int = 30):
        super().__init__()
        self.log_dir = log_dir
        self.base = base
        self.keep_days = keep_days
        self.path = os.path.join(log_dir, base)
        self._lock = threading.Lock()
        self._fh = None
        self._open_date = ""
        os.makedirs(log_dir, exist_ok=True)
        self._rotate()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with self._lock:
                self._rotate()
                if self._fh:
                    self._fh.write(self.format(record))
                    self._fh.flush()
        except Exception:
            self.handleError(record)

    def _rotate(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        if self._fh is not None and self._open_date == today:
            return
        # 关闭并压缩上一个日志文件
        if self._fh is not None:
            self._fh.close()
            self._fh = None
            self._compress(self.path, self._open_date)
        elif os.path.exists(self.path):
            # 启动时已存在昨天的日志，先压缩
            prev = datetime.fromtimestamp(os.path.getmtime(self.path)).strftime("%Y-%m-%d")
            if prev != today:
                self._compress(self.path, prev)
        self._fh = open(self.path, "a", encoding="utf-8")
        self._open_date = today
        self._prune()

    def _compress(self, src: str, date: str) -> None:
        if not date or not os.path.exists(src):
            return
        dst = os.path.join(self.log_dir, f"{self.base}.{date}.gz")
        try:
            if os.path.exists(dst):
                os.remove(dst)
            with open(src, "rb") as f_in, gzip.open(dst, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            os.remove(src)
        except OSError:
            pass  # 压缩失败不影响服务

    def _prune(self) -> None:
        if self.keep_days <= 0:
            return
        cutoff = time.time() - self.keep_days * 86400
        try:
            for name in os.listdir(self.log_dir):
                if name.startswith(self.base + ".") and name.endswith(".gz"):
                    p = os.path.join(self.log_dir, name)
                    if os.path.getmtime(p) < cutoff:
                        os.remove(p)
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None
        super().close()


def _setup_logging() -> None:
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    _logger.setLevel(level)
    _logger.propagate = False

    formatter = _SealFormatter()

    # 1) stderr：保证 docker logs 可用
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    _logger.addHandler(stream)

    # 2) 文件日志：LOG_DIR/server.log，每日滚动
    try:
        file_handler = _DailyRotatingFileHandler(LOG_DIR, "server.log", LOG_KEEP_DAYS)
        file_handler.setFormatter(formatter)
        _logger.addHandler(file_handler)
        _logger.info("file logging enabled", {"log_dir": LOG_DIR})
    except OSError as e:
        _logger.warning("file logging disabled", {"error": str(e)})


_setup_logging()


def new_task_id() -> str:
    """生成 UUID v4（RFC 4122 规范格式），对齐 doc-util 的 taskid。"""
    return str(uuid.uuid4())


def _client_addr() -> str:
    """优先取 X-Forwarded-For 首个地址（反代后仍能拿到真实来源），否则 remote_addr。"""
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.remote_addr or "-"


@app.before_request
def _assign_task_id():
    g.task_id = new_task_id()
    _task_id_var.set(g.task_id)
    g.seal_start = time.time()


@app.after_request
def _log_request(resp):
    task_id = getattr(g, "task_id", "")
    _task_id_var.set(task_id)
    duration_ms = int((time.time() - g.seal_start) * 1000) \
        if hasattr(g, "seal_start") else -1
    _logger.info(
        "request",
        {
            "method": request.method,
            "path": request.path,
            "remote": _client_addr(),
            "status": resp.status_code,
            "duration_ms": duration_ms,
        },
    )
    resp.headers["X-Task-Id"] = task_id
    return resp


# ---------------------------------------------------------------------------
# 印章检测（红色像素 → 连通域 → 邻近合并）
# ---------------------------------------------------------------------------
def _merge_boxes(boxes: List[list]) -> List[list]:
    """合并相邻连通域（环形文字与中心文字、以及断裂的圆弧）。

    入参/出参均为 [x, y, w, h, area] 列表。按面积降序贪心合并，gap 取当前两框
    最大边的 0.25 倍。
    """
    boxes = sorted(boxes, key=lambda b: b[4], reverse=True)
    merged: List[list] = []
    for x, y, bw, bh, area in boxes:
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
    return merged


def _box_overlap(a: dict, b: dict) -> float:
    """两框 IoU（交集面积 / 并集面积），用于红章与灰度两条路径的结果去重。"""
    ax1, ay1, ax2, ay2 = a["x"], a["y"], a["x"] + a["w"], a["y"] + a["h"]
    bx1, by1, bx2, by2 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]
    ix = max(0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0, min(ay2, by2) - max(ay1, by1))
    inter = ix * iy
    union = a["w"] * a["h"] + b["w"] * b["h"] - inter
    return inter / union if union > 0 else 0.0


def _circular_components(mask: np.ndarray, min_area: int = SEAL_MIN_AREA) -> List[dict]:
    """在二值 mask 上做连通域 + 圆形形状过滤，返回 [{x,y,w,h,area}, ...]。

    判定一个连通域是「圆形/椭圆印章」的三个条件：
      1. 面积 >= min_area；
      2. 外轮廓 circularity >= SEAL_MIN_CIRCULARITY（接近圆的轮廓）；
      3. 外轮廓面积 / 最小外接圆面积 >= SEAL_MIN_FILL（实心圆形/圆环，排除长条文字）。

    返回前先做邻近合并（环形文字 + 中心文字合成整体），按面积降序。
    """
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    boxes: List[list] = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if int(area) < min_area:
            continue
        roi = (labels[y:y + bh, x:x + bw] == i).astype(np.uint8)
        # 找该连通域的外轮廓（RETR_CCOMP 层级里 parent == -1 即外轮廓）
        cnts, hier = cv2.findContours(roi, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts or hier is None:
            continue
        ok = False
        for j, c in enumerate(cnts):
            if hier[0][j][3] != -1:
                continue
            ca = cv2.contourArea(c)
            if ca < min_area:
                continue
            per = cv2.arcLength(c, True)
            circ = 4 * np.pi * ca / (per * per) if per > 0 else 0.0
            (_, _), r = cv2.minEnclosingCircle(c)
            fill = ca / (np.pi * r * r) if r > 0 else 0.0
            if circ >= SEAL_MIN_CIRCULARITY and fill >= SEAL_MIN_FILL:
                ok = True
                break
        if not ok:
            continue
        boxes.append([int(x), int(y), int(bw), int(bh), int(area)])

    return [
        {"x": m[0], "y": m[1], "w": m[2], "h": m[3], "area": m[4]}
        for m in _merge_boxes(boxes)
    ]


def _gray_seal_boxes(img_bgr: np.ndarray, min_area: int = SEAL_MIN_AREA) -> List[dict]:
    """灰度路径：定位黑/蓝/复印（非红）印章。

    对灰度图做 Otsu 二值化（深色前景），提取外轮廓后用「最小外接圆填充率」
    过滤，再排除掉接近整页的边框/大色块。只作为红章路径的兜底。
    """
    h, w = img_bgr.shape[:2]
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    # 小图（<2000px 短边）印章也偏小，用 cv2.THRESH_OTSU 会不稳；这里统一先做一次
    # 自适应阈值更稳，但整页大图噪音多，改用 Otsu + 形态学收拢即可。
    _, th = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))

    cnts, hier = cv2.findContours(th, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hier is None:
        return []

    max_side = max(h, w)
    boxes: List[list] = []
    for i, c in enumerate(cnts):
        if hier[0][i][3] != -1:  # 只要外轮廓
            continue
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        short = min(bw, bh)
        # 排除整页边框 / 大面积色块：短边不能超过页面短边的 40%，也不能太小
        if short < 60 or short > 0.4 * min(h, w):
            continue
        (cx, cy), r = cv2.minEnclosingCircle(c)
        fill = area / (np.pi * r * r) if r > 0 else 0.0
        if fill < SEAL_MIN_FILL:
            continue
        # 实心圆/圆环的短边与直径应接近
        if short < 0.75 * (2 * r):
            continue
        boxes.append([int(x), int(y), int(bw), int(bh), int(area)])

    return [
        {"x": m[0], "y": m[1], "w": m[2], "h": m[3], "area": m[4]}
        for m in _merge_boxes(boxes)
    ]


def detect_seals(img_bgr: np.ndarray, min_area: int = SEAL_MIN_AREA) -> List[dict]:
    """定位整页 BGR 图像中的圆形/椭圆印章区域，返回 [{x,y,w,h,area}, ...]（按面积降序）。

    主路径：红色像素（HSV 双区间）+ 圆形形状过滤（对红章最准）。
    兜底路径：灰度 Otsu 二值化 + 最小外接圆填充率过滤（覆盖黑/蓝/复印章）。
    两路结果按 IoU 去重，返回时按面积降序。
    """
    h, w = img_bgr.shape[:2]
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    m1 = cv2.inRange(hsv, (0, 50, 50), (10, 255, 255))
    m2 = cv2.inRange(hsv, (160, 50, 50), (180, 255, 255))
    red_mask = cv2.bitwise_or(m1, m2)
    red_mask = cv2.morphologyEx(red_mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    red_mask = cv2.morphologyEx(red_mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))

    red_boxes = _circular_components(red_mask, min_area)
    gray_boxes = _gray_seal_boxes(img_bgr, min_area)

    # 去重：灰度路径命中与红章重叠的区域时，保留红章结果（bbox 更贴合印章本身）
    final = list(red_boxes)
    for gb in gray_boxes:
        dup = any(_box_overlap(gb, rb) > 0.5 for rb in red_boxes)
        if not dup:
            final.append(gb)

    final.sort(key=lambda b: b["area"], reverse=True)
    return final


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
def _task_id() -> str:
    return getattr(g, "task_id", "")


def _resp(payload: dict, status: int):
    """统一 JSON 响应：注入 task_id 字段，与 doc-util 的 task_id 注入一致。"""
    payload = dict(payload)
    payload.setdefault("task_id", _task_id())
    resp = jsonify(payload)
    resp.status_code = status
    return resp


@app.route("/health", methods=["GET"])
def health():
    return _resp({"status": "ok", "model": GLM_OCR_MODEL}, 200)


@app.route("/glmocr/parse", methods=["POST"])
@app.route("/parse", methods=["POST"])
def parse():
    """印章识别主接口。返回 has_seal / seal_text / full_text / task_id。"""
    try:
        img = _load_image_bgr()
    except Exception as e:
        _logger.warning("input invalid", {"error": str(e)})
        return _resp({"error": f"输入错误: {e}"}, 400)

    h, w = img.shape[:2]
    _logger.info("parse started", {"img_w": w, "img_h": h})
    try:
        seals = detect_seals(img)
        _logger.info("seal detection done", {"seal_count": len(seals)})
        seal_texts: List[str] = []
        regions: List[dict] = []

        if seals:
            # 有印章：逐个裁剪识别
            for box in seals[:8]:  # 单页最多识别 8 个印章，够用
                crop, (x1, y1, x2, y2) = crop_seal(img, box)
                ocr_start = time.time()
                text = glm_ocr(crop)
                ocr_ms = int((time.time() - ocr_start) * 1000)
                lines = _split_seal_text(text)
                seal_texts.extend(lines)
                regions.append({
                    "bbox": [x1, y1, x2, y2],
                    "text": text,
                    "text_lines": lines,
                })
                _logger.info("seal ocr done",
                             {"bbox": [x1, y1, x2, y2], "line_count": len(lines),
                              "duration_ms": ocr_ms})
            full_text = "\n".join(seal_texts)
        else:
            # 未检测到印章：整图识别只作兜底，正文文字进 full_text，
            # seal_text 保持空，has_seal 为 false（与「是否检测到印章」语义一致）。
            ocr_start = time.time()
            text = glm_ocr(img)
            ocr_ms = int((time.time() - ocr_start) * 1000)
            full_text = text
            _logger.info("whole-image ocr done", {"duration_ms": ocr_ms})

        _logger.info("parse done", {"has_seal": bool(seals),
                                    "seal_text_count": len(seal_texts)})
        result = {
            "task_id": _task_id(),
            "has_seal": bool(seals),
            "seal_text": seal_texts,
            "seal_regions": regions,
            "full_text": full_text,
            "model": GLM_OCR_MODEL,
        }
        # 完整输出 JSON 打印到日志（含真实印章文字，便于排查；用户要求不脱敏）。
        # 使用 pretty JSON（indent=2, ensure_ascii=False），日志里原样可读、不做转义。
        # task_id 一并写入 JSON，grep task_id 时头部行与 JSON 块都能命中，便于并发关联。
        _logger.info("parse response",
                     {"json": json.dumps(result, ensure_ascii=False, indent=2)})
        return _resp(result, 200)
    except Exception as e:
        _logger.error("parse failed", {"error": str(e)})
        return _resp({"error": f"识别失败: {e}"}, 500)


@app.errorhandler(404)
def not_found(_e):
    return _resp({"error": "not found"}, 404)


@app.errorhandler(413)
def too_large(_e):
    return _resp({"error": "请求体过大（超过限制）"}, 413)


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
