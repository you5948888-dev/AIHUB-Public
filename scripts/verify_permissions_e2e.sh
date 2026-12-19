#!/usr/bin/env bash
# 权限端到端验收：起一个带鉴权的真服务，跑完自己关掉。
#
# 用法：bash scripts/verify_permissions_e2e.sh
#
# 为什么必须写在一个脚本里一次执行：分开调用时，Bash 调用返回后
# 后台服务会被杀掉，脚本就再也连不上它。
#
# 两个前置校验（第 25 轮踩出来的，缺了会让结论完全失真）：
#   1. 端口必须空闲。残留服务占着端口时新服务 bind 失败（日志里一行
#      `Errno 10048`），而脚本照样把请求发给**旧代码**——
#      「全红」看着像产品缺陷，其实是在测上一版。
#   2. 新进程必须活着。只探 /health 不够：旧服务也会回 200。
set -u
PY="${AF_PY:-/c/Users/admin/.workbuddy-ai/binaries/python/versions/3.13.12/python.exe}"
PORT="${AF_PORT:-8100}"
DB="${AF_DB:-data/af_perm.db}"
JWT_SECRET="${AF_JWT_SECRET:-perm-verify-secret-0123456789abcdefghijklmnop}"
ADMIN_PASSWORD="${AF_ADMIN_PASSWORD:-verify-admin-2026}"

cd "$(dirname "$0")/.." || exit 1
# 仓库根从脚本自身位置推导（第 39 轮）——理由见 verify_ui_all.sh 里的同一段注释。
AF_ROOT="$(pwd -W)"
# 第 81 轮：`.pylibs` 只配套上面那个托管解释器；`AF_PY` 一旦覆盖了解释器，
# 再 export 它会让子进程在导入期崩，并被记成「真的有毛病」（理由详见
# verify_ui_all.sh 里的同一段注释）。
[ -n "${AF_PY:-}" ] || export PYTHONPATH="$AF_ROOT/.pylibs"

# 起服务：唯一来源 `scripts/_ui_server.sh`（第 88 轮收口，与 verify_ui_all.sh 同一份）。
# 这里原先内联着一段近乎逐字重复的实现 —— 端口预检、60 次探测都对，
# 但**漏了 `--noproxy '*'`**（本环境 shell 可能带着 http_proxy），正是「抄两份就会抄错一份」的现成例子。
. "$(pwd)/scripts/_ui_server.sh"
# 第 144 轮：出厂默认开着验证码。尺子（verify_ui_permissions.py）与 HTTP 侧的
# 登录助手都从这个目录读出图上的字 —— 两边指同一处，否则尺子会「解不开图」。
export AF_CAPTCHA_DIR="$AF_ROOT/data/af_perm_captcha"
start_server "$PORT" "$DB" \
  AF_AUTH_ENABLED=true \
  AF_JWT_SECRET="$JWT_SECRET" \
  AF_ADMIN_PASSWORD="$ADMIN_PASSWORD"

AF_BASE="http://127.0.0.1:$PORT" \
AF_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
"$PY" scripts/verify_ui_permissions.py
RC=$?

stop_server
echo "---- 服务日志尾部 ----"
tail -25 "$AF_SERVER_LOG"
exit $RC
