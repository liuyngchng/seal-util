# seal-util API 文档

服务对外端口 **20003**（容器内外一致）。

## 1. 健康检查

```
GET /health
```

**响应**

```json
200 OK
{ "status": "ok", "model": "glm-ocr:q8_0" }
```

## 2. 印章识别

```
POST /parse
POST /glmocr/parse    （兼容别名）
```

接收整页文档/图片（或已裁剪的印章图），定位圆形/椭圆印章并识别文字。

### 支持的输入文件格式

| 类别 | 格式（扩展名） | 说明 |
|---|---|---|
| 位图 | PNG、JPEG/JPG、BMP、GIF、TIFF/TIF、WebP | 常用格式，推荐 PNG / JPEG |
| 其他位图 | ICO、PPM/PGM、TGA、PCX 等 | 由 Pillow 解码；实际支持范围以镜像内 Pillow 版本为准 |
| 文档 | PDF | 仅识别**第一页（首页）**，按 200 DPI 渲染 |

> 图片内容按**文件头嗅探**识别，与扩展名无关：只要字节内容可被 Pillow 解码即可。
> 补充说明：
> - 彩色 / 灰度 / 带透明通道（RGBA）的图片均可输入；透明通道会被丢弃、按 RGB 处理。
> - **不支持**远程 URL（服务离线运行）；**不支持** SVG（需额外渲染器）。
> - 请求体上限 64MB（`MAX_CONTENT_LENGTH`）。

### 输入方式（三选一）

| 方式 | Content-Type | 字段 |
|---|---|---|
| 文件上传 | `multipart/form-data` | `file`（图片或 PDF，字段名固定为 `file`） |
| JSON base64 | `application/json` | `image`（纯 base64，或 `data:image/...;base64,...`） |
| JSON 路径 | `application/json` | `image`（**服务器**本地文件路径） |

> JSON 字段同时接受 `image` / `images` / `file` / `base64` 任一（传数组则取第一个元素）。
> 服务为 **HTTPS**（自签名证书），curl 需带 `-k`。

### 请求示例

```bash
# 文件上传
curl -k -X POST https://localhost:20003/parse -F 'file=@seal.png'

# base64
curl -k -X POST https://localhost:20003/parse \
  -H 'Content-Type: application/json' \
  -d '{"image":"<base64>"}'

# base64 data URI
curl -k -X POST https://localhost:20003/parse \
  -H 'Content-Type: application/json' \
  -d '{"image":"data:image/png;base64,<base64>"}'

# 服务器本地路径（仅服务器本机可访问的文件）
curl -k -X POST https://localhost:20003/parse \
  -H 'Content-Type: application/json' \
  -d '{"image":"/data/upload/seal.png"}'

# PDF
curl -k -X POST https://localhost:20003/parse -F 'file=@document.pdf'
```

### 成功响应

```json
200 OK
{
  "has_seal": true,
  "seal_text": [
    "XX科技有限公司",
    "财务专用章",
    "91310000XXXXXXXX"
  ],
  "seal_regions": [
    {
      "bbox": [497, 982, 984, 1386],
      "text": "XX科技有限公司\n财务专用章\n91310000XXXXXXXX",
      "text_lines": ["XX科技有限公司", "财务专用章", "91310000XXXXXXXX"]
    }
  ],
  "full_text": "XX科技有限公司\n财务专用章\n91310000XXXXXXXX",
  "model": "glm-ocr:q8_0"
}
```

### 字段说明

| 字段 | 类型 | 说明 |
|---|---|---|
| `has_seal` | bool | 是否**检测到圆形/椭圆印章**（不限颜色；与文字是否识别成功无关） |
| `seal_text` | []string | 印章区域 OCR 识别出的文字行（已去除空行）；无印章时为 `[]` |
| `seal_regions` | []object | 每个印章区域；`bbox=[x1,y1,x2,y2]` 像素坐标，`text` 原文，`text_lines` 分行 |
| `full_text` | string | 全部识别文本（有印章时为印章文字；无印章时为整图兜底 OCR 文字） |
| `model` | string | 使用的模型 |

### 错误响应

```json
400 OK
{ "error": "输入错误: 未提供图片..." }
```

```json
500 OK
{ "error": "识别失败: ..." }
```

## 3. 行为说明

- **印章定位**：先走红色像素（HSV 双区间）检测红章，再走灰度 Otsu 二值化兜底黑/蓝/复印章；两条路径都做「圆形/椭圆形状」过滤（外轮廓圆度 + 最小外接圆填充率），环形文字与中心文字会合并为同一枚印章。
- **has_seal 语义**：检测到圆形/椭圆印章即 `true`（与文字是否识别成功无关）；未检测到印章为 `false`。
- **无印章的图片**：整图交给 GLM-OCR 兜底识别，文字只写入 `full_text`，`seal_text` 返回空数组。
- **CPU 推理**：GLM-OCR 为 0.9B 视觉模型，CPU 单枚印章识别约数秒~数十秒；默认串行处理（`OLLAMA_NUM_PARALLEL=1`）。

## 4. 与上游的对接

上游（如 dp-agt）将整页图（或印章区域图）POST 到 `/parse`，取 `has_seal` 与 `seal_text` 即可。字段语义以本服务为准：`has_seal` 表示「检测到印章」，`seal_text` 只包含印章文字。
