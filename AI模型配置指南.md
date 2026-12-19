# AI 模型配置指南

> 适用版本：AIHUB 1.0.0（第 113 轮，2026-10-23 对照
> `app/core/provider_settings.py`、`app/api/model_api.py`、`.env.example` 重写）。
>
> 一句话：**界面「模型配置」页是首选；环境变量是首次部署/容器编排的入口。
> 解析优先级是「数据库默认项 > 环境变量」。**

---

## 一、五类提供商

| 提供商 | `AI_PROVIDER` 值 | 文本模型变量 | 默认端点 |
|--------|------------------|--------------|----------|
| 公司内网 | `company_internal` | `COMPANY_TEXT_URL` / `COMPANY_TEXT_KEY` / `COMPANY_TEXT_MODEL` | 内网网关地址，硬编码在 `app/core/provider_settings.py`（本指南不复制它） |
| 公网（通义千问 / DashScope） | `public` | `PUBLIC_TEXT_URL` / `PUBLIC_TEXT_KEY` / `PUBLIC_TEXT_MODEL` | `https://dashscope.aliyuncs.com/compatible-mode` |
| DeepSeek | `deepseek` | `DEEPSEEK_URL` / `DEEPSEEK_KEY` / `DEEPSEEK_MODEL` | `https://api.deepseek.com` |
| MiMo | `mimo` | `MIMO_URL` / `MIMO_KEY` / `MIMO_MODEL` | 必须显式给 `MIMO_URL` |
| OpenAI | `openai` | `OPENAI_URL` / `OPENAI_KEY` / `OPENAI_MODEL` | `https://api.openai.com` |

所有提供商都按 **OpenAI 兼容协议**调用：
`POST {base}/v1/chat/completions`（`base` 已带 `/v1` 时不会重复拼接）。

旧变量 `TONGYI_API_KEY` / `OPENAI_API_KEY` / `LLM_API_KEY` 仍会被读取，
但只作为兼容兜底；新部署请用上表的 `*_KEY` 形式。

---

## 二、四类模型

| 类型 | 用途 | 配置入口 |
|------|------|----------|
| **文本（text）** | 对话、RAG 问答、智能体、内容生成、PPT | 界面「模型配置」/ `AI_PROVIDER` + `*_TEXT_*` |
| **视觉（vision / multimodal）** | 图片理解、OCR | 界面「模型配置」/ `VISION_*` 或 `{PREFIX}_MULTIMODAL_*` |
| **向量（embedding）** | 知识库入库与检索 | 界面「模型配置」/ `EMBEDDING_*` 或 `{PREFIX}_EMBED_*` |
| **稀疏（embedding_sparse）** | ⚠ 界面可配置并探测连通性，但**检索链路尚未消费它**：BM25 那一路是自实现的 Okapi 算法（`app/retrieval/advanced_retriever.py:38`），不吃稀疏模型。`sparse_settings()` 的唯一消费方是模型管理自己的展示与探测接口（`app/api/model_api.py:292,311,564`） | 界面「模型配置」/ `SPARSE_*` 或 `{PREFIX}_M3_*` |

### 2.1 视觉模型

```bash
# 全局（优先级最高）
VISION_URL=https://dashscope.aliyuncs.com/compatible-mode
VISION_KEY=sk-xxx
VISION_MODEL=qwen-vl-max

# 或按提供商前缀
COMPANY_MULTIMODAL_URL=http://your-internal-url:port
COMPANY_MULTIMODAL_KEY=
COMPANY_MULTIMODAL_MODEL=qwen2.5-vl-32b-Instruct
```

`company_internal` 下显式配置 `COMPANY_MULTIMODAL_URL` 即可免 Key 使用内网视觉模型。

### 2.2 向量模型

来源优先级：**远程 OpenAI 兼容服务 > 本地 HuggingFace 权重**。

```bash
# 远程（推荐）
EMBEDDING_URL=http://your-embed-server:8000/v1
EMBEDDING_KEY=
EMBEDDING_API_MODEL=BAAI/bgem3

# 或按提供商前缀
COMPANY_EMBED_URL=http://your-internal-url:port/v1
COMPANY_EMBED_KEY=
COMPANY_EMBED_MODEL=BAAI/bgem3

# 本地（离线部署，二选一）
# 1) 把权重放到仓库根目录的 bge-base-zh-v1.5/
# 2) 指定 HuggingFace 仓库名或本地目录
EMBEDDING_MODEL=BAAI/bge-base-zh-v1.5
```

自检：

```bash
curl -s "http://127.0.0.1:8090/api/knowledge-base/embedding-status" | head
```

> **维度必须一致**：同一知识库内混用 768 维与 1024 维模型会直接报
> `Collection expecting embedding with dimension of 768, got 1024`。
> 界面在预览与状态检查时会主动比对，并给出「改用一致模型 / 清空重建 / 新建知识库」三条出路。

### 2.3 稀疏模型

```bash
SPARSE_URL=http://your-sparse-server:8000
SPARSE_KEY=
SPARSE_API_MODEL=BGE-M3

# 或 COMPANY_M3_URL / COMPANY_M3_KEY / COMPANY_M3_MODEL
```

> **更正（第 113 轮）**：这句原文写作「不配置稀疏服务时，混合检索会退回可用的分支并如实上报」。
> **不成立**：检索链路根本不读稀疏模型，所以「配了 / 没配」都不会改变检索结果，也就不存在所谓退回。
> 真正会「如实上报」的是另一处——策略层的大模型重排不可用时保持原序并在 `note` 写
> `rerank_fallback`（`app/rag/retrieval_strategies.py:326-331`）。

---

## 三、方式一：界面配置（推荐）

进入 **模型管理 → 模型配置**：

1. 顶部统计卡片显示四类模型各自的**当前生效项与来源**（界面 / 环境变量）；
2. **新增配置**：填类型、名称、提供商、模型 ID、服务地址（OpenAI 兼容根地址，
   **不含** `/v1`）、API Key、向量维度（选填）；
3. **设为当前**：立即生效，无需重启；所有调用路径（对话 / RAG / 智能体）一起切换；
4. **连通性探测**：单个或批量，结果（可用 / 认证失败 / 服务端异常 / 不可达 / 权重缺失 + 耗时）
   写回列表；
5. 密钥在响应中脱敏；编辑时留空表示不修改。

**解析优先级：数据库默认项 > 环境变量。** 界面配置并「设为当前」后接管；
未配置的类型仍走环境变量，两种方式可以共存。

删除某个配置后，若它是该类型唯一的默认项，系统会自动把同类另一条提升为默认。

---

## 四、方式二：环境变量

适合首次部署、CI、容器编排。完整键名见 `.env.example`。

```bash
# 选择提供商
AI_PROVIDER=public

# 公网文本模型
PUBLIC_TEXT_KEY=sk-xxx
PUBLIC_TEXT_MODEL=qwen-turbo

# 公网向量模型
PUBLIC_EMBED_KEY=sk-xxx
PUBLIC_EMBED_MODEL=text-embedding-v2
```

容器部署时用 `--env-file .env` 或 compose 的 `env_file` 把变量传进去。
**不要把密钥写进 `config.yaml` 或镜像。**

> `config.yaml` 的 `llm.provider` / `llm.model` / `llm.api_key` 是
> **LLMFactory 的兜底默认值**，不是「当前使用哪个模型」的权威源；
> 权威源是数据库里的模型配置。首次部署没配数据库时，它才会兜底。

---

## 五、故障排查

| 现象 | 检查 |
|------|------|
| 界面改了模型，调用还是走老的 | 看「模型配置」页顶部的「来源」：显示「环境变量」说明数据库里还没有默认项 |
| 401 / 403 | Key 错或过期；内网地址可能免 Key，公网必须填 |
| 404 | 服务地址多写/漏写 `/v1`；填根地址，系统会拼 `/v1/chat/completions` |
| 5xx | 网关连不到后端模型进程；在提供商侧或探测结果里看 |
| 不可达 | 地址/端口错、防火墙、内网未接入 |
| 本地向量「权重缺失」 | 项目根同名目录与 HuggingFace 缓存都没有；先下载 |
| 检索无结果 | 先看知识库页的维度提示与 `embedding-status` |
| 容器里模型密钥为空 | `.env` 没通过 `--env-file` / `env_file` 传进容器 |

更完整的界面操作与维度冲突处置见 [MODEL_SWITCH_GUIDE.md](MODEL_SWITCH_GUIDE.md)。
