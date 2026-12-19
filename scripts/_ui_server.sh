#!/usr/bin/env bash
# _ui_server.sh —— 「起一个真服务并等 /health 就绪」在 **shell 侧的唯一下来路**（第 88 轮）。
#
# 为什么要有它：这段语义原先被**抄了两份 shell** ——
#   · `verify_ui_all.sh::start_server`（带 `--noproxy '*'`、端口预检、60 次探测）
#   · `verify_permissions_e2e.sh` 里内联一段（同样的端口预检 + 60 次探测，**漏了 `--noproxy`**）
# 两份近乎逐字重复，改一处不会改另一处：这正是本项目反复吃亏的
# 「一个语义抄多份，就会被抄错（份数 − 正确份数）次」。
#
# 第 88 轮把 shell 侧收成这一处，三个调用方共用：
#   · `verify_ui_all.sh`（横向验收的第一组 / 鉴权组）
#   · `verify_permissions_e2e.sh`（权限端到端）
#   · `verify_ui_walk.sh`（41 页走查的环境备齐；CI 的 `walk` job 走它）
#
# **调用方必须先定义**（本库只读这三个变量，不自己造口径）：
#   $PY        —— 解释器。`.pylibs` 该不该上场由**调用方**决定（第 81 轮），本库不管；
#                它只负责别抢调用方的 `PYTHONPATH`。
#   $AF_ROOT   —— 仓库根，`D:/repo` 这种 Windows 写法（`sqlite:///` 需要它）。
#   （调用方须先 `cd` 到仓库根，或用绝对路径，因为日志与 DB 都按相对仓库根写。）
#
# 调用后可用：
#   $SRV           —— 服务进程号（交给 `stop_server`，或调用方自检存活）
#   $AF_SERVER_LOG —— 服务日志路径（故障时 `tail` 它）
#
# 三个前置校验（第 25 轮踩出来的，缺了会让验收结果完全失真）：
#   1. **端口必须空闲** —— 残留服务占着端口时新服务 bind 失败（日志里一行 `Errno 10048`），
#      而脚本照样把请求发给**旧代码**：「全红」看着像产品缺陷，其实在测上一版。
#   2. **新进程必须活着** —— 只探 /health 不够：旧服务也会回 200。
#   3. `--noproxy '*'` —— 本环境的 shell 里可能带着 `http_proxy=http://127.0.0.1:xxxxx`，
#      curl 会把 127.0.0.1 也送去代理、回 502，于是永远等不到 200（而服务其实是好的）。
#
# 退出码（与 `_ui_ruler` 的「无环境 = 4」同一约定，**不把「没量成」说成「有毛病」**）：
#   2 = 端口被占用（验收会打到旧代码上）；也 = **调用方口径缺失**（PY/AF_ROOT/实参，第 124 轮 W76）
#   3 = 新进程中途退出（端口冲突 / 配置错 / 命令根本没被执行）
#   4 = 60 秒内没就绪 —— **没量成**，不是「被测对象有毛病」
#
# 第 124 轮第 4 条前置：**别用 `env KEY=V cmd` 起进程**。本机 PATH 首位可能是
# `~/.local/bin/env`（只调 PATH、不 exec 参数的垫片），于是整条命令变成空操作且退 0：
# 现场是门 D 报「服务进程已退出（多半是端口冲突）」、日志 0 字节、端口根本是空的 ——
# 一把把「命令没执行」误报成「端口冲突」，排查方向被整个带偏。
# 「前缀赋值再执行」的语义收在 `run_with_env`，三个调用方共用。

# 第 125 轮 W79：`stop_server` 的判据是「端口真的不回了」，不是「`$SRV` 进程没了」。
# Git Bash / MSYS 下 `$!` 指的是壳进程的 pid，而 `python -m app.main` 是另一个
# Windows pid —— 只 kill 前者会把服务留成孤儿，端口一直 LISTENING：下一次
# `start_server` 退 2「端口被占用」，或者验收请求打到**上一版代码**上。
# 因此停服务时按端口找到真正的监听者再结束它（见 `_kill_port_listener`）。

run_with_env() {
  # 「开头一串 KEY=VAL 前缀赋值，再执行命令」的唯一下来路（第 124 轮）。
  # 原先这里写的是 `env "$@" …`，而 `$@` 由调用方拼出来 —— 本机 PATH 首位被
  # `~/.local/bin/env`（一个只调 PATH、**不 exec 参数**的垫片）占住，
  # `env VAR=x cmd` 于是变成「什么都不干、退 0」。门 D 现场：
  # 服务日志 0 字节 + `kill -0` 说进程已退出 → 报成「多半是端口冲突」，
  # 而端口其实是空的。**把一种失败说成另一种失败**，正是本仓反复吃亏的地方。
  # bash 自己的前缀赋值没这个坑，所以在这里把 KEY=VAL 收出来 `export` 再 `exec`。
  local -a assign=() cmd=()
  local arg
  for arg in "$@"; do
    if [ ${#cmd[@]} -eq 0 ] && [[ $arg =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; then
      assign+=("$arg")
    else
      cmd+=("$arg")
    fi
  done
  (
    [ ${#assign[@]} -gt 0 ] && export "${assign[@]}"
    exec "${cmd[@]}"
  )
}

start_server() {
  local port="$1" db="$2"; shift 2
  AF_SERVER_LOG="logs/verify-ui-server-${port}.log"

  # ⓪ 调用方口径必须齐（第 124 轮 W76，实测撞出来的）。
  # `AF_ROOT` 是空的时，下面拼出来的 URL 变成 `sqlite:////data/x.db`
  # （四个斜杠 = 空 host + 绝对路径），**服务照样起、/health 照样 200**，
  # 而每一个列表接口都 500 `unable to open database file` ——
  # 于是横向验收报成「被测对象有毛病」，真相只是启动方式少了一步。
  # 宁可在这里退 2（尺子自己的病），也不要拿一份坏 DB 的读数往下写结论。
  local -a missing=()
  [ -n "${PY:-}" ] || missing+=("PY")
  [ -n "${AF_ROOT:-}" ] || missing+=("AF_ROOT")
  [ -n "${port:-}" ] || missing+=("第一个实参（端口）")
  [ -n "${db:-}" ] || missing+=("第二个实参（DB 相对路径）")
  if [ ${#missing[@]} -gt 0 ]; then
    echo "start_server 缺调用方口径：${missing[*]} —— 本库只读这三个变量、不自己造口径（见文件头）。" >&2
    echo "请先 cd 到仓库根、export PY=… 与 AF_ROOT=\"仓库根（Windows 写法）\"，再 source 本库。" >&2
    exit 2
  fi

  # ① 端口空闲（`--noproxy '*'`：见文件头第 3 条）
  if curl -s --noproxy '*' -o /dev/null --max-time 2 \
      "http://127.0.0.1:$port/health" 2>/dev/null; then
    echo "端口 $port 已被占用：先停掉残留服务再跑（否则验收的是上一版代码）" >&2
    exit 2
  fi

  rm -f "$db"
  mkdir -p data logs
  run_with_env "$@" DATABASE_URL="sqlite:///$AF_ROOT/$db" PORT="$port" \
    "$PY" -m app.main > "$AF_SERVER_LOG" 2>&1 &
  SRV=$!
  SRV_PORT="$port"

  # ② 新进程活着 + ③ /health 200，才叫「就绪」
  local i
  for i in $(seq 1 60); do
    if ! kill -0 "$SRV" 2>/dev/null; then
      echo "服务进程已退出（端口冲突 / 配置错 / 命令根本没被执行）：" >&2
      if [ ! -s "$AF_SERVER_LOG" ]; then
        # 空日志是**独立的一类线索**：真端口冲突至少会留下 uvicorn 的
        # `Errno 10048`，一个字都没有说明解释器压根没跑起来。
        echo "（$AF_SERVER_LOG 是 0 字节：命令没被真正执行，先查启动方式而不是查端口）" >&2
      fi
      tail -20 "$AF_SERVER_LOG" >&2
      exit 3
    fi
    if curl -s --noproxy '*' -o /dev/null -w '%{http_code}' \
        "http://127.0.0.1:$port/health" 2>/dev/null | grep -q 200; then
      echo "服务就绪 port=$port pid=$SRV"
      return 0
    fi
    sleep 1
  done

  echo "服务未在 60 秒内就绪" >&2
  tail -20 "$AF_SERVER_LOG" >&2
  exit 4
}

stop_server() {
  local port="${1:-${SRV_PORT:-}}"
  kill "$SRV" 2>/dev/null
  wait "$SRV" 2>/dev/null
  # 第 125 轮 W79：Git Bash / MSYS 下 `$!` 是**壳进程**的 pid，原生 python 是另一个
  # Windows pid。只 kill 前者会把服务留成孤儿：端口一直 LISTENING，下一次
  # `start_server` 报「端口已被占用」（退 2 = 没量成），或者更坏 —— 有人绕过预检
  # 直接打请求，验收打到的其实是**上一版代码**。
  # 所以停服务的判据不是「pid 没了」，而是「端口真的不回了」。
  if [ -n "$port" ]; then
    local i
    for i in 1 2 3 4 5 6 7 8 9 10; do
      curl -s --noproxy '*' -o /dev/null --max-time 1 \
        "http://127.0.0.1:$port/health" 2>/dev/null || break
      _kill_port_listener "$port"
      sleep 0.5
    done
    if curl -s --noproxy '*' -o /dev/null --max-time 1 \
        "http://127.0.0.1:$port/health" 2>/dev/null; then
      echo "stop_server：端口 $port 仍有进程在服务（已尝试结束监听者）" >&2
    fi
  fi
  return 0
}

# 端口 → 监听进程 → 结束它。分平台是因为两边的工具不同：
# Windows 用 netstat -ano 取 PID 再 taskkill（Git Bash 里开关要写成 //F）；
# POSIX 用 lsof。只结束**监听**该端口的进程，不按进程名乱杀。
_kill_port_listener() {
  local port="$1" pids pid
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      pids=$(netstat -ano 2>/dev/null | awk -v p=":$port" '$2 ~ p"$" && $4 == "LISTENING" {print $5}' | sort -u)
      for pid in $pids; do
        taskkill //F //PID "$pid" >/dev/null 2>&1 || true
      done
      ;;
    *)
      pids=$(lsof -ti "tcp:$port" 2>/dev/null || true)
      for pid in $pids; do
        kill "$pid" 2>/dev/null || true
      done
      ;;
  esac
}
