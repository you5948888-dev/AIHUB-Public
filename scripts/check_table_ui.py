#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_table_ui.py —— 每张表的「三态」真的都在吗？（第 51 轮新增）

对标参考 UI 时发现：表格的**空态/失败态/加载态**在各页各写各的，
而且**漏了不报错**——`meView` 的失败分支只弹一句 toast，表格永远停在
「加载中…」；`iqLoad` 从不铺加载态，首进空白、重查时旧行滞留。
这两处都不是「语法错误」，浏览器控制台干干净净，只有真人点进去才看得见。

本尺子把「三态」变成**可静态判定的三条不变式**（对 `templates/index.html`）：

  A. **有人填**：每个 ``<tbody id="X">`` 至少有一处 ``$('X').innerHTML=``。
     没有 => 一张永远空白的表（页面注册了、数据从来没人写）。
  B. **有加载态**：静态占位（``<tbody>${loadingRow(n)}</tbody>``）或某处写入
     含 ``loadingRow(`` / ``loading(``。
     没有 => 首进空白、重查时旧行滞留——用户以为新结果已经到了。
  C. **有失败态**：某处写入含 ``errBox(`` / ``emptyBox(`` /
     ``FAIL_TEXT`` / ``failText(`` / ``failPill(``。
     没有 => 请求失败时表格停在旧状态，只弹一句 toast（meView 的病）。

**判据的边界（声明在先，免得后人把它当漏报）**：
- ``FAIL_TEXT`` 一族覆盖的是「逐格兜底」的形态（``Promise.all`` 逐项
  ``.then/.catch``，失败的格显示「读不出来」占位）——它**不会**把失败
  说成成功，所以算合格。第 195 轮起 `setLoad` 已随「系统设置 → 主题配置」
  一起撤掉，现由用量分析页的 ``anNote`` 使用 ``FAIL_TEXT``。
- 本尺子只看 ``templates/index.html``；``templates/runtime.html`` 的表格
  不在范围内（那是一个独立的运行时页面，走查覆盖）。

用法：
    python scripts/check_table_ui.py            # 量真实文件
    python scripts/check_table_ui.py --self-check   # 只跑自检
退出码同共享尺子（0 通过 / 1 有失败 / 2 自检失败 / 3 没量 / 4 无环境 / 5 下限陈旧）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._ui_ruler import Ruler  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "templates" / "index.html"

#: 「加载态」的合法 token（静态占位或 JS 写入）。
LOAD_TOKENS = ("loadingRow(", "loading(")
#: 「失败态」的合法 token。FAIL_TEXT 一族 = 「逐格兜底」形态（见模块 docstring）。
FAIL_TOKENS = ("errBox(", "emptyBox(", "FAIL_TEXT", "failText(", "failPill(")

#: tbody 数下限（**先量后设**，第 51 轮实测 = 23；第 85 轮实测 = 24）。
#: 页面增删会变——变少说明有表格被删（要人工确认）；变多说明新页面没被量到，
#: 两者都要**同时**改这里与 MIN_CHECKS。
#: 第 85 轮：门 D 首次在本机真跑（真服务 + 真浏览器），报**下限陈旧**
#: （实测 24 张 / 26 条断言，登记 23 / 25）—— 又是一处「尺子抱着旧数字」。
#: 第 167 轮实测 27 张（页面增删后重测），下限同步改成 27 / 29。
#: 第 189 轮登记 26（当轮说「实测 26」），但第 190 轮现场重量为 **27** —— 登记值比
#: 真实值低 1，属于「尺子抱旧数字」，本轮按实测重设。
#: 第 190 轮实测 28 张：训练数据集页从表格改成卡片网格后，样本表改用字面量 id
#: （``dsSTb_train``）单独落三态，被尺子真正量到（原来三页都是模板 id ``dsSTb_${kind}``，
#: 正则看不见）。下限同步改成 28 / 30。
#: 第 191 轮实测 29 张：评测数据集页同样从表格改成卡片网格，样本表 ``dsSTb_eval``
#: 也改成字面量 id。数据集列表表（``dsTb_${kind}``）本来就是模板 id，尺子看不见，
#: 删掉不减数。下限同步改成 29 / 31。
#: 第 192 轮实测 30 张：问答对页从「数据集 7 列表格」改成参考站的问答对表
#: （``qaTb``，字面量 id），三态由 ``qaLoad`` 一处写全；原来那张表是模板 id
#: ``dsTb_${kind}``，尺子看不见，所以本轮 +1。下限同步改成 30 / 32。
#: 第 193 轮实测 31 张：新增「登录日志」页的 7 列表格（``llTb``，字面量 id），
#: 三态由 ``llLoad`` 一处写全（加载 ``loadingRow(7)`` / 空态 ``.empty`` / 失败 ``errBox``）。
#: 第 194 轮实测 30 张：PPT列表照参考站把 6 列表格（``ppTb``）改成卡片网格
#: （``ppGrid``，无 tbody）—— 表少一张，卡片网格的三态由 ``ppRenderRows`` 一处写全，
#: 但本尺子只量 ``<tbody>``，所以计数 -1。下限同步改成 30 / 32。
#: 第 195 轮实测 29 张：主题配置页照参考站撤掉「模型配置」表（``setModels``），
#: 那一页换成外观配置（只有组件预览的示例表，无 id、不量）；问题反馈页把自造的
#: 「最近反馈」表（``fbRecentTb``）换成参考站的「反馈记录」表（``fbRecTb``，三态
#: 由 ``fbRecLoad`` 一处写全）—— 一进一出，净 -1。下限同步改成 29 / 31。
#: 第 201 轮实测 26 张：模型评测页照参考站改成「左表单 + 右结果区」，
#: 原来那两张表（任务表 ``meTb``、结果表 ``meResultTb``）都没了 —— 任务表挪进
#: 「模型评测记录」弹窗（``meHistBox`` 里是动态表，无字面量 id，本尺子看不见），
#: 结果区改成 ``meResultBody`` 里拼表格。下限同步改成 26 / 28。
MIN_TBODIES = 26

#: 每tbody 1 条 + 全局 2 条（目标可读 / tbody 数非零）。
MIN_CHECKS = MIN_TBODIES + 2


def _write_right_values(src: str, tbody_id: str) -> tuple[list[str], int]:
    """收集对这张 tbody 的 ``innerHTML=`` 全部**右值**文本与写入点数。

    右值取「= 到语句结尾的 ;」——模板串里的分号在反引号里，不影响；
    极端情况下截断只会让 token 漏检（判负方向），不会误报（宁可报错）。

    第 167 轮补一处**盲区**：原判据只认直连写法 ``$('xTb').innerHTML=``，
    而实际代码普遍先取别名再写（``const tb=$('agTb'); … tb.innerHTML=…``）——
    于是 ``agTb / kbListTb / kbTaskTb`` 三张**填得好好的**表被判成「无人填充」。
    现在同时收集「别名」写入：``const|let|var X = $('id')`` 之后的 ``X.innerHTML=``。
    """
    pats = [rf"\$\('{tbody_id}'\)\.innerHTML\s*="]
    for alias in re.findall(
        rf"(?:const|let|var)\s+(\w+)\s*=\s*\$\('{tbody_id}'\)", src
    ):
        pats.append(rf"\b{re.escape(alias)}\.innerHTML\s*=")
    sites = []
    for p in pats:
        sites.extend(m.start() for m in re.finditer(p, src))
    rights = []
    for s in sites:
        end = src.find(";", s)
        rights.append(src[s:end if end > 0 else s + 3000])
    return rights, len(sites)


def collect(src: str) -> tuple[list[dict], list[str]]:
    """对一份 HTML 源码量三态。返回 (逐表结果, 全局问题)。

    纯函数（不读文件系统）——自检直接喂合成输入，不用打桩。
    """
    problems: list[str] = []
    tbodies = sorted(set(re.findall(r'<tbody id="(\w+)"', src)))
    init = dict(re.findall(r'<tbody id="(\w+)"[^>]*>([^<]*)', src))
    rows = []
    for t in tbodies:
        rights, n = _write_right_values(src, t)
        entry = {"id": t, "writes": n, "orphan": False, "no_load": False, "no_fail": False}
        if n == 0:
            entry["orphan"] = True
            rows.append(entry)
            continue
        if not (any(k in init.get(t, "") for k in LOAD_TOKENS)
                or any(any(k in r for k in LOAD_TOKENS) for r in rights)):
            entry["no_load"] = True
        if not any(any(k in r for k in FAIL_TOKENS) for r in rights):
            entry["no_fail"] = True
        rows.append(entry)
    if not tbodies:
        problems.append("一个 <tbody id> 都没扫到 —— 目标文件变了或尺子瞎了")
    return rows, problems


def self_check() -> list[str]:
    """自检三侧：敏感性 / 特异性 / 非空性（§5.14 判据 4）。"""
    problems = []
    # ---- 敏感性：注入三种已知缺陷，都必须报出来 ----
    good = (
        '<table><tbody id="aTb">${loadingRow(3)}</tbody></table>'
        "<script>function aLoad(){ $('aTb').innerHTML=loadingRow(3);"
        " try{ $('aTb').innerHTML='<tr><td>ok</td></tr>'; }"
        " catch(e){ $('aTb').innerHTML=`<tr><td>${errBox(e)}</td></tr>`; } }</script>"
    )
    rows, probs = collect(good)
    if probs:
        problems.append(f"特异性失败：合规样本被报了全局问题 {probs}")
    if any(r["orphan"] or r["no_load"] or r["no_fail"] for r in rows):
        problems.append(f"特异性失败：合规样本被误报 {rows}")

    # 缺陷 1：没人填（孤儿表）
    orphan_src = '<table><tbody id="bTb"></tbody></table>'
    rows, _ = collect(orphan_src)
    if not rows or not rows[0]["orphan"]:
        problems.append("敏感性失败：孤儿表（没人填）没被报出来")

    # 缺陷 2：只有数据写入，没有加载态
    no_load_src = (
        '<table><tbody id="cTb"></tbody></table>'
        "<script>function cLoad(){ $('cTb').innerHTML='<tr><td>x</td></tr>'; }</script>"
    )
    rows, _ = collect(no_load_src)
    if not rows or not rows[0]["no_load"]:
        problems.append("敏感性失败：缺加载态没被报出来")

    # 缺陷 3：失败只弹 toast（meView 的病）
    no_fail_src = (
        '<table><tbody id="dTb">${loadingRow(2)}</tbody></table>'
        "<script>async function dLoad(){ try{ $('dTb').innerHTML='<tr><td>x</td></tr>'; }"
        " catch(e){ toast(e.message,'err'); } }</script>"
    )
    rows, _ = collect(no_fail_src)
    if not rows or not rows[0]["no_fail"]:
        problems.append("敏感性失败：缺失败态（只弹 toast）没被报出来")

    # ---- 别名写入：两种方向都要对（第 167 轮补的盲区）----
    # ① 特异性：只用别名写、三态齐全的表**不能**被判成孤儿
    alias_good = (
        '<table><tbody id="eTb">${loadingRow(2)}</tbody></table>'
        "<script>async function eLoad(){ const tb=$('eTb');"
        " tb.innerHTML=loadingRow(2);"
        " try{ tb.innerHTML='<tr><td>ok</td></tr>'; }"
        " catch(e){ tb.innerHTML=`<tr><td>${errBox(e)}</td></tr>`; } }</script>"
    )
    rows, _ = collect(alias_good)
    if not rows or rows[0]["orphan"] or rows[0]["no_load"] or rows[0]["no_fail"]:
        problems.append(f"特异性失败：别名写入的合规表被误报 {rows}")

    # ② 敏感性：取了别名却从没写过 —— 仍是孤儿表
    alias_orphan = (
        '<table><tbody id="fTb"></tbody></table>'
        "<script>function fLoad(){ const tb=$('fTb'); console.log(tb); }</script>"
    )
    rows, _ = collect(alias_orphan)
    if not rows or not rows[0]["orphan"]:
        problems.append("敏感性失败：取了别名却没写过，没被报成孤儿表")

    # ---- 非空性：真实文件必须真量到东西 ----
    try:
        src = INDEX.read_text(encoding="utf-8")
    except OSError as exc:
        return problems + [f"非空性失败：读不到目标文件 {INDEX.name}：{exc}"]
    rows, probs = collect(src)
    if len(rows) < MIN_TBODIES:
        problems.append(
            f"非空性失败：只量到 {len(rows)} 张表（下限 {MIN_TBODIES}）—— "
            "目标文件被改小了或尺子的正则瞎了"
        )
    if probs:
        problems.extend(f"真实文件全局问题：{p}" for p in probs)
    return problems


def main() -> int:
    if "--self-check" in sys.argv:
        probs = self_check()
        for p in probs:
            print(f"  [FAIL] {p}")
        print(f"尺子自检 {'通过' if not probs else '失败'}")
        return 0 if not probs else 2

    # 自检在主路径也要跑并**打印可 grep 的行**（§5.14 判据 15）：
    # 自检失败 => 这一轮的所有数字不可采信，直接退 2。
    probs = self_check()
    if probs:
        print("尺子自检 失败 —— 这一轮的数字不可采信：")
        for p in probs:
            print(f"  **失败** {p}")
        return 2
    print("尺子自检 通过（敏感性 + 特异性 + 非空性）")

    ruler = Ruler("table_ui", MIN_CHECKS)
    try:
        src = INDEX.read_text(encoding="utf-8")
    except OSError as exc:
        ruler.record(False, "目标文件可读", f"{exc}")
        return ruler.finish()
    ruler.check(True, "目标文件可读", INDEX.name)

    rows, global_probs = collect(src)
    for p in global_probs:
        ruler.check(False, "全局判据", p)
    for r in rows:
        bad = [k for k in ("orphan", "no_load", "no_fail") if r[k]]
        label = {"orphan": "无人填充", "no_load": "缺加载态", "no_fail": "缺失败态"}
        detail = "三态齐全" if not bad else "；".join(label[b] for b in bad)
        ruler.check(not bad, f"三态 · {r['id']}", detail)

    n = len(rows)
    ruler.check(n >= MIN_TBODIES, "非空性 · tbody 数",
                f"{n} 张（下限 {MIN_TBODIES}）")
    if n != MIN_TBODIES:
        print(f"!! 下限陈旧：tbody 实测 {n}，登记 {MIN_TBODIES}。"
              "页面增删后要同步改 MIN_TBODIES 与 MIN_CHECKS。")
    return ruler.finish()


import re  # noqa: E402  (放在底部：模块 docstring 之后才用得到；保持顶部干净)

#: 命令行面（第 128 轮 W66）：拼错的开关必须当场报错，不能静默跑全量。
_ARGS = {"prog": "check_table_ui.py", "summary": "表格 UI 三态（加载 / 空 / 失败）", "flags": ("--self-check",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    sys.exit(main())
