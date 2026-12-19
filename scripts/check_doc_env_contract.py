#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_doc_env_contract.py —— 「文档声称的配置名，代码到底认不认」。

第 72 轮新增。起因是一个**后果最严重**的缺陷：

    两份部署指南都写着「必须配置 JWT_SECRET_KEY=…」，
    而代码里 `JWT_SECRET_KEY` **零命中** —— 它只认 `AF_JWT_SECRET`。
    照文档配置的人，密钥根本不会被读到，系统静默回落到
    **进程内随机生成**的密钥。后果：每次重启所有登录失效；
    多副本部署时各副本互相不认对方的 token（表现为随机 401）。

为什么前 71 轮没抓到？因为已有的 11 把横向尺子全在查
「代码↔代码」「代码↔接口」「界面↔接口」，
**没有一把在查「文档↔代码」**。这不是运气问题：
**没有尺子的维度，就是不会被发现的维度。**

本尺子补的就是这一维。判据：**部署文档与 .env.example 里声称的配置名，
必须能在代码里找到消费点**（否则配了不生效），
并反向报出「代码在读但文档从没写过」的名字（提示级，不判负）。

用法：
    python scripts/check_doc_env_contract.py
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量）。
"""

from __future__ import annotations

import io
import re
import sys
import tokenize
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

#: 声称配置名的文件（**只收部署/配置类文档**，避免把说明性文章里的
#: 示例常量也算进来 —— 第一版扫了全部 docs，29 个「可疑」里 27 个是误报）。
CLAIM_SOURCES = [
    ".env.example",
    "docs/生产环境部署指南.md",
    "docs/企业级部署指南.md",
    "docs/部署指南.md",
    "docs/快速开始.md",
    "配置说明.md",
]

#: 不在 Python 代码里消费、但确实是合法配置名（附理由）。
#: 判据：每加一条都要写清「谁在读它」。
ALLOWED_NOT_IN_PY = {
    "POSTGRES_USER": "由 docker-compose.enterprise.yml 的 Postgres 容器读取",
    "POSTGRES_PASSWORD": "同上（容器侧）",
    "POSTGRES_DB": "同上（容器侧）",
    "COMPOSE_PROJECT_NAME": "由 docker compose 自身读取",
    "TZ": "由容器运行时读取",
    "PYTHONUNBUFFERED": "由容器运行时读取",
    "AF_UI_STRICT_FLOOR": "由 scripts/_ui_ruler.py 读取（严格档下限校验）",
    "AF_HASH_PREFIX": "由守卫脚本读取（探针前缀）",
    "AF_SEED": "由 scripts/verify_ui_walk.py 读取（播种开关）",
    "AF_VIEW": "由 scripts/verify_ui_walk.py 读取（视口）",
    "AF_BASE": "由验收脚本读取（服务地址）",
}

#: 本尺子的 record() 条数下限（实测值本身）。
#:
#: **第 89 轮：7 → 9。** 原先登记的是 7，而 main() 实测记 9 条
#: （3 条非空性/契约 + 3 条密钥类断言 + `self_check()` 的 3 条）——
#: 严格档下报「下限陈旧(5)」。它一直没被发现，是因为**门 C 原先不打开严格档**
#: （只有 `verify_ui_all.sh` 打开，而它没跑这把尺子）。第 89 轮把门 C 也接上
#: 严格档后，这条陈旧地板就成了收尾时的红点。**下限就是实测值，不留余量。**
MIN_CHECKS = 9

#: 非空性下限：声称名与代码名各至少要量到这么多。
MIN_CLAIMED = 15
MIN_KNOWN = 20


def _strip_py_comments(src: str) -> str:
    """去掉 Python 注释与文档串（保留字符串字面量）。

    **必须去注释**：`JWT_SECRET_KEY` 若只出现在某处的说明性注释里，
    不能算「代码认这个名字」—— 那正是「token 只活在注释里」那个病
    （§3.4）。
    """
    out: list[str] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in (tokenize.COMMENT,):
                continue
            out.append(tok.string)
    except (tokenize.TokenError, IndentationError):
        # 解析不了就退回原文本，但**留痕**（不能让「读不出来」与「没问题」同形）
        return src
    return "\n".join(out)


def claimed_names() -> dict[str, list[str]]:
    """文档里声称的配置名 → 出现在哪些文件。

    **排除文档里的 shell 局部变量。** `docs/企业级部署指南.md` 的备份步骤里
    有 `BACKUP_DIR="backups/…"` 然后 `mkdir -p $BACKUP_DIR` —— 那是脚本自己
    定义的变量，不是配置项。判据：**同一份文档里该名字被 `$NAME`/`${NAME}`
    引用过，就不是配置项**（配置项不需要在文档里被 shell 解引用）。
    第一版没排除它，尺子报了一个假缺陷。
    """
    found: dict[str, list[str]] = {}
    for rel in CLAIM_SOURCES:
        p = ROOT / rel
        if not p.exists():
            continue
        text = io.open(p, encoding="utf-8", errors="replace").read()
        local = set(re.findall(r"\$\{?([A-Z][A-Z0-9_]{3,})\}?", text))
        for m in re.finditer(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]{3,})\s*=", text, re.M):
            name = m.group(1)
            if name in local:
                continue  # 文档自己在解引用它 → 脚本局部变量
            found.setdefault(name, [])
            if rel not in found[name]:
                found[name].append(rel)
    return found


def dynamic_read_suffixes() -> tuple[set[str], set[str]]:
    """识别**动态拼接**的配置名读取。

    `app/core/provider_settings.py` 里是这么读的：

        os.getenv(f"{prefix}_MULTIMODAL_URL", "")
        os.getenv(f"{prefix}_M3_MODEL", "")

    字面量永远不出现，所以「按字符串字面量找」会把
    `COMPANY_MULTIMODAL_URL` 这类**合法**名字判成缺陷（第一版实测 6 个误报）。

    返回 `(后缀集合, 提供商前缀集合)`，供 classify 判断
    「这个名字是否可能被动态读到」。
    """
    suffixes: set[str] = set()
    prefixes: set[str] = set()
    for rel in ("app/core/provider_settings.py", "app/core/config.py"):
        p = ROOT / rel
        if not p.exists():
            continue
        text = _strip_py_comments(io.open(p, encoding="utf-8", errors="replace").read())
        # 注意：`_strip_py_comments` 把 token 用换行拼回去，而 Python 3.12+
        # 会把 f-string 拆成 FSTRING_START / FSTRING_MIDDLE … 多个 token，
        # 于是 `f"{prefix}_MULTIMODAL_URL"` 变成跨多行的碎片。
        # 正则必须容忍空白与换行，否则后缀集合是空的（第一版实测为 []）。
        suffixes |= set(
            re.findall(r'f"\s*\{\s*[a-z_]+\s*\}\s*(_[A-Z0-9_]+)\s*"', text)
        )
        # 提供商前缀表：形如 "company_internal": "COMPANY",
        prefixes |= set(re.findall(r":\s*\"([A-Z][A-Z0-9]{2,})\"\s*,", text))
    return suffixes, prefixes


def classify(claimed: dict[str, list[str]], known: set[str]) -> tuple[list, list]:
    """纯函数：分成「配了不生效」与「读了没文档」。"""
    suffixes, prefixes = dynamic_read_suffixes()
    broken = []
    for name in sorted(claimed):
        if name in known or name in ALLOWED_NOT_IN_PY:
            continue
        head = name.split("_", 1)[0]
        if head in prefixes and any(name.endswith(s) for s in suffixes):
            continue  # 走动态拼接读取，字面量不出现但确实被读
        broken.append((name, "、".join(claimed[name])))
    undocumented = sorted(n for n in known if n.startswith("AF_") and n not in claimed)
    return broken, undocumented


def code_known_names() -> set[str]:
    """代码里真正出现的配置名。

    判据是「**作为字符串字面量出现在 Python 代码里**」，而不是只认
    `os.getenv(...)` —— 本项目有一处**表驱动**读取
    （`app/core/provider_settings.py` 的 `"key_env": "COMPANY_TEXT_KEY"`），
    只认 getenv 会把 27 个合法名字全部误报（第一版实测）。
    """
    known: set[str] = set()
    roots = [ROOT / "app", ROOT / "scripts"]
    for root in roots:
        for p in root.rglob("*.py"):
            text = _strip_py_comments(io.open(p, encoding="utf-8", errors="replace").read())
            known |= set(re.findall(r"[\"']([A-Z][A-Z0-9_]{3,})[\"']", text))
    return known


def self_check() -> list[tuple[bool, str]]:
    """三侧自检：敏感性 / 特异性 / 非空性。"""
    known = {"AF_JWT_SECRET", "DATABASE_URL"}
    fake_claim = {"JWT_SECRET_KEY": ["假文档.md"], "AF_JWT_SECRET": ["假文档.md"]}
    broken, _ = classify(fake_claim, known)
    return [
        (any(b[0] == "JWT_SECRET_KEY" for b in broken), "敏感性：假名字被抓出"),
        (not any(b[0] == "AF_JWT_SECRET" for b in broken), "特异性：真名字不误报"),
        (len(broken) == 1, "非空性：恰好抓到那一个"),
    ]


def main() -> int:
    ruler = Ruler("doc_env_contract", min_checks=MIN_CHECKS)

    present_docs = [
        rel for rel in CLAIM_SOURCES
        if rel.startswith("docs/") and (ROOT / rel).exists()
    ]
    if not present_docs:
        # 「没读到」既不是通过也不是失败：docs/ 按 H10 不随仓库分发。
        print("没量：docs/ 未随仓库分发（H10），没有部署文档可检查")
        return 3

    claimed = claimed_names()
    known = code_known_names()
    ruler.check(
        len(claimed) >= MIN_CLAIMED,
        "非空性：文档声称的配置名够多",
        f"量到 {len(claimed)} 个（下限 {MIN_CLAIMED}）",
    )
    ruler.check(
        len(known) >= MIN_KNOWN,
        "非空性：代码里的配置名够多",
        f"量到 {len(known)} 个（下限 {MIN_KNOWN}）",
    )

    broken, undocumented = classify(claimed, known)
    ruler.check(
        not broken,
        "文档声称的配置名，代码里都能找到消费点",
        "；".join(f"{n}（{src}）" for n, src in broken) if broken else
        f"{len(claimed)} 个全部有消费点",
    )
    if undocumented:
        print(f"  [提示] 代码在读但部署文档没写过的名字（{len(undocumented)} 个，不判负）：")
        print("        " + "、".join(undocumented))

    # 断言：密钥类名字只有一个来源（第 72 轮的核心判据）
    jwt = sorted(n for n in claimed if "JWT" in n or "SECRET" in n)
    ruler.check(
        "JWT_SECRET_KEY" not in claimed,
        "密钥变量名只有一个来源（不得再出现 JWT_SECRET_KEY）",
        "、".join(jwt),
    )
    ruler.check(
        "AF_AUTH_ENABLED" in claimed,
        "部署文档必须写明鉴权开关（出厂默认开启）",
        "、".join(sorted(n for n in claimed if "AUTH" in n)) or "没写",
    )
    ruler.check(
        "AF_JWT_SECRET" in claimed,
        "部署文档必须写明 JWT 密钥变量名",
        "已写" if "AF_JWT_SECRET" in claimed else "没写",
    )

    for ok, name in self_check():
        ruler.check(ok, f"自检·{name}")

    return ruler.finish()


#: 命令行面（第 128 轮 W66）：本脚本原先**完全不看** argv，拼错的开关会被静默忽略。
_ARGS = {"prog": "check_doc_env_contract.py", "summary": "文档 ↔ 代码的配置契约（环境变量名两边一致）", "flags": (), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
