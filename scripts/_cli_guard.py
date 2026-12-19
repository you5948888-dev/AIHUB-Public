"""脚本命令行参数面的统一前置校验（第 128 轮 W66）。

**为什么需要它**：这些脚本原先只认自己关心的那个开关（``--self-check`` / 位置
参数 BASE / ``--dry-run``），**其余参数一律静默忽略**。于是 ``--self-chek`` 这种
拼写错误不会报错，脚本照常跑完全量扫描，最后打一行「尺子判定：通过」——
拼错的人拿到了一个**绿读数**，而他要问的「用法」从头到尾没出现过。
第 123 轮 W64 已经在 ``final_sweep`` / ``check_guards_mutation`` 上量到过这一族
（``--help`` 触发全量），修法相同：**未知参数当场报错（退出码 2）**。

**为什么不是 argparse**：这些脚本的参数面小到只有「一个开关 + 至多一个位置参数」，
而且多数脚本的入口是 ``sys.exit(main())`` 的两行收尾。``argparse`` 会替我们
接管 ``--help`` 与退出码，但也要改每个脚本的入口形态；这里只做**拒绝**一件事，
保持入口不变。

**调用方约定**（守卫 ``tests/test_cli_args_contract.py`` 逐字检查）：

    if __name__ == "__main__":
        from _cli_guard import guard

        _rc = guard(sys.argv[1:], **_ARGS)
        if _rc is not None:
            sys.exit(_rc)
        ...
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# 第 144 轮（W75 残项）：`guard()` 打印的中文用法说明是给**另一个进程**读的
# （调用方用 subprocess 按 UTF-8 解码）。不钉编码时输出跟着本机 locale 走，
# Windows 实测 gbk —— 父进程读到的「参数错误：未知参数」成了乱码，
# `test_a_mistyped_flag_reaches_the_shell_as_two` 因此红得没有道理。
from scripts._ui_ruler import _utf8_streams  # noqa: E402

_utf8_streams()

#: 参数错误的退出码。与 ``final_sweep`` / ``check_guards_mutation`` 同口径：
#: 0 通过 / 1 有失败 / 2 参数错误 / 3 没量成 / 4 无环境 / 5 下限陈旧。
EXIT_USAGE = 2

#: 任何脚本都认的查用法开关（查用法是只读意图，不算「未知参数」）。
_HELP_FLAGS = ("--help", "-h")


def validate(argv: list[str], *, flags: tuple[str, ...] = (), positional: int = 0) -> str | None:
    """返回 ``None`` 表示参数合法；否则返回一句人话说明哪里不对。

    位置参数按「不以下划线开头」识别 —— 拼错的开关（``--self-chek``）一定以
    ``-`` 开头，因此**不会被**当成位置参数放行。
    """
    allowed = set(flags)
    seen = 0
    for arg in argv:
        if arg in allowed or arg in _HELP_FLAGS:
            continue
        if arg.startswith("-"):
            return f"未知参数 {arg}"
        seen += 1
        if seen > positional:
            if positional == 0:
                return f"多余的参数 {arg}（本脚本不接受位置参数）"
            if positional == 1:
                return f"多余的参数 {arg}（本脚本最多接受 1 个位置参数）"
            return f"多余的参数 {arg}（本脚本最多接受 {positional} 个位置参数）"
    return None


def usage_text(prog: str, summary: str, *, flags: tuple[str, ...] = (), positional: int = 0) -> str:
    """用法说明。``prog`` 传脚本文件名（含 ``.py``）。"""
    parts = [f"用法：python scripts/{prog}"]
    if flags:
        parts.append("[" + " ".join(flags) + "]")
    if positional == 1:
        parts.append("[BASE]")
    elif positional > 1:
        parts.append("[" + " ".join(f"ARG{i}" for i in range(1, positional + 1)) + "]")
    lines = [" ".join(parts)]
    if summary:
        lines.append(summary)
    if positional == 1:
        lines.append("BASE 缺省时读环境变量 AF_BASE（仍没有则用脚本内默认地址）。")
    lines.append("--help 只打印本说明并退出 0；未知参数或多余的位置参数退出 2。")
    return "\n".join(lines)


def guard(
    argv: list[str],
    prog: str,
    summary: str,
    *,
    flags: tuple[str, ...] = (),
    positional: int = 0,
) -> int | None:
    """查用法 → 0；参数不合法 → 2（都已打印）；合法 → ``None``（调用方继续跑）。"""
    if any(a in _HELP_FLAGS for a in argv):
        print(usage_text(prog, summary, flags=flags, positional=positional))
        return 0
    problem = validate(argv, flags=flags, positional=positional)
    if problem is None:
        return None
    print(f"参数错误：{problem}")
    print(usage_text(prog, summary, flags=flags, positional=positional))
    return EXIT_USAGE
