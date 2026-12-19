# AIHUB 模型使用指南

> 第 113 轮（2026-10-23）按当前实现重写。配置项细节见
> [AI模型配置指南.md](AI模型配置指南.md) 与 [MODEL_SWITCH_GUIDE.md](MODEL_SWITCH_GUIDE.md)。

## 快速开始

```bash
# 在仓库根目录（不是 D:\AIHUB\aihub 之类的手写路径）
python -m app.main
```

浏览器访问 <http://127.0.0.1:8090>，进入 **模型管理 → 模型配置**。

## 切换模型

### 方式一：界面（推荐，立即生效）

1. 打开「模型配置」页；
2. 找到目标模型，点 **设为当前**；
3. 不需要重启，对话 / RAG / 智能体 / 内容生成 / PPT 全部走新模型。

顶部卡片会显示当前生效项与来源（界面 / 环境变量）。优先级是
**数据库默认项 > 环境变量**。

### 方式二：环境变量（需要重启）

编辑项目根目录的 `.env`：

```bash
AI_PROVIDER=company_internal   # company_internal / public / deepseek / mimo / openai
COMPANY_TEXT_KEY=...
```

然后重启服务。环境变量在进程启动时读取；改完不重启不会生效。

### 方式三：`.env` 配置档（公司 / 公网）

仓库提供两个配置档（不提交真实密钥）：

```bash
python switch.py company   # 复制 .env.company -> .env
python switch.py public    # 复制 .env.public -> .env
python switch.py           # 查看当前
```

切换后需要重启服务。

> `switch_provider.py` 是早期脚本，它做**两件事**，只有一件有效：
> ① 写 `config/config.yaml` 的 `ai_models` —— 这份文件**已不被应用读取**，属于写了不生效；
> ② 同步本地 `.env` 的 `AI_PROVIDER`（`switch_provider.py:73-94`）—— 这条**才**生效，
> 且仍需重启。因为它同时污染 ①，优先用界面或手改 `.env`，别把它当切换入口。

## 各提供商

| 提供商 | 优点 | 前提 |
|--------|------|------|
| `company_internal` | 速度快、内网免费 | 在公司网络；`COMPANY_TEXT_KEY`（内网可免 Key） |
| `public` | 随时随地可用 | `PUBLIC_TEXT_KEY`（DashScope） |
| `deepseek` | 性价比高 | `DEEPSEEK_KEY` |
| `mimo` | 国产模型 | `MIMO_URL` + `MIMO_KEY` |
| `openai` | 国际标准 | `OPENAI_KEY` |

## 常见问题

**Q：切换后需要重启吗？**
- 界面「设为当前」：不需要；
- 改 `.env` / `AI_PROVIDER`：需要重启。

**Q：怎么查看当前用的是哪个？**
访问「模型配置」页顶部卡片，或：

```bash
curl -s http://127.0.0.1:8090/api/models/current
```

**Q：可以同时用多个提供商吗？**
可以。四类模型（文本 / 视觉 / 向量 / 稀疏）各自选择；同一个类型也可以配置多条，
但只能有一条「当前」。不同知识库可以使用不同的向量模型。

**Q：密钥放哪？**
只放本地 `.env`（已被 `.gitignore` 忽略），或界面里配置（落库、响应脱敏）。
不要写进 `config.yaml`、镜像、Issue 或日志。
