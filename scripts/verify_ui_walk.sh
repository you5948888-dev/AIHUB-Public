#!/usr/bin/env bash
# 41 页全站走查的「环境备齐 + 一把跑完」入口（第 88 轮）。
#
# 为什么需要它：走查要两样东西才**量得准** ——
#   ① 一个已起、能被播种的真服务（空库走查等于没走查：`verify_ui_walk.py`
#      自己会把「没播种」判负、退 **1**）；
#   ② 一个能用的浏览器栈（不可用则声明「无环境」，退 **4**）。
# 本地这两样由 `verify_ui_all.sh` 备齐；CI 里原先**没有**这条路，于是
# 「41 页走查」只在本地跑 —— 第 77 轮把守卫搬进 CI 时，明确把它排除在外
# （理由写在 `.github/workflows/ci.yml` 与 `docs/交接上下文.md` §10）。
#
# 本脚本把这段备齐写成**本地与 CI 共用的同一份**：起服务复用唯一来源
# `scripts/_ui_server.sh`（不另抄），桌面 + 窄屏各走一遍。
# 这样 CI 跑的就是本地跑的那一份，而不是「再抄一段、只在大机器上生效」。
#
# 用法：
#   bash scripts/verify_ui_walk.sh                  # 起服务 → 桌面走查 → 窄屏走查 → 停服务
#   AF_PORT=8099 bash scripts/verify_ui_walk.sh     # 换端口
#   AF_SKIP_SERVER=1 bash scripts/verify_ui_walk.sh # 服务已在跑（例如 verify_ui_all.sh 起的）
#
# 退出码：0 通过 / 1 页面有缺陷 / 2 尺子自检失败 / 3 没量到 / 4 无环境 —— 直传走查那把尺子。
set -u
PY="${AF_PY:-/c/Users/admin/.workbuddy-ai/binaries/python/versions/3.13.12/python.exe}"
PORT="${AF_PORT:-8098}"
DB="${AF_DB:-data/af_walk.db}"

cd "$(dirname "$0")/.." || exit 1
# 仓库根从脚本自身位置推导（第 39 轮）。`pwd -W` 是 git bash 专有，
# 给出 `D:/repo`（`sqlite:///` 与 `PYTHONPATH` 需要）；非 Windows 会失败，回落到 `pwd`。
AF_ROOT="$(pwd -W 2>/dev/null || pwd)"
# 第 81 轮：`.pylibs` 只配套上面那个托管解释器；`AF_PY` 一旦覆盖了解释器就不 export，
# 否则子进程在导入期崩，会被记成「真的有毛病」（详见 verify_ui_all.sh 同一段注释）。
[ -n "${AF_PY:-}" ] || export PYTHONPATH="$AF_ROOT/.pylibs"
. "$(pwd)/scripts/_ui_server.sh"

BASE="http://127.0.0.1:$PORT"
STARTED=0
if [ -z "${AF_SKIP_SERVER:-}" ]; then
  # 种子写的是**同一个库文件**（`verify_ui_walk.py` 直接经 DatabaseFactory 播种，
  # 不走 HTTP），所以这里把 DATABASE_URL 同时给服务与走查进程。
  export DATABASE_URL="sqlite:///$AF_ROOT/$DB"
  # 走查量的是 41 个页面本身的渲染，不是身份（第 143 轮：出厂默认已改为开启，
  # 不显式关掉的话每个页面都只量到同一个登录墙）。
  start_server "$PORT" "$DB" AF_AUTH_ENABLED=false
  STARTED=1
fi

RC=0
"$PY" scripts/verify_ui_walk.py "$BASE" || RC=$?
AF_VIEW=390x844 "$PY" scripts/verify_ui_walk.py "$BASE" || RC=$?

if [ "$STARTED" = "1" ]; then
  stop_server
fi
if [ "$RC" -ne 0 ]; then
  echo "走查未通过（exit=$RC）：0=通过 1=页面有缺陷 2=尺子自检失败 3=没量到 4=无环境" >&2
fi
exit "$RC"
