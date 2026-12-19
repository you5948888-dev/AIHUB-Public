"""按「精确片段替换」打补丁，专治本仓库的 CRLF 工作树。

## 为什么需要它

本仓库所有文本文件在工作树里都是 **CRLF**（``git ls-files --eol`` 显示
``i/lf w/crlf attr/text``）。通用编辑器工具的「精确匹配替换」拿 LF 写的
``old`` 去匹配 CRLF 的内容，多行片段一律匹配不上；而如果把整段改成 LF 写回，
``git diff`` 会把整文件渲染成重写。

所以这里做三件事：

1. 读文件时保留原行尾，写回时统一还原成 CRLF；
2. 把 ``old`` / ``new`` 里的换行也归一化成 CRLF 再匹配，于是补丁文件本身
   用 LF 写也没关系；
3. **每一条替换都断言命中次数**（默认 1 次）。命中 0 次说明补丁写错了，
   命中多次说明片段不够独特——两种情况都必须当场失败，不能静默跳过。
   静默跳过是这类脚本最危险的失败方式：它让人以为改完了。

## 用法

    python scripts/apply_patch.py patches.json

``patches.json`` 形如::

    [
      {"file": "app/api/workflow_api.py",
       "old": "    a = 1\\n",
       "new": "    a = 2\\n",
       "count": 1}
    ]

``count`` 省略时为 1。命中次数不符时脚本以非零码退出，并打印实际次数与
所在文件，方便定位。
"""

import json
import sys
from pathlib import Path


def _crlf(text: str) -> str:
    """把任意行尾统一成 CRLF（先归一成 LF，再整体替换）。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def apply_one(root: Path, patch: dict) -> tuple[bool, str]:
    rel = patch["file"]
    path = root / rel
    if not path.exists():
        return False, f"[MISS-FILE] {rel} 不存在"

    raw = path.read_text(encoding="utf-8", newline="")
    content = _crlf(raw)

    old = _crlf(patch["old"])
    new = _crlf(patch["new"])
    expect = int(patch.get("count", 1))

    hits = content.count(old)
    if hits != expect:
        head = patch["old"].strip().splitlines()[0][:70] if patch["old"].strip() else "(空片段)"
        return False, f"[MISS-{hits}/{expect}] {rel} :: {head}"

    content = content.replace(old, new)
    path.write_text(content, encoding="utf-8", newline="")

    head = patch["old"].strip().splitlines()[0][:70] if patch["old"].strip() else "(空片段)"
    return True, f"[OK x{expect}] {rel} :: {head}"


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2

    root = Path(__file__).resolve().parent.parent
    # strict=False：允许补丁文件里的多行字符串直接写真实换行。
    # 反正下面 _crlf() 会把行尾归一化，命中次数断言也兜得住手误。
    patches = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"), strict=False)

    failed = 0
    for p in patches:
        ok, msg = apply_one(root, p)
        print(msg)
        if not ok:
            failed += 1

    print(f"\n合计 {len(patches)} 条，失败 {failed} 条")
    return 1 if failed else 0


#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "apply_patch.py", "summary": "按 JSON 清单应用 old→new 替换（每条断言命中次数）", "flags": (), "positional": 1}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
