"""应用身份与运行时信息的**唯一来源**（第 60 轮）。

**为什么要有这个模块**：应用名与版本原先散在三处 ——
`app/main.py` 的 `title="AIHUB"`、`app/api/monitor_api.py` 的
`"name": 旧品牌名`（**改名时漏了这里**）、以及各处硬编码的
`"python": "3.10+"`。

第 39 轮把项目统一改名成 AIHUB 时，监控页与系统设置页仍在原样展示
旧品牌名——因为它们是把这个 JSON 直接 `jsonPre()` 丢到页面上，
**没有人会去读一段 JSON 里的名字**。这类「声明与事实对不上」的缺陷
只能靠「同一语义只有一个来源」来根治：改一处，全站跟着变。

`python` 字段同理：写死 `"3.10+"` 是**声明**，`sys.version_info` 才是**事实**。
"""

from __future__ import annotations

import sys
from pathlib import Path

#: 品牌名（显示用）。全站唯一来源 —— 改这里，页面标题、OpenAPI 文档、
#: 监控页、帮助页一起变。
APP_NAME = "AIHUB"

#: 版本号。与 `pyproject.toml` 的 `version` 保持一致（该文件不在运行时读取，
#: 因为打包后它可能不在，读它会引入一个「读不到就退回默认值」的静默分支）。
APP_VERSION = "1.0.0"

#: 一句话定位，给帮助页与监控页用。
APP_TAGLINE = "企业级 MaaS 平台 + 上层 AI 应用"


def runtime_info() -> dict:
    """运行时的**事实**（不是声明）。"""
    v = sys.version_info
    return {
        "python": f"{v.major}.{v.minor}.{v.micro}",
        "python_short": f"{v.major}.{v.minor}",
        "platform": sys.platform,
        "implementation": sys.implementation.name,
    }


def project_root() -> Path:
    """仓库根（本文件在 ``app/core/`` 下，上两级即根）。"""
    return Path(__file__).resolve().parents[2]


def code_stats() -> dict:
    """代码规模：**现场数**，不写死（第 39 轮：引用数字前先重测）。"""
    root = project_root()
    out = {"app_py": 0, "tests_py": 0, "scripts_py": 0, "index_html_lines": 0}
    for key, pattern in (("app_py", "app/**/*.py"),
                         ("tests_py", "tests/*.py"),
                         ("scripts_py", "scripts/*.py")):
        try:
            out[key] = sum(1 for _ in root.glob(pattern))
        except OSError:
            out[key] = -1  # 读不到：给 -1 而不是 0（0 会被当成「一个都没有」）
    index = root / "templates" / "index.html"
    try:
        out["index_html_lines"] = sum(1 for _ in index.open(encoding="utf-8"))
    except OSError:
        out["index_html_lines"] = -1
    return out
