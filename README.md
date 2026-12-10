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
│  127.0.0.1:11434                  (~1.8GB, 内置离线)     │
└──────────────────────────────────────────────────────────┘
```

- **模型**：`glm-ocr:q8_0`（GGUF 量化，Ollama/llama.cpp 运行时），构建期从 Ollama registry 下载并打进镜像，**不经过 HuggingFace**。
- **印章定位**：OpenCV 红色像素 HSV 检测 → 连通域 → 邻近合并（环形文字 + 中心文字合并为整体）。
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
├── entrypoint.sh           # 容器入口（先起 Ollama 再起 Flask）
├── requirements.txt        # Python 依赖（CPU）
├── build/
│   ├── Dockerfile          # 镜像构建
│   ├── build.sh            # 一键构建（下载模型 + 提取运行时 + 打包镜像）
│   └── delivery.sh         # 交付（导出镜像 tar.gz + 部署包）
├── deploy/
│   ├── deploy.sh           # 部署（llm_net 网桥模式）
│   └── deploy-host.sh      # 部署（host 网络模式）
└── .scratch/               # 构建产物（模型 GGUF + Ollama CPU 运行时，可删除重建）
```

## 构建

```bash
./build/build.sh
```

构建过程：
1. 从 Ollama registry 拉取 `glm-ocr:q8_0`（~1.8GB，国内可达 CDN）
2. 从官方 Ollama 镜像提取 CPU 运行时（剔除 CUDA/Vulkan/MLX）
3. 生成自签名证书（`build/gen_cert.sh`，RSA-2048，10 年，SAN: localhost,seal-util）
4. 构建镜像 `seal-util:1.0.0`

> 依赖源说明：Python 依赖走清华 PyPI 镜像；模型走 Ollama registry（非 HuggingFace）。
> 服务**强制 HTTPS**：镜像内置自签名证书，无证书会直接退出、不回退 HTTP。

## 运行

```bash
# 网桥模式（加入 llm_net，端口 20003）
./deploy/deploy.sh

# 或 host 网络模式（端口 20003）
./deploy/deploy-host.sh

# 手动运行
docker run -d --name seal-util -p 20003:20003 seal-util:1.0.0
```

> 访问走 HTTPS，证书为自签名，curl 需带 `-k`。

## API

### 健康检查

```
GET /health
→ 200 {"status":"ok","model":"glm-ocr:q8_0"}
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

响应：

```json
{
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
| `has_seal` | bool | 是否识别到印章文字 |
| `seal_text` | []string | 印章文字行（已清洗），兼容 doc-util 的 `seal_text` 语义 |
| `seal_regions` | []object | 每个印章区域的坐标与原文 |
| `full_text` | string | 全部识别文本 |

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

## 性能与资源

- **内存**：模型加载后约占用 ~2GB；推理峰值建议预留 ≥16GB（服务器 32C/64GB 充足）。
- **速度**：单枚印章 CPU 推理约数秒~数十秒（视 CPU 与图像大小）。32C 服务器明显快于笔记本。
- **并发**：默认 `OLLAMA_NUM_PARALLEL=1`，一次识别一个请求，避免 CPU 内存抖动。

## 离线交付

```bash
./build/delivery.sh
```

产物（项目根目录）：
- `seal-util.1.0.0.<ts>.tar.gz` — Docker 镜像归档
- `seal-util-deploy-config.1.0.0.<ts>.tar.gz` — 部署脚本 + 文档

目标服务器加载：

```bash
docker load -i seal-util.1.0.0.<ts>.tar.gz
tar -xzf seal-util-deploy-config.1.0.0.<ts>.tar.gz
./deploy/deploy.sh
```

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` | 20003 | Flask 对外端口 |
| `TLS_CERT_FILE` | /app/certs/cert.pem | HTTPS 证书（强制，缺失则退出） |
| `TLS_KEY_FILE` | /app/certs/key.pem | HTTPS 私钥（强制，缺失则退出） |
| `OLLAMA_HOST` | 127.0.0.1:11434 | Ollama 内部地址 |
| `OLLAMA_MODELS` | /opt/ollama/models | 模型目录 |
| `GLM_OCR_MODEL` | glm-ocr:q8_0 | Ollama 模型名 |
| `SEAL_MIN_AREA` | 300 | 印章最小面积（像素） |
| `GLM_NUM_PREDICT` | 512 | 单次识别最大 token |
| `GLM_TIMEOUT` | 300 | 识别超时（秒） |

## 许可证

- GLM-OCR 模型：MIT License
- GLM-OCR 代码 / llama.cpp：Apache-2.0 / MIT
- 本项目代码：Apache-2.0
