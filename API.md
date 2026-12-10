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

接收整页文档/图片（或已裁剪的印章图），定位红色印章并识别文字。

### 输入方式（三选一）

| 方式 | Content-Type | 字段 |
|---|---|---|
| 文件上传 | `multipart/form-data` | `file`（图片或 PDF） |
| JSON base64 | `application/json` | `image`（纯 base64 或 `data:image/...;base64,...`） |
| JSON 路径 | `application/json` | `image`（服务器本地文件路径） |

> 说明：离线运行，**不支持远程 URL** 输入。PDF 仅识别首页。
> 服务为 **HTTPS**（自签名证书），curl 需带 `-k`。

### 请求示例

```bash
# 文件上传
curl -k -X POST https://localhost:20003/parse -F 'file=@seal.png'

# base64
curl -k -X POST https://localhost:20003/parse \
  -H 'Content-Type: application/json' \
  -d '{"image":"<base64>"}'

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
| `has_seal` | bool | 是否识别到印章文字（无印章/识别失败为 false） |
| `seal_text` | []string | 印章文字行（已去除空行），兼容 doc-util 的 `seal_text` 语义 |
| `seal_regions` | []object | 每个印章区域；`bbox=[x1,y1,x2,y2]` 像素坐标，`text` 原文，`text_lines` 分行 |
| `full_text` | string | 全部识别文本 |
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

- **印章定位**：基于红色像素（HSV 双区间）检测，环形文字与中心文字会合并为同一枚印章。
- **蓝色/黑色印章**：无法被红色检测命中，会退回「整图识别」，仍可输出文字，但 `seal_regions` 的 bbox 为整图。
- **无印章的图片**：整图交给 GLM-OCR 识别，`seal_text` 返回识别到的文字。
- **CPU 推理**：GLM-OCR 为 0.9B 视觉模型，CPU 单枚印章识别约数秒~数十秒；默认串行处理（`OLLAMA_NUM_PARALLEL=1`）。

## 4. 与 doc-util 的对接

doc-util 的 `/extract/txt` 返回 `has_seal` 与 `seal_text` 字段。本服务返回同名字段，可作为印章识别的独立增强服务，上游将印章区域图（或整页图）POST 到 `/parse`，取 `seal_text` 即可。
