# 模型配置与切换指南

## 两种配置方式

| 方式 | 适用场景 | 生效时机 | 持久化 |
|------|----------|----------|--------|
| **界面「模型配置」页**（推荐） | 日常使用、多模型并存 | **立即生效**，无需重启 | 数据库 |
| 环境变量 / `.env` 配置档 | 首次部署、CI、容器编排 | 需重启服务 | `.env` |

**解析优先级：数据库默认项 > 环境变量。**

也就是说：只要在界面上配置过并「设为当前」，就以界面为准；界面没配的才回落到环境变量。
这样界面切换立即生效，同时不破坏既有的环境变量部署方式。

---

## 方式一：界面配置（推荐）

进入 **模型管理 → 模型配置**。

### 四类模型

平台管理四类模型，各自独立选择：

| 类型 | 用途 | 典型配置 |
|------|------|----------|
| **文本模型** | 对话 / RAG 问答 / 智能体 / 内容生成 / PPT | Qwen3-32B、deepseek-chat |
| **视觉模型** | 图片理解 / OCR | qwen-vl-max |
| **向量模型** | 知识库入库与检索 | bgem3（1024 维）、bge-base-zh-v1.5（768 维） |
| **稀疏索引** | ⚠ 界面可配、可探测连通性，但**当前不参与检索**（BM25 是自实现算法，见 `AI模型配置指南.md` 第二节注记） | BGE-M3 |

### 切换当前使用的模型

1. 打开「模型配置」页
2. 在列表中找到目标模型
3. 点 **设为当前**
4. 立即生效——所有调用（对话、智能体、知识库……）都会走新模型

顶部统计卡片会显示每类**当前实际生效**的模型与来源（界面 / 环境变量）。

### 新增模型配置

点 **新增配置**，填写：

| 字段 | 说明 |
|------|------|
| 类型 | 文本 / 视觉 / 向量 / 稀疏 |
| 名称 | 展示名，如「内网 Qwen3-32B」 |
| 提供商 | 公司内网 / 百炼 / DeepSeek / OpenAI / MiMo / 本地模型 / 自定义 |
| 模型 ID | 服务端实际模型名，如 `Qwen3-32B-FP8` |
| 服务地址 | OpenAI 兼容根地址（**不含** `/v1`） |
| API Key | 内网与本地服务可留空 |
| 向量维度 | 选填；填了就用，不填则按模型名自动推断 |

> **本地模型**：提供商选「本地模型」，服务地址留空，模型 ID 填 HuggingFace 仓库名
> （如 `BAAI/bge-base-zh-v1.5`）。系统会自动探测本机已有的模型权重。

### 连通性探测

- **单个探测**：列表里每行都有「探测」按钮，结果（可用 / 不可用 + 耗时）会写回列表
- **全部探测**：一键体检所有已启用配置

探测判定分级：

| 结果 | 含义 |
|------|------|
| 正常 | 返回 2xx |
| 认证失败 | 401/403，服务可达但密钥无效 |
| 服务端异常 | 5xx，常见于网关连不到后端模型进程 |
| 不可达 | 连接被拒或超时，端口未监听 |
| 权重缺失 | 本地模型：项目目录与 HF 缓存里都没找到 |

### 密钥处理

- 响应中**不回传密钥明文**，只返回「是否已配置」
- 编辑时**留空表示不修改**，避免无法回显时被误清空

### 删除与接管

删除某个配置后，若它是该类型唯一的默认项，系统会**自动把同类另一条提升为默认**，
不会出现「该类没有默认」的真空状态。

---

## 方式二：环境变量

适合首次部署或容器编排场景。命名约定如下。

### 文本模型

```bash
# 选择当前提供商
AI_PROVIDER=company_internal     # company_internal / public / deepseek / mimo / openai

# 各提供商的连接配置（按前缀区分）
COMPANY_TEXT_URL=http://<内网网关地址>:50178
COMPANY_TEXT_KEY=
COMPANY_TEXT_MODEL=Qwen3-32B-FP8

PUBLIC_TEXT_URL=https://dashscope.aliyuncs.com/compatible-mode
PUBLIC_TEXT_KEY=sk-xxx
PUBLIC_TEXT_MODEL=qwen-turbo

DEEPSEEK_URL=https://api.deepseek.com
DEEPSEEK_KEY=sk-xxx
DEEPSEEK_MODEL=deepseek-chat
```

### 视觉模型

```bash
# 全局配置
VISION_URL=https://dashscope.aliyuncs.com/compatible-mode
VISION_KEY=sk-xxx
VISION_MODEL=qwen-vl-max

# 或按提供商前缀
COMPANY_MULTIMODAL_URL=...
COMPANY_MULTIMODAL_KEY=...
COMPANY_MULTIMODAL_MODEL=...
```

### 向量模型

```bash
# 全局配置
EMBEDDING_URL=http://<内网网关地址>:50180/v1
EMBEDDING_KEY=
EMBEDDING_API_MODEL=BAAI/bgem3

# 或按提供商前缀
COMPANY_EMBED_URL=...
COMPANY_EMBED_KEY=...
COMPANY_EMBED_MODEL=...
```

### 稀疏索引

```bash
SPARSE_URL=...
SPARSE_KEY=...
SPARSE_API_MODEL=BGE-M3

# 或 COMPANY_M3_URL / COMPANY_M3_KEY / COMPANY_M3_MODEL
```

### 本地向量模型

若不想配远程向量服务，可让系统使用本地权重：

```bash
# 方式一：指向本地目录或 HF 仓库名
EMBEDDING_MODEL=BAAI/bge-base-zh-v1.5

# 方式二：把模型放到项目根目录的 bge-base-zh-v1.5/
```

---

## 向量模型特别注意：维度必须一致

**这是最容易踩的坑。**

不同向量模型输出的向量维度不同：

| 模型 | 维度 |
|------|------|
| bge-base-zh-v1.5 | 768 |
| bge-large-zh-v1.5 | 1024 |
| bgem3 / BGE-M3 | 1024 |
| text-embedding-3-small | 1536 |

同一知识库内**必须使用同一个向量模型**。若库内已有 768 维向量、而当前模型输出 1024 维，
检索会直接报错：

```
chromadb.errors.InvalidArgumentError:
Collection expecting embedding with dimension of 768, got 1024
```

平台对此做了三重保护：

1. **向量集合按知识库隔离** —— 不同知识库可用不同模型，互不影响
2. **知识库页显示维度** —— 当前模型 + 库内实际维度一目了然
3. **上传前预览时校验** —— 维度不一致会给出三条出路

### 维度不一致时怎么办

| 处置 | 适用 |
|------|------|
| **改用与库内一致的模型** | 只想让检索恢复可用 |
| **清空并重建索引** | 想换用新模型，且能接受重新向量化全部文档 |
| **新建知识库** | 新模型用于新资料，与旧库互不干扰 |

---

## 常见问题

**Q：界面改了模型，但调用还是走老的？**

检查「模型配置」页顶部统计卡片显示的「来源」。若显示「环境变量」，
说明该类型在数据库里还没有配置——新增一条并「设为当前」即可接管。

**Q：向量模型探测正常，但检索没结果？**

多半是维度不一致。打开知识库页看「向量模型」卡片的提示，或调用
`GET /api/knowledge-base/embedding-status?kb_id=<id>` 查看 `dimension_check`。

**Q：本地模型探测显示「权重缺失」？**

系统会在两个位置查找：项目根目录下的同名文件夹、HuggingFace 缓存
（`~/.cache/huggingface/hub/models--<org>--<name>`）。都没有则需先下载。

**Q：密钥填错了会怎样？**

探测会返回「认证失败（401/403）」，但不会影响其他配置。

---

## 相关文档

- [AI 模型配置指南](AI模型配置指南.md) — 更详细的配置项说明
- [模型使用指南](MODEL_USAGE_GUIDE.md) — 各场景下的模型调用
