# CLAUDE.md — seal-util 项目开发规范

本文件是 seal-util（GLM-OCR 印章识别服务）项目的开发约定。Claude 在本项目下工作时必须遵守。

## 1. 敏感信息脱敏（最高优先级）

**所有**写入仓库的文档、代码注释、示例数据、日志说明、README、API 文档中，**禁止出现真实的人名、地名、公司名、统一社会信用代码、身份证号、电话、账号、车牌、具体票据/证照编号等敏感信息**。

- 需要举例说明时，一律使用**占位符/虚构值**，例如：
  - 公司名：`XX科技有限公司`、`XX集团有限公司`
  - 人名：`张三`、`李四`
  - 地名：`某市`、`XX省`、`某区`
  - 统一社会信用代码 / 证照编号：`91310000XXXXXXXX`、`5101XXXXXXXXXXXX`
  - 印章类型可用通用词：`财务专用章`、`合同专用章`、`公章`（这些是通用类别，不算敏感）
- 真实样例截图、真实 OCR 结果文本、真实测试数据，**不得**提交进仓库，也不得写进文档/注释。
- 从上游工具/命令输出里复制的文本，如果含真实敏感信息，必须先脱敏再写入文件。
- 例外：运行时日志、`/tmp` 临时文件、用户明确要求保留的真实测试数据不受此约束，但这些**不得被提交**。

## 2. 端口与部署约定

- 服务对外端口（容器内外）固定为 **20003**。
- 服务**强制 HTTPS**，使用自签名证书（`build/gen_cert.sh` 生成，SAN 含 `localhost`、`seal-util`、`127.0.0.1`）。**禁止回退 HTTP**。
- 纯 **CPU** 部署，禁止引入 PyTorch / vLLM / SGLang / GPU 依赖。

## 3. 模型与离线约束

- 模型为 `glm-ocr:q8_0`（GGUF 量化，Ollama/llama.cpp 运行时）。
- 模型在构建期下载到 `models/`（独立模型包，不入 git），运行时以目录挂载加载、**不进镜像**；Python 依赖在构建期下载并打进镜像。运行时全程离线。
- 模型来源是 Ollama registry（`registry.ollama.ai`），**不使用 HuggingFace**；Docker Hub 走 `docker.m.daocloud.io`；PyPI 走清华镜像；apt 走清华镜像。

## 4. 目录结构

```
seal-util/
├── app.py              # Flask 服务（红章定位 + GLM-OCR 识别）
├── entrypoint.sh       # 容器入口（先起 Ollama 再起 Flask）
├── requirements.txt    # CPU 依赖
├── build/              # Dockerfile / build.sh / delivery.sh / gen_cert.sh
├── deploy/             # deploy.sh（网桥）/ deploy-host.sh（host）
├── certs/              # 自签名证书（含私钥，不入 git）
├── models/             # 模型 GGUF（构建期下载，运行时挂载，不入 git）
└── .scratch/           # 构建产物（Ollama 运行时，不入 git）
```

- `certs/`、`models/` 和 `.scratch/` 均已被 `.gitignore` 忽略，不要提交。
- 修改 `app.py` 后先 `python3 -m py_compile app.py` 做语法检查；改 shell 脚本后先 `bash -n` 检查。

## 5. 对外接口对齐

- 返回字段 `has_seal`（bool）+ `seal_text`（[]string）与 doc-util 的 `/extract/txt` 保持一致。
- 上游 dp-agt 通过环境变量 `DP_DOC_SEAL_UTIL_URL`（配置 key 为 `doc.seal_util_url`）调用本服务，地址为 HTTPS（如 `https://seal-util:20003`）。
