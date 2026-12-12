# seal-util — GLM-OCR 印章识别服务

基于 [GLM-OCR](https://github.com/zai-org/GLM-OCR)（智谱 0.9B 多模态 OCR 模型）的印章识别服务，纯 **CPU** 部署，无需 GPU、无 PyTorch，全程离线运行。

对外端口（容器内外）均为 **20003**。

## 架构

```
┌──────────────────────────────────────────────────────────┐
│  seal-util 容器 (CPU)                                    │
│                                                          │
│  Flask (app.py)  ── 红章定位/裁剪  ──┐                   │
│        │                             │                   │
│        │ POST /api/generate          │                   │
│        ▼                             ▼                   │
│  Ollama (llama.cpp, CPU) ◄── GLM-OCR GGUF q8_0          │
│  127.0.0.1:11434          (models/ 目录挂载加载，不进镜像)│
└──────────────────────────────────────────────────────────┘
```

- **模型**：`glm-ocr:q8_0`（GGUF 量化，Ollama/llama.cpp 运行时），构建期从 Ollama registry 下载到 `models/`（**不经过 HuggingFace**），作为独立模型包离线分发，运行时以目录挂载加载、**不进镜像**。
- **印章定位**：圆形/椭圆印章检测（不限颜色）——红色印章走 HSV 检测，黑/蓝/复印章走灰度 Otsu 兜底；两条路径都做形状过滤（圆度 + 最小外接圆填充率），环形文字 + 中心文字合并为整体。
- **识别**：裁剪后的印章图交给 GLM-OCR，返回环形/中心文字。

## 为什么用 GLM-OCR（对比 PaddleOCR）

| 维度 | PaddleOCR（doc-util 现状） | GLM-OCR（本项目） |
|---|---|---|
| 印章环形文字 | 需「红色像素圆拟合 + 极坐标展开」再 OCR，蓝色/黑色章、椭圆章效果差 | 视觉大模型直接读整枚印章，**对颜色/形变不敏感** |
| 中心横排文字 | 两级检测 + 逐段 OCR | 直接识别 |
| 部署 | 轻量 ONNX，CPU 快 | VLM，CPU 推理较慢（单章秒级~十秒级） |
| 精度 | 结构化印章场景尚可 | 复杂/真实印章场景更强（官方在印章场景排名第一梯队） |

> 取舍：GLM-OCR 精度更高、对印章形变鲁棒，但 CPU 推理更慢。适合对精度敏感、可接受秒级延迟的批量/后台场景。

## 目录结构

```
seal-util/
├── app.py                  # Flask 服务（红章定位 + GLM-OCR 识别）
├── entrypoint.sh           # 容器入口（先起 Ollama 再起 gunicorn/Flask）
├── requirements.txt        # Python 依赖（CPU）
├── build/
│   ├── Dockerfile          # 镜像构建
│   ├── build.sh            # 一键构建（下载模型 + 提取运行时 + 打包镜像）
│   └── delivery.sh         # 交付（导出镜像 tar.gz + 部署包）
├── deploy/
│   ├── common.sh           # 资源探测（CPU/内存/并发推导，两个部署脚本共用）
│   ├── deploy.sh           # 部署（llm_net 网桥模式）
│   └── deploy-host.sh      # 部署（host 网络模式）
├── models/                 # 模型目录（构建期下载，运行时挂载加载，不入 git）
└── .scratch/               # 构建产物（Ollama CPU 运行时，可删除重建）
```

## 构建

```bash
./build/build.sh
```

构建过程：
1. 从 Ollama registry 拉取 `glm-ocr:q8_0`（~1.8GB，国内可达 CDN）到 `models/`
2. 从官方 Ollama 镜像提取 CPU 运行时（剔除 CUDA/Vulkan/MLX）
3. 生成自签名证书（`build/gen_cert.sh`，RSA-2048，10 年，SAN: localhost,seal-util）
4. 构建镜像 `seal-util:1.0.0`（**不含模型**，模型运行时挂载）

> 依赖源说明：Python 依赖走清华 PyPI 镜像；模型走 Ollama registry（非 HuggingFace）。
> 服务**强制 HTTPS**：镜像内置自签名证书，无证书会直接退出、不回退 HTTP。

## 运行

```bash
# 网桥模式（加入 llm_net，端口 20003）
./deploy/deploy.sh

# 或 host 网络模式（端口 20003）
./deploy/deploy-host.sh

# 手动运行（网桥模式；模型目录 + 日志目录挂到宿主机）
docker run -d --name seal-util -p 20003:20003 \
  -v "$PWD/models:/opt/ollama/models" \
  -v "$PWD/logs:/app/logs" \
  seal-util:1.0.0
```

> 访问走 HTTPS，证书为自签名，curl 需带 `-k`。
> **模型已从镜像分离**：容器启动会校验 `models/` 是否已挂载，缺失会直接退出。

### 资源自动分配（部署脚本内置）

`deploy/common.sh` 会在部署时探测宿主机资源，默认**分配一半 CPU / 内存**给本服务，并据此推导并发数：

| 探测项 | 变量 | 分配策略 |
|---|---|---|
| CPU 核数 | `--cpus` | `nproc / 2`（cgroup 硬隔离，llama.cpp 读配额自动收敛线程） |
| 内存 | `--memory` | 可用内存 / 2 |
| 并发请求数 | `OLLAMA_NUM_PARALLEL` | 按「分配到的核数」保守映射：≥16→3、≥8→2、<8→1 |

> ⚠️ **不要**把 `OLLAMA_NUM_PARALLEL` 理解成「用几个核」——它是「同时跑几个识别请求」。真正限制核数的是 `--cpus`。
>
> `host` 网络模式下 Docker 会忽略 `--cpus`，因此只传 `OLLAMA_NUM_PARALLEL`（按总核数一半推导），实际用核由 llama.cpp 自行收敛。

环境变量覆盖（部署时按需）：

```bash
SEAL_CPUS=8               # 显式指定分配的核数
SEAL_MEMORY_MB=0          # 不限制内存
OLLAMA_NUM_PARALLEL=2     # 显式指定并发请求数

SEAL_CPUS=8 OLLAMA_NUM_PARALLEL=2 ./deploy/deploy.sh
```

> 并发数是保守建议值：CPU 推理 decode 阶段吃内存带宽而非纯算力，并行过多反而整体变慢。部署后建议用「同图 2 并发压测」实测确认（见下方「并发与性能」）。

## API

### 健康检查

```
GET /health
→ 200 {"status":"ok","model":"glm-ocr:q8_0","task_id":"<uuid>"}
```

```bash
curl -k https://localhost:20003/health
```

### 印章识别

```
POST /parse          （或 /glmocr/parse）
Content-Type: multipart/form-data   字段 file=图片/PDF
或 Content-Type: application/json   {"image": "<base64>" | "<data:image...>" | "<本地路径>"}
```

支持的文件格式：

| 类别 | 格式 |
|---|---|
| 位图 | PNG、JPEG/JPG、BMP、GIF、TIFF/TIF、WebP（推荐 PNG / JPEG） |
| 其他位图 | ICO、PPM/PGM、TGA、PCX 等（以镜像内 Pillow 版本为准） |
| 文档 | PDF（仅识别首页，按 200 DPI 渲染） |

> 图片按文件头嗅探识别（与扩展名无关）；彩色/灰度/RGBA 均可输入。
> 不支持远程 URL、SVG；请求体上限 64MB。详见 `API.md`。

响应：

```json
{
  "task_id": "0bf9909d-0f1d-49f1-875c-b9745ca12589",
  "has_seal": true,
  "seal_text": ["XX科技有限公司", "财务专用章", "91310000XXXXXXXX"],
  "seal_regions": [
    {"bbox": [x1, y1, x2, y2], "text": "...", "text_lines": ["..."]}
  ],
  "full_text": "...",
  "model": "glm-ocr:q8_0"
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `task_id` | string | 本次请求的 UUID v4，用于日志关联（响应头 `X-Task-Id` 同值） |
| `has_seal` | bool | 是否**检测到圆形/椭圆印章**（不限颜色，与文字是否识别成功无关） |
| `seal_text` | []string | 印章文字行（已清洗）；无印章时为 `[]` |
| `seal_regions` | []object | 每个印章区域的坐标与原文 |
| `full_text` | string | 全部识别文本（有印章时为印章文字，无印章时为整图兜底 OCR 文字） |

示例：

```bash
# 图片
curl -k -X POST https://localhost:20003/parse -F 'file=@seal.png'

# PDF（取首页）
curl -k -X POST https://localhost:20003/parse -F 'file=@document.pdf'

# base64
curl -k -X POST https://localhost:20003/parse \
  -H 'Content-Type: application/json' \
  -d '{"image":"<base64>"}'
```

## 日志

日志同时写 **stderr**（`docker logs` 可见）与 **`/app/logs/server.log`**（文件日志）：

```bash
docker logs -f seal-util        # 控制台输出
tail -f logs/server.log         # 文件日志（宿主机 ./logs 已挂载进容器 /app/logs）
```

- **按天滚动**：跨天时前一天日志自动 gzip 为 `server.log.<日期>.gz`，默认保留 30 天（`LOG_KEEP_DAYS`）。
- 每个请求生成 UUID v4 作为 `task_id`，贯穿日志行、响应头 `X-Task-Id` 与响应体 `task_id` 字段，便于把一个请求的前后日志串起来。
- 日志只记录元信息（时间、来源、图片尺寸、印章数、耗时、成功/失败），**不记录识别出的印章文字或原始图片**。

## 并发与性能

### 两层并发模型

| 层 | 机制 | 说明 |
|---|---|---|
| HTTP 接入 | gunicorn（gthread 单 worker 多线程） | 默认 8 线程（`THREADS`），多个请求可同时接入 |
| 模型推理 | Ollama | 由 `OLLAMA_NUM_PARALLEL` 限制（见资源分配），超出并发数的请求在 Ollama 内部排队 |

### 为什么并发数不设大

CPU 上 GLM-OCR 推理的 decode 阶段**吃内存带宽而非纯算力**（每生成 1 token 要读一遍全部权重）。`OLLAMA_NUM_PARALLEL` 调大后：

- 每个请求分到的核和带宽都被平分，**单请求延迟恶化**；
- 总吞吐的边际收益递减（带宽饱和后不再涨）。

所以默认用保守小值（2~3），而非「核数 / 2」。

### 内存与速度

- **内存**：模型加载后约 ~2GB；推理峰值建议预留 ≥16GB。
- **速度**：单枚印章 CPU 推理约数秒~数十秒（视 CPU 与图像大小）。

### 压测确认并发数

部署后建议用同一张印章图实测 2 并发，看单请求耗时是否可接受：

```bash
# 同一张图并发发 2 个请求，观察各自 time_total
for i in 1 2; do
  curl -k -s -w "req$i total=%{time_total}s\n" \
    -X POST https://localhost:20003/parse \
    -F 'file=@/tmp/seal.png' -o /tmp/out$i.json &
done
wait
```

- 2 并发各自耗时 ≤ 单请求 ~1.6 倍 → 带宽有余量，可考虑调大 `OLLAMA_NUM_PARALLEL`；
- 接近 ~2 倍 → 带宽已饱和，当前值合适。

## 离线交付

```bash
./build/delivery.sh
```

产物（项目根目录）：
- `seal-util.1.0.0.<ts>.tar.gz` — Docker 镜像归档（不含模型）
- `seal-util.models.1.0.0.<ts>.tar` — 模型归档（独立交付，解压得 `models/`）
- `seal-util-deploy-config.1.0.0.<ts>.tar.gz` — 部署脚本 + 文档

目标服务器加载：

```bash
docker load -i seal-util.1.0.0.<ts>.tar.gz
tar -xf seal-util.models.1.0.0.<ts>.tar      # 解出 models/ 目录
tar -xzf seal-util-deploy-config.1.0.0.<ts>.tar.gz
./deploy/deploy.sh
```

> 部署脚本会校验 `models/` 目录存在，否则报错退出。模型与镜像分离后，
> 更新镜像不必重复搬运模型，反之亦然。

## 环境变量

### 服务内（镜像默认值）

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` | 20003 | Flask 对外端口 |
| `TLS_CERT_FILE` | /app/certs/cert.pem | HTTPS 证书（强制，缺失则退出） |
| `TLS_KEY_FILE` | /app/certs/key.pem | HTTPS 私钥（强制，缺失则退出） |
| `OLLAMA_HOST` | 127.0.0.1:11434 | Ollama 内部地址 |
| `OLLAMA_MODELS` | /opt/ollama/models | 模型目录（部署时挂载宿主机 `models/`） |
| `GLM_OCR_MODEL` | glm-ocr:q8_0 | Ollama 模型名 |
| `SEAL_MIN_AREA` | 300 | 印章最小面积（像素） |
| `SEAL_MIN_CIRCULARITY` | 0.6 | 印章外轮廓最小圆度（越接近 1 越圆） |
| `SEAL_MIN_FILL` | 0.78 | 印章外轮廓 / 最小外接圆的最小填充率 |
| `GLM_NUM_PREDICT` | 512 | 单次识别最大 token |
| `GLM_TIMEOUT` | 300 | 识别超时（秒） |
| `WORKERS` | 1 | gunicorn worker 数（单进程多线程即可，瓶颈在 Ollama 不在 Flask） |
| `THREADS` | 8 | 每 worker 线程数（HTTP 接入并发上限） |
| `MAX_CONTENT_LENGTH` | 67108864 (64MB) | 请求体大小上限（字节），超限返回 413 |
| `LOG_DIR` | /app/logs | 文件日志目录 |
| `LOG_LEVEL` | INFO | 日志级别 |
| `LOG_KEEP_DAYS` | 30 | 压缩日志保留天数 |

### 部署脚本（`deploy/common.sh` 探测，可用环境变量覆盖）

| 变量 | 默认 | 说明 |
|---|---|---|
| `SEAL_CPUS` | `nproc / 2` | 分配给本服务的 CPU 核数（传给 `--cpus`） |
| `SEAL_MEMORY_MB` | 可用内存 / 2 | 分配给本服务的内存上限（MB）；0 = 不限制 |
| `OLLAMA_NUM_PARALLEL` | 按核数映射（≥16→3、≥8→2、<8→1） | Ollama 并发请求数 |

## 许可证

- GLM-OCR 模型：MIT License
- GLM-OCR 代码 / llama.cpp：Apache-2.0 / MIT
- 本项目代码：Apache-2.0
