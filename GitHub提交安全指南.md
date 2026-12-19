# GitHub 提交安全指南

> 第 113 轮（2026-10-23）按当前仓库重写。密钥治理的正式流程见
> [SECURITY.md](SECURITY.md)；部署见内部的 `docs/生产环境部署指南.md`
> （**`docs/` 不随仓库分发**，公开仓库点不开）。

## 一条硬规则

**真实密钥只放本地 `.env`。** 仓库里只允许出现键名（`.env.example`）。

- `.env` 已被 `.gitignore` 忽略；
- 仓库根的 `config.yaml` 是运行配置，**不写密钥**；
- `config/` 目录是历史配置，不参与运行，也不要往里放真实值；
- 模型密钥优先通过环境变量注入，或在界面「模型配置」里保存（落库、响应脱敏）。

## 提交前检查

### 1. 看将要提交什么

```bash
git status --short
git diff --cached
```

不要无脑 `git add .`。按文件名暂存，确认没有 `.env`、`data/`、`logs/`、
`knowledge_base/`、备份文件或密钥。

### 2. 跑密钥扫描

```bash
python scripts/check_secret_scan.py       # 当前被跟踪文件
python scripts/check_history_secrets.py   # 历史提交
```

判据：

- `check_secret_scan.py`：被跟踪文件里不允许出现密钥模式；
- `check_history_secrets.py`：**新增**命中一律判负；已知暴露逐条登记（见 SECURITY.md）；
  测试夹具按**具体指纹**逐条放行（`BENIGN_FIXTURES`，只许 `tests/` 与 `scripts/`），
  不按路径放行 —— 同一路径的其它命中仍会判负。

### 3. 确认 `.gitignore` 生效

```bash
git check-ignore -v .env
```

应输出匹配的忽略规则。`.env`、`data/`、`logs/`、`docs/`（除 README）、
`.pylibs/` 等都不应进入版本库。

> `.gitignore` 用的是通配 `.env.*` + 例外 `!.env.example`（`.gitignore:29-31`），
> 所以本地配置档 `.env.company` / `.env.public` **也**被忽略 —— 这两份里是带真实
> 密钥的（各一条 provider key），由 `switch.py` 复制成 `.env`。别因为「名字里有 env
> 又不是 .env」就以为要提交它们；反过来，唯一允许进仓库的是 `.env.example`（只有键名）。

### 4. 启动配置自检

```bash
python -m app.main
# 看启动日志：开启鉴权后，JWT 密钥来源应为 env:AF_JWT_SECRET
```

若日志显示「进程内随机生成」，说明 `AF_JWT_SECRET` 没设或名字写错；
这不影响本地试用，但重启会让所有登录失效。

> `.env.example` 出厂把 `AF_AUTH_ENABLED` 设为 **true**（与 `config.yaml` 的
> `auth.enabled: true` 一致，第 143 轮 D54）。克隆后直接跑起来先看到登录页，
> 管理员初始口令在启动日志里打印一次；**部署到局域网/生产时还必须**固定
> `AF_JWT_SECRET` —— 不填 = 每次重启全员掉登录。
> 只想本机免登录试用，才显式设 `AF_AUTH_ENABLED=false`。

## 克隆后的配置

```bash
git clone https://github.com/you5948888-dev/AIHub.git
cd AIHub

cp .env.example .env
# 编辑 .env：
#   AI_PROVIDER=company_internal
#   COMPANY_TEXT_KEY=...
#   AF_AUTH_ENABLED=true
#   AF_JWT_SECRET=<openssl rand -base64 48>

python -m app.main
```

模型也可启动后在「模型管理 → 模型配置」页配置，不必写进 `.env`。

## 密钥泄露了怎么办

顺序不能反：

1. **先去服务方后台吊销（revoke）旧密钥** —— 只改本地文件不够，泄露过的 key 永不复活；
2. 重新签发新密钥，写入本地 `.env`；
3. 若曾误提交：`git rm --cached .env`，并从历史里清除；进过历史的密钥一律视为已泄露；
4. 轮换所有相关密钥；
5. 重跑 `scripts/check_secret_scan.py` 与 `scripts/check_history_secrets.py`。

## 不要做

- 不要把密钥贴进 Issue、PR、日志、截图或提交信息；
- 不要把真实内网地址写进公开文档；
- 不要用 `git add -f` 绕过 `.gitignore`；
- 不要在 `config.yaml` 里填 `api_key`（它会被提交）；
- 不要为了「先跑起来」把 `.env` 改名成 `env.txt` 再提交。
