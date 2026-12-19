#!/usr/bin/env bash
# 横向验收一把梭：一份服务跑完所有端到端脚本，再换「鉴权开启」的服务跑鉴权两项。
#
# 用法：bash scripts/verify_ui_all.sh
#
# 两个前置校验（第 25 轮踩出来的）：
#   1. 端口必须空闲——残留服务占着端口时新服务 bind 失败，脚本照样打旧代码；
#   2. 新进程必须活着——只探 /health 不够，旧服务也会回 200。
#
# 另一条同样重要的：**脚本进程也要拿到 `DATABASE_URL`**。少了它有两层后果：
#   · `verify_ui_walk.py` 会**跳过播种**（它只在有 DATABASE_URL 时播种）——
#     空库走查等于没走查，33/33 全绿是假的；
#   · `verify_ui_content.py` / `verify_ui_ppt.py` 直接报错退出。
set -u
PY="${AF_PY:-/c/Users/admin/.workbuddy-ai/binaries/python/versions/3.13.12/python.exe}"
cd "$(dirname "$0")/.." || exit 1
# 仓库根从**脚本自身位置**推导，不写死盘符（第 39 轮）。起因是目录改名：
# 原先这里写死 `D:/Agentflow`，改名后 12 个脚本一起失效——而它们恰恰是
# 「用来验证代码对不对」的那批，最不该在改名时集体失灵。
# `pwd -W` 是 git bash 专有：给出 `D:/repo` 形式的 Windows 路径，
# 正是 `sqlite:///` 与 `PYTHONPATH` 需要的写法（`pwd` 只会给 `/d/repo`，
# Windows 版 python 认不出，会去当前盘根下找一个不存在的目录）。
AF_ROOT="$(pwd -W)"
# 第 81 轮：`.pylibs` 是 **cp313 二进制**，只配套上面那个托管解释器。
# 一旦用 `AF_PY` 换成别的解释器（第 77 轮加的那个逃生口，CI 就是 `AF_PY=python`），
# 再 export 它，脚本的子进程会在**导入期**崩（实测 `pydantic_core._pydantic_core`），
# 而崩掉会被记成 **rc=1「真的有毛病」** —— `verify_db_sources` 那条会变成
# `db_sources(exit=1)` 的假失败。所以只在自己没被覆盖时才 export。
[ -n "${AF_PY:-}" ] || export PYTHONPATH="$AF_ROOT/.pylibs"
# 严格档（第 37 轮）：各体检脚本的 `min_checks` 下限取的是**记录下来的实测值**。
# 不打开这一档时，`实测 > 下限` 什么都不发生 —— 含义是**闸门比记录时松了**
# （有人把下限改小，或者加了断言却没重新记录），而界面上完全看不出来。
# 这里打开它，正漂移直接判失败（退出码 5）。
# **只在这里打开**：这是种子化的环境，实测值必须是确定的
# （第 35、36 两轮横向运行里，19 次调用「实测 == 下限」逐字成立）。
# 本地手工跑单个脚本时不开，免得撞上无关的失败。
export AF_UI_STRICT_FLOOR=1
mkdir -p data logs

FAILED=()
# 「没量成」（退出码 4：服务没起 / 浏览器栈不可用）单独记 —— 见 record_rc()。
NO_ENV=()

# 起服务 / 停服务：唯一来源是 `scripts/_ui_server.sh`（第 88 轮收口）。
#
# 这里原来内联着 `start_server` / `stop_server` 两个函数（端口预检、60 次探测、
# `--noproxy '*'`）—— 与 `verify_permissions_e2e.sh` 里那段**近乎逐字重复**：
# 改一处不会改另一处，正是本项目的「一个语义抄多份，就会被抄错（份数 − 正确份数）次」。
# 现在只留**一处**（下面这行 source），三个调用方共用：
# `verify_ui_all.sh` / `verify_permissions_e2e.sh` / `verify_ui_walk.sh`（CI 的走查也走它）。
# 三条前置校验与退出码 2/3/4 的完整理由写在该库的文件头。
. "$(pwd)/scripts/_ui_server.sh"

# 一个判定入口：把「没量成」和「有毛病」**分开记**（第 80 轮）。
#
# 为什么必须分开：退出码 4 是共享尺子声明的 `EXIT_NO_ENV` ——「目标根本不在」
# （服务没起、浏览器栈没装/起不来），它证明的是**这一轮没量成**，
# 而不是「页面有毛病」。两者的修法完全相反（去起环境 vs 去改代码），
# 混在一起就会出现「汇总行说『以下脚本未通过』，而真相是浏览器没装」——
# 正是本项目反复吃亏的那条：**把一种失败说成另一种失败**。
# （`final_sweep.py` 早就是这个约定：返回 4 = 证据不全，不算通过。）
record_rc() {
  local label="$1" rc="$2"
  if [ "$rc" -eq 4 ]; then
    NO_ENV+=("$label")
  elif [ "$rc" -ne 0 ]; then
    FAILED+=("$label")
  fi
  return 0
}

run_one() {
  local name="$1"; shift
  local log="logs/verify-ui-${name}.log"
  echo "---------- $name ----------"
  run_with_env "$@" > "$log" 2>&1
  local rc=$?
  echo "  $name -> exit=$rc | $(tail -3 "$log" | tr -d '\r' | tr '\n' ' ')"
  record_rc "$name" "$rc"
  return 0
}

# ============ 第一组：鉴权**显式关闭**（第 143 轮起出厂默认是开启）============
# 这一组量的是页面本身（裁剪、字段、导航），不是身份 —— 让登录墙挡在前面
# 等于每个页面都只量到同一个登录页。所以这里**显式**关掉鉴权，不再依赖默认值：
# 出厂默认改成开启之后，靠「默认配置」这四个字已经量不到原来的东西了。
export AF_BASE="http://127.0.0.1:8098"
export DATABASE_URL="sqlite:///$AF_ROOT/data/af_horiz.db"
start_server 8098 data/af_horiz.db AF_AUTH_ENABLED=false

run_one walk          "$PY" scripts/verify_ui_walk.py http://127.0.0.1:8098
run_one walk_narrow   AF_VIEW=390x844 "$PY" scripts/verify_ui_walk.py http://127.0.0.1:8098
# 走查的**两条非空性判据**单独抓出来打进汇总行（第 48 轮新增）。
#
# 为什么 run_one 判了退出码还要再判一次：退出码 1 有多个来源
# （脚本错误 / 失败请求 / 可疑文案 / 未播种 / 有空页），而这两条钉的是
# **「走查到底查全了没有」**这一种 —— 它一旦不成立，上面那些「0 个页面有问题」
# 就全部不可采信。分开报才判得清根因（第 46/47 轮两次的同一个理由）。
#
# 判据措辞来自 `verify_ui_walk.py` 的 `check()`，输出形如
# `  [PASS] 非空性：每一页都真的量到了内容  — 量到内容 33/33 页（字符数 ≥ 30）`
# 改那边的措辞要同时改这里。
WALK_MEASURED=$(grep -a -oE '量到内容 [0-9]+/[0-9]+ 页' logs/verify-ui-walk.log | head -1)
WALK_SEEDED=$(grep -a -c '\[PASS\] 播种已执行' logs/verify-ui-walk.log || true)
echo "  walk 非空性 -> ${WALK_MEASURED:-量到内容 ?/? 页} · 播种已执行（[PASS] 条数）${WALK_SEEDED:-0}（必须为 1）"
echo "  walk_narrow  非空性 -> $(grep -a -oE '量到内容 [0-9]+/[0-9]+ 页' logs/verify-ui-walk_narrow.log | head -1)"
[ "${WALK_SEEDED:-0}" = "1" ] || FAILED+=("walk(未播种：空库走查看不出数据量相关的缺陷)")

run_one narrow        "$PY" scripts/verify_ui_narrow.py http://127.0.0.1:8098
run_one admin         "$PY" scripts/verify_ui_admin.py http://127.0.0.1:8098
run_one kb_refresh    "$PY" scripts/verify_ui_kb_refresh.py http://127.0.0.1:8098
# 支持的文档格式（第 30 轮新增）：一个事实原先被声明了四处，
# 其中界面上那句还漏了 .markdown —— 界面在说一个错误的事实。
# 本脚本在真浏览器里比对「界面念出来的」与「接口给的」是否逐字一致。
run_one formats       "$PY" scripts/verify_ui_formats.py http://127.0.0.1:8098
# 配置来源唯一化（第 31 轮新增）：database.url 原先有三处声明、两个不同默认值，
# 而且 .env 里那条是**相对路径**（按 cwd 解释）—— 从 app/ 目录启动会连到
# 第二个空库。本脚本用真子进程验「三个 cwd 解析出同一个库」、
# 「init-db 与 app 落同一个库」、「config/config.yaml 不参与运行时」，
# 并起一台真服务验 DATABASE_URL 真的生效。**它自己起服务，不依赖 8098。**
#
# 第 41 轮：它原本是**最后一把自造判定**的尺子（`return 0 if ok == len(RESULTS) else 1`
# —— RESULTS 为空时报绿）。现已接共享尺子，这里除了判退出码，再判一次
# 「量了多少条」——否则「23/23」与「0/0」在汇总行里长得一样。
echo "---------- db_sources ----------"
"$PY" scripts/verify_db_sources.py > logs/verify-ui-db_sources.log 2>&1
DB_RC=$?
DB_COUNT=$(grep -a -oE '量了 [0-9]+ 条断言' logs/verify-ui-db_sources.log | head -1)
DB_VERDICT=$(grep -a -oE '尺子判定：[^ ]*' logs/verify-ui-db_sources.log | head -1)
DB_PASS=$(grep -a -oE '^[0-9]+/[0-9]+ 项通过' logs/verify-ui-db_sources.log | head -1)
echo "  db_sources -> exit=$DB_RC | ${DB_PASS:-?/?} · ${DB_COUNT:-量了 ? 条断言} · ${DB_VERDICT:-尺子判定：?}"
[ "$DB_RC" -eq 0 ] || FAILED+=("db_sources(exit=$DB_RC)")
run_one iq            "$PY" scripts/verify_ui_iq.py http://127.0.0.1:8098
run_one deeplink      "$PY" scripts/verify_ui_deeplink.py http://127.0.0.1:8098
run_one tracing       "$PY" scripts/verify_ui_tracing.py http://127.0.0.1:8098
run_one agents        "$PY" scripts/verify_ui_agents.py http://127.0.0.1:8098
run_one models        "$PY" scripts/verify_ui_models.py http://127.0.0.1:8098
run_one evaluation    "$PY" scripts/verify_ui_evaluation.py http://127.0.0.1:8098
run_one reflection    "$PY" scripts/verify_ui_reflection.py http://127.0.0.1:8098
# 第 103 轮（H8）：异步架构验收此前只在 `final_sweep.HORIZONTAL` 里，
# 浏览器横向验收**从来没跑过它**（两份清单手工维护导致的真实漂移）。
run_one async         "$PY" scripts/verify_ui_async.py http://127.0.0.1:8098
run_one workflow      "$PY" scripts/verify_ui_workflow.py http://127.0.0.1:8098
run_one content       "$PY" scripts/verify_ui_content.py http://127.0.0.1:8098
run_one ppt           "$PY" scripts/verify_ui_ppt.py http://127.0.0.1:8098
run_one editor        "$PY" scripts/verify_ui_editor.py http://127.0.0.1:8098
# 列表接口契约（第 38 轮改造）：原先只用 run_one 判退出码，而它报「失败 0」时
# 与「清单里一项都没问过」同形 —— 与第 35 轮裁剪体检修的是**完全同一个缺陷**。
# 同一份日志里 field_contract / ui_ruler_contract 都把「扫了多少」打出来
# 且这里会断言它，只有 list_contract 两样都没有。
#
# 现在尺子接了共享尺子（非空性 + 下限 + 统一退出码），这里再补一条
# **领域不变式**：清单只该列「返回集合」的接口，所以「跳过」必须恒为 0 ——
# 任何非 0 都意味着某个接口不再返回集合（第 38 轮实测到的
# `/api/models/list` 就是这种情况，它已从清单里删掉）。
# 退出码判**走 `record_rc`**（第 82 轮修正）：它把「没量成」(4) 记进 `NO_ENV`、其余非 0
# 记进 `FAILED` —— 本尺子有一条「连不上服务 → 无环境(4)」通路（第 66 轮），原先的
# 「非 0 一律算失败」会把「没量成」误报成「未通过」。非空性（3）与下限陈旧（5）仍是失败，不放宽。
echo "---------- list_contract ----------"
"$PY" scripts/check_list_contract.py http://127.0.0.1:8098 > logs/verify-ui-list_contract.log 2>&1
LC_RC=$?
LC_SELF=$(grep -a -oE '尺子自检 (通过|失败)' logs/verify-ui-list_contract.log | head -1)
LC_COUNT=$(grep -a -oE '量到 [0-9]+/[0-9]+ 个接口' logs/verify-ui-list_contract.log | head -1)
LC_SKIP=$(grep -a -oE '跳过 [0-9]+' logs/verify-ui-list_contract.log | head -1)
echo "  list_contract -> exit=$LC_RC | ${LC_SELF:-尺子自检 未打印} · ${LC_COUNT:-量到 ?/?} · ${LC_SKIP:-跳过 ?} · $(grep -a -oE '尺子判定：[^ ]*' logs/verify-ui-list_contract.log | head -1)"
# 第 82 轮：`check_list_contract.py` 有一条「连不上服务 → 无环境(4)」通路
# （第 66 轮加的），消费端必须把 4 与 1 **分开记**（同第 80 轮 `record_rc` 的规矩）——
# 原先这里 `-eq 0` 会把「没量成」记成「未通过」，正是本项目反复吃亏的
# 「把一种失败说成另一种失败」。下面三条只在真跑到「自检 / 跳过 / 分页判据」
# 时才判得成立（rc=4 时它们压根没打印，判了也是假失败）。
record_rc "list_contract(exit=$LC_RC)" "$LC_RC"
if [ "$LC_RC" -ne 4 ]; then
  [ "${LC_SELF:-x}" = "尺子自检 通过" ] || FAILED+=("list_contract(${LC_SELF:-尺子自检 未打印})")
  [ "${LC_SKIP:-x}" = "跳过 0" ] || FAILED+=("list_contract(${LC_SKIP:-跳过 ?}≠跳过 0)")
  # 第 49 轮：OpenAPI 读不到时，分页判据会静默退化成「一律有分页」——
  # 那时 fail 数偏多但与真实截断风险不可比。这一行的存在就是「判据没漂」的证据。
  grep -a -q '\[PASS\] OpenAPI 可读' logs/verify-ui-list_contract.log \
    || FAILED+=("list_contract(OpenAPI 不可读：分页判据已退化成「一律有分页」)")
fi
# 裁剪体检（第 28 轮新增）：33 页 × 两种视口，找「内容被容器无声裁掉」的地方。
# 它是第 26~28 轮那一族缺陷（顶栏被裁 / 昵称撑爆 / 侧栏药丸硬切 /
# 模型下拉被裁 / 画布节点不可达 / 端口只剩半圆）的统一尺子——
# 自带「注入已知缺陷」的尺子自检，自检不过则这次的数字不采信。
run_one clipped       "$PY" scripts/check_clipped_content.py http://127.0.0.1:8098

stop_server

# ============ 第二组：鉴权开启 ============
# 两个脚本**各起一台服务**。理由：`auth` 层的防爆破配额是
# 「同一 IP、60 秒内 5 次**失败**登录」，而这两个脚本都会**故意**制造失败登录
# （验「错口令被拒」「停用后登录被拒」）。共用一台服务时，第二个脚本会继承
# 第一个的失败计数，于是它自己的**成功**登录也被 429 掉——
# 验收结果取决于执行顺序，正是第 26 轮「环境没就绪会让验收结果完全失真」那一类。
export DATABASE_URL="sqlite:///$AF_ROOT/data/af_horiz_auth.db"
export AF_ADMIN_PASSWORD="horiz-admin-2026"
# 第 144 轮：鉴权组的两台服务都用出厂默认（验证码开着）。尺子要**读得出图上的字**
# 才能走完登录，所以两边指向同一个共享目录（与服务端 app/core/captcha.py 同口径）。
export AF_CAPTCHA_DIR="$AF_ROOT/data/af_horiz_auth_captcha"

export AF_BASE="http://127.0.0.1:8101"
start_server 8101 data/af_horiz_auth.db \
  AF_AUTH_ENABLED=true \
  AF_JWT_SECRET="horiz-verify-secret-0123456789abcdefghijklmn" \
  AF_ADMIN_PASSWORD="horiz-admin-2026"
run_one auth        "$PY" scripts/verify_ui_auth.py
stop_server

export AF_CAPTCHA_DIR="$AF_ROOT/data/af_horiz_perm_captcha"
export AF_BASE="http://127.0.0.1:8102"
start_server 8102 data/af_horiz_perm.db \
  AF_AUTH_ENABLED=true \
  AF_JWT_SECRET="horiz-verify-secret-0123456789abcdefghijklmn" \
  AF_ADMIN_PASSWORD="horiz-admin-2026"
run_one permissions "$PY" scripts/verify_ui_permissions.py
stop_server

# ============ 不需要服务的一项 ============
# 字段契约体检是**启发式**的：它列出「前端读的字段名不在接口返回键里」的候选，
# 需要人工逐条确认。第 24 轮实测 16 处，本轮必须持平——
# 数量涨了才说明新代码引入了新读法，所以这里按「数量」判定，不按退出码。
#
# 第 33 轮补：**退出码要单独判，且要把尺子自检的状态打出来。**
# 第 40 轮改：退出码约定**接共享尺子**（0 = 量够了且无失败、2 = 自检失败、
# 3 = 没量即扫到的读取处数低于下限、4 = 环境不可用）。
# 所以这里判的是「<= 1」，不是「== 0」—— 可疑字段是常态（16 处），不是失败。
# 而 2/3/4 必须单独报出来：此时尺子**不可信**，但单看数量会把它显示成
# 「数字变了」，正是本项目反复吃亏的「把一种失败说成另一种失败」。
#
# **第 40 轮新增的最重要一条**：把「扫到的字段读取处数」也打出来。
# 改造前这把尺子**没有下限**——收尾是 `return 1 if bad else 0`，一处都扫不到时
# `bad` 必然是 0，于是它**返回 0 报「干净」**，「尺子瞎了」与「页面干净」同形。
# 现在下限锚在脚本里的 `MIN_READS`，runner 这层把实测值一并报出来供人核对。
echo "---------- field_contract ----------"
"$PY" scripts/check_field_contract.py > logs/verify-ui-field_contract.log 2>&1
FC_RC=$?
FC_SELF=$(grep -a -oE '尺子自检 (通过|失败)' logs/verify-ui-field_contract.log | head -1)
SUSPECT=$(grep -a -oE '\[可疑\] [0-9]+ 个字段名' logs/verify-ui-field_contract.log | grep -a -oE '[0-9]+' | head -1)
FC_READS=$(grep -a -oE '字段读取 [0-9]+ 处' logs/verify-ui-field_contract.log | grep -a -oE '[0-9]+' | head -1)
FC_VERDICT=$(grep -a -oE '尺子判定：(通过|失败|没量|下限陈旧)' logs/verify-ui-field_contract.log | head -1)
echo "  field_contract -> ${FC_SELF:-尺子自检 未打印} · ${FC_VERDICT:-判定未打印} · 扫到字段读取 ${FC_READS:-?} 处（下限 240）"
echo "                    可疑字段名 ${SUSPECT:-?} 处（第 24 轮为 16，持平即通过）"
if [ "$FC_RC" -ne 0 ]; then
  FAILED+=("field_contract(exit=$FC_RC：${FC_VERDICT:-判定未打印})")
fi
[ "${SUSPECT:-0}" = "16" ] || FAILED+=("field_contract(可疑 ${SUSPECT:-?}≠16)")
# 扫到的读取处数必须像模像样 —— 它掉下来就说明扫描本身出了问题（见上）。
# 这里用与脚本内 `MIN_READS` 同口径的 240，实测 251。
[ "${FC_READS:-0}" -ge 240 ] 2>/dev/null || FAILED+=("field_contract(扫到读取 ${FC_READS:-?}<240：扫描可能坏了)")
# 「未打印」也算失败（第 40 轮与 static_guard_teeth 一并修）：上面那条退出码判据
# 只在脚本**正常退出**时有效；若它在打印自检结论前就崩了，报告写「未打印」而
# 退出码可能是 1 —— 那时只判退出码会放过。措辞与 list_contract 那条一致。
[ "$FC_SELF" = "尺子自检 通过" ] || FAILED+=("field_contract(自检未通过：${FC_SELF:-未打印})")

# 体检尺子自身的契约（第 34 轮新增）：18 个 verify_ui_*.py 原先各自抄了一份
# check()，收尾都是 `0 == len(RESULTS)` / `all([])` / `空 failed 列表` ——
# 三种写法在**断言数为 0 时全部报绿**。一把一次都没量的尺子，和一把量了 86 条
# 全过的尺子输出完全相同。本轮把它们统一接到 scripts/_ui_ruler.py，
# 由它把「断言数低于下限」判成独立的失败档（退出码 3）。
#
# 这里判的是「未达契约的脚本数 == 0」，并且**必须把自检状态打出来**：
# 自检失败（退出码 2）时脚本不打印报告，只判数量会把「尺子坏了」显示成
# 「数量变了」——正是本项目反复吃亏的「把一种失败说成另一种失败」。
#
# **第 42 轮修正**：原先写 `-le 1`，含义是「0 与 1 都算过」——**1 是「有失败」**，
# 这是把真失败当成功接受了。
# 实证：本脚本有两个失败来源 —— `per_file`（未达契约的脚本）**与**
# `global_problems`（全局问题，如「一个调用点都没扫到」）。前者会打印
# `其中 N 个未达契约`（下面判了），后者打印 `[可疑] <文本>`（**原先无人检查**）。
# 于是「per_file 为空、global_problems 非空」时：脚本退 **1**，
# 而 `未达契约 0` 与 `尺子自检 通过` 都成立 → 原判据放行。
# 修法：`rc == 0` 唯一成功 + 补一条 `[可疑]` 不得出现的判据。
echo "---------- ui_ruler_contract ----------"
"$PY" scripts/check_ui_ruler_contract.py > logs/verify-ui-ui_ruler_contract.log 2>&1
UC_RC=$?
UC_SELF=$(grep -a -oE '尺子自检 (通过|失败)' logs/verify-ui-ui_ruler_contract.log | head -1)
UC_BAD=$(grep -a -oE '其中 [0-9]+ 个未达契约' logs/verify-ui-ui_ruler_contract.log | grep -a -oE '[0-9]+' | head -1)
UC_SUSPECT=$(grep -a -c '\[可疑\]' logs/verify-ui-ui_ruler_contract.log | head -1)
echo "  ui_ruler_contract -> exit=$UC_RC | ${UC_SELF:-尺子自检 未打印} · 未达契约 ${UC_BAD:-?} 个脚本（必须为 0） · 全局可疑 ${UC_SUSPECT:-?} 条（必须为 0）"
[ "$UC_RC" -ne 0 ] && FAILED+=("ui_ruler_contract(exit=$UC_RC：自检失败 / 有失败 / 没量)")
[ "${UC_BAD:-x}" = "0" ] || FAILED+=("ui_ruler_contract(未达契约 ${UC_BAD:-?}≠0)")
# `global_problems`（`[可疑] <文本>`）原先无人检查 —— 它是「per_file 为空但
# 尺子仍判失败」的唯一出口，正是本轮实证到的那条。
[ "${UC_SUSPECT:-0}" = "0" ] || FAILED+=("ui_ruler_contract(全局可疑 ${UC_SUSPECT:-?}≠0)")
# 同 field_contract：退出码正常但自检那一行没打出来，也算失败（第 40 轮）。
[ "$UC_SELF" = "尺子自检 通过" ] || FAILED+=("ui_ruler_contract(自检未通过：${UC_SELF:-未打印})")

# 纯静态守卫的普查（第 39 轮新增）：扫全部测试里的「字符串字面量 in 源码」断言，
# 挑出「token 只活在**目标文件**注释里」的那些 —— 注释里写一句旧代码就能伪造通过。
#
# 退出码（`_ui_ruler.py` 契约）：0 成功 / 1 有失败 / 2 自检失败 /
# 3 没量（低于下限）/ 4 环境不可用 / 5 下限陈旧。
#
# **第 42 轮修正**：原先写 `-ge 2`，注释说「只有 3/4 算失败：0 与 1 都是
# 尺子本身没问题」——**这句是错的**。退出码 1 就是「有失败」，而且是
# 本尺子唯一能表达「扫到的断言数低于下限」的方式（它的下限 `MIN_ASSERTIONS`
# 交给共享尺子判，落在 1 上）。
#
# 实证：把 `MIN_ASSERTIONS` 改成 999999（模拟扫描器坏掉）后，
# 尺子打印 `尺子判定：失败`、退 **1**，而 `尺子自检 通过`、`候选 0 处`
# —— 原判据三条全过，**汇总行会写「横向验收全部通过」**。
#
# 修法：与其余各段统一 —— **只有 `rc == 0` 是成功**。
# 手写「哪些码算失败」的枚举，两个方向都会错（`-ge 2` 放过 1、
# `-le 1` 接受 1），不如直接判 0。
#
# **第 47 轮修正：候选数的判据由「必须为 0」改为「不许涨过基线」。**
# 为什么改：第 47 轮修好了这把尺子**路径解析丢目录**的真 bug（`templates/index.html`
# 曾被简化成仓库根 `index.html`），于是 `runtime.html` 里的断言**第一次**被真正量到
# —— 冒出 3 处候选。那 3 处经逐条核对都是**真没牙的假象**（token 在真代码里都有），
# 但**「从来没有被量过」这件事本身**正是第 47 轮要修的缺陷。
# 用「必须为 0」会把这 3 处**正确的发现**判成回归、逼人回去把路径改坏。
# 而候选数是**提示级信号**（尺子自己的注释已写明：「本尺子**不判『恒真』**，
# 要确认某条候选真没牙，唯一办法是给它补一条变异看它红不红」），
# 所以正确判据是「**不许涨过已登记的基线**」——与 `field_contract` 段
# 「可疑 16 处，持平即通过」同一形状。
SGT_CAND_BASELINE=3   # 第 47 轮实测回填：修好路径后新增 3 处（此前恒为 0，因为读不到目标）
echo "---------- static_guard_teeth ----------"
"$PY" scripts/check_static_guard_teeth.py > logs/verify-ui-static_guard_teeth.log 2>&1
SGT_RC=$?
SGT_SELF=$(grep -a -oE '尺子自检 (通过|失败)' logs/verify-ui-static_guard_teeth.log | head -1)
SGT_CAND=$(grep -a -oE '候选 [0-9]+ 处' logs/verify-ui-static_guard_teeth.log | grep -a -oE '[0-9]+' | head -1)
SGT_VERDICT=$(grep -a -oE '尺子判定：(通过|失败|没量|下限陈旧)' logs/verify-ui-static_guard_teeth.log | head -1)
if [ "$SGT_RC" -ne 0 ]; then
  FAILED+=("static_guard_teeth(exit=$SGT_RC：${SGT_VERDICT:-判定未打印})")
fi
echo "  static_guard_teeth -> exit=$SGT_RC | ${SGT_SELF:-尺子自检 未打印} · 候选 ${SGT_CAND:-?} 处（基线 ${SGT_CAND_BASELINE}，涨过即失败） · ${SGT_VERDICT:-判定未打印}"
[ "${SGT_CAND:-999}" -le "$SGT_CAND_BASELINE" ] 2>/dev/null || FAILED+=("static_guard_teeth(候选 ${SGT_CAND:-?} 涨过基线 ${SGT_CAND_BASELINE})")
# 「未打印」必须算失败（第 40 轮修）：原先只判候选数，于是尺子**自检失败时**
# 报告行写「尺子自检 未打印」而判定**照样通过** —— 「把一种失败说成另一种失败」。
# 现在自检失败会打印「尺子自检 失败」且退 2（上面那条会抓），这一条兜住
# 「连那一行都没打出来」的情形（例如脚本在自检前就崩了）。
[ "$SGT_SELF" = "尺子自检 通过" ] || FAILED+=("static_guard_teeth(自检未通过：${SGT_SELF:-未打印})")
# 第 47 轮新增：尺子读不出**目标文件**时必须为 0 处。这条与退出码判据**不重复**：
# rc=1 可能是别的失败，而这里钉的是「尺子瞎了 / 目标不在」这一种。
# （第 47 轮实测：这条新断言第一次跑就抓出了 2 处路径解析 bug。）
SGT_UNREAD_N=$(grep -a -c '读不出来的目标文件数（必须为 0）' logs/verify-ui-static_guard_teeth.log || true)
SGT_UNREAD=$(grep -a -oE '读不出来的目标文件数（必须为 0）  — [0-9]+ 个' logs/verify-ui-static_guard_teeth.log | grep -a -oE '[0-9]+' | head -1)
[ "${SGT_UNREAD:-1}" = "0" ] || FAILED+=("static_guard_teeth(目标读不出来 ${SGT_UNREAD:-未打印} 处)")
# 「判不了」（推不出目标文件的读取点）也要进汇总行 —— 它是这次没量到的地方。
SGT_UNRES=$(grep -a -oE '另有 [0-9]+ 处读取点推不出目标文件' logs/verify-ui-static_guard_teeth.log | grep -a -oE '[0-9]+' | head -1)
echo "  另有 ${SGT_UNRES:-?} 处读取点推不出目标文件（判不了，不判负；需人工看）"

# ---------- guard_targets_exist（第 44 轮新增）----------
# 判「守卫断言去读的那个文件真的存在吗」。与 static_guard_teeth 是邻居：
# 那把查「token 是不是只活在注释里」，这把查「读的目标在不在」。
# 判据同其余各段：**只有 rc == 0 是成功**；退出码 1（有失败）、2（自检失败）、
# 3（没量）一律判负。
echo "---------- guard_targets_exist ----------"
"$PY" scripts/check_guard_targets_exist.py > logs/verify-ui-guard_targets_exist.log 2>&1
GTE_RC=$?
GTE_SELF=$(grep -a -oE '尺子自检 (通过|失败)' logs/verify-ui-guard_targets_exist.log | head -1)
GTE_VERDICT=$(grep -a -oE '尺子判定：(通过|失败|没量|下限陈旧)' logs/verify-ui-guard_targets_exist.log | head -1)
GTE_MISS=$(grep -a -oE '读一个不存在文件的守卫处数（必须为 0）' logs/verify-ui-guard_targets_exist.log | head -1)
if [ "$GTE_RC" -ne 0 ]; then
  FAILED+=("guard_targets_exist(exit=$GTE_RC：${GTE_VERDICT:-判定未打印})")
fi
echo "  guard_targets_exist -> exit=$GTE_RC | ${GTE_SELF:-尺子自检 未打印} · ${GTE_VERDICT:-判定未打印}"
[ "$GTE_SELF" = "尺子自检 通过" ] || FAILED+=("guard_targets_exist(自检未通过：${GTE_SELF:-未打印})")
# 缺失数必须为 0：这条与退出码判据**不重复**——退出码 1 可能是别的失败，
# 而这里钉的是「读一个不存在的文件」这一种，必须单独判（判据同 §5.14 判据 1）。
GTE_MISSING_N=$(grep -a -c '读的目标不存在' logs/verify-ui-guard_targets_exist.log || true)
[ "${GTE_MISSING_N:-0}" = "0" ] || FAILED+=("guard_targets_exist(读的目标不存在 ${GTE_MISSING_N} 处)")
# 「判不了」的处数也要出现在汇总行里（第 45 轮）：它是**这次没量到的地方**，
# 若只在日志里、不进汇总，读者会把「没量」当成「没问题」。
GTE_UNRES=$(grep -a -oE '另有 [0-9]+ 处路径判不出来' logs/verify-ui-guard_targets_exist.log | grep -a -oE '[0-9]+' | head -1)
echo "  另有 ${GTE_UNRES:-?} 处路径判不出来（需人工看；上限见尺子自检）"


# ---------- scanner_file_coverage（第 46 轮新增）----------
# 判「扫描器登记要扫的文件，在文件系统上真的都还在吗」。
# 与 field_contract 是邻居：那段查「扫到的字段对不上接口没」，
# 这段查「该扫的文件有没有被静默少扫」——**「读不到」是第三种状态**（§5.14 判据 20）。
# 判据同其余各段：**只有 rc == 0 是成功**。
echo "---------- scanner_file_coverage ----------"
"$PY" scripts/check_scanner_file_coverage.py > logs/verify-ui-scanner_file_coverage.log 2>&1
SFC_RC=$?
SFC_SELF=$(grep -a -oE '尺子自检 (通过|失败)' logs/verify-ui-scanner_file_coverage.log | head -1)
SFC_VERDICT=$(grep -a -oE '尺子判定：(通过|失败|没量|下限陈旧)' logs/verify-ui-scanner_file_coverage.log | head -1)
SFC_DIRS=$(grep -a -oE '扫描器覆盖：[0-9]+ 个目录' logs/verify-ui-scanner_file_coverage.log | grep -a -oE '[0-9]+' | head -1)
if [ "$SFC_RC" -ne 0 ]; then
  FAILED+=("scanner_file_coverage(exit=$SFC_RC：${SFC_VERDICT:-判定未打印})")
fi
echo "  scanner_file_coverage -> exit=$SFC_RC | ${SFC_SELF:-尺子自检 未打印} · ${SFC_VERDICT:-判定未打印} · 覆盖 ${SFC_DIRS:-?} 个目录"
[ "$SFC_SELF" = "尺子自检 通过" ] || FAILED+=("scanner_file_coverage(自检未通过：${SFC_SELF:-未打印})")
# 「少读 / 读不到」的目录数必须为 0，单独判（退出码 1 可能是别的失败）。
SFC_BAD_N=$(grep -a -c '读不到」被静默跳过了\|扫描范围缩小了\|扫描目录不存在' \
            logs/verify-ui-scanner_file_coverage.log || true)
[ "${SFC_BAD_N:-0}" = "0" ] || FAILED+=("scanner_file_coverage(少读/读不到 ${SFC_BAD_N} 处)")


# ---------- table_ui（第 51 轮新增）----------
# 判「每张表的三态（加载/空或失败/数据）真的都在吗」。
# 起因：meView 失败只弹 toast、表格永远停在「加载中…」；iqLoad 从不铺加载态。
# 这两处控制台干干净净，只有真人点进去才看得见 —— 正是「看起来实现了」的病。
# 判据同其余各段：**只有 rc == 0 是成功**。
echo "---------- table_ui ----------"
"$PY" scripts/check_table_ui.py > logs/verify-ui-table_ui.log 2>&1
TUI_RC=$?
TUI_SELF=$(grep -a -oE '尺子自检 (通过|失败)' logs/verify-ui-table_ui.log | head -1)
TUI_VERDICT=$(grep -a -oE '尺子判定：(通过|失败|没量|下限陈旧)' logs/verify-ui-table_ui.log | head -1)
if [ "$TUI_RC" -ne 0 ]; then
  FAILED+=("table_ui(exit=$TUI_RC：${TUI_VERDICT:-判定未打印})")
fi
echo "  table_ui -> exit=$TUI_RC | ${TUI_SELF:-尺子自检 未打印} · ${TUI_VERDICT:-判定未打印}"
[ "$TUI_SELF" = "尺子自检 通过" ] || FAILED+=("table_ui(自检未通过：${TUI_SELF:-未打印})")
# 三类缺陷各自单独判（与退出码判据不重复——退出码 1 可能是别的失败）：
TUI_ORPHAN=$(grep -a -c '无人填充' logs/verify-ui-table_ui.log || true)
[ "${TUI_ORPHAN:-0}" = "0" ] || FAILED+=("table_ui(无人填充的表 ${TUI_ORPHAN} 张)")
TUI_NOLOAD=$(grep -a -c '缺加载态' logs/verify-ui-table_ui.log || true)
[ "${TUI_NOLOAD:-0}" = "0" ] || FAILED+=("table_ui(缺加载态 ${TUI_NOLOAD} 张)")
TUI_NOFAIL=$(grep -a -c '缺失败态' logs/verify-ui-table_ui.log || true)
[ "${TUI_NOFAIL:-0}" = "0" ] || FAILED+=("table_ui(缺失败态 ${TUI_NOFAIL} 张)")


# ---------- ruler_registry（第 103 轮 H8）----------
# 两份手工清单（final_sweep.HORIZONTAL / 本脚本）必须对账。静态、不起服务。
echo "---------- ruler_registry ----------"
"$PY" scripts/check_ruler_registry.py > logs/verify-ui-ruler_registry.log 2>&1
REG_RC=$?
REG_VERDICT=$(grep -a -oE '尺子判定：[^ ]*' logs/verify-ui-ruler_registry.log | head -1)
echo "  ruler_registry -> exit=$REG_RC | ${REG_VERDICT:-判定未打印}"
[ "$REG_RC" -eq 0 ] || FAILED+=("ruler_registry(exit=$REG_RC：${REG_VERDICT:-判定未打印})")


echo
echo "============================================================"
if [ "${#FAILED[@]}" -eq 0 ] && [ "${#NO_ENV[@]}" -eq 0 ]; then
  echo "横向验收全部通过"
  exit 0
fi
# 先报「没量成」：它是**没量到**，不能被下面的「未通过」说成「有毛病」（第 80 轮）。
if [ "${#NO_ENV[@]}" -gt 0 ]; then
  echo "以下脚本**没量成**（环境不可用，退出码 4）—— 不是页面/接口有毛病：${NO_ENV[*]}"
fi
if [ "${#FAILED[@]}" -gt 0 ]; then
  echo "以下脚本未通过：${FAILED[*]}"
  exit 1
fi
# 只有「没量成」而没有失败：与 `final_sweep.py` 同一约定（4 = 证据不全，不可收尾）
echo "（没有失败，但这一轮**没量成**：结论不可采信）"
exit 4
