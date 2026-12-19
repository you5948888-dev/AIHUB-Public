"""守「表格三态尺子」本身（第 51 轮）。

`scripts/check_table_ui.py` 把每张表的「有人填 / 有加载态 / 有失败态」变成
可静态判定的三条不变式。本文件守的是**这把尺子自己**：

- 它的三条判据必须**有牙**（注入已知缺陷必须报出来）——
  只断言「现在通过」的守卫遇到「判据被删光」的变异是哑的；
- 它必须**特异性**成立（合规写法不许被误报）——
  逐格兜底（`FAIL_TEXT`）与 `kbDocRender` 的 `emptyBox` 是合法形态；
- 它必须**非空性**成立（真量到了 23 张表）——
  目标文件被清空时它必须判「没量」，不是「通过」。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.check_table_ui import INDEX, MIN_CHECKS, MIN_TBODIES, collect, self_check

RULER = Path("scripts/check_table_ui.py")
RUNNER = Path("scripts/verify_ui_all.sh")

PY = sys.executable


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [PY, str(RULER), *args], capture_output=True, text=True, encoding="utf-8"
    )


class TestTheRulerHasTeeth:
    """三条判据各自都要能抓到对应的缺陷 —— 不是只验「现在全绿」。"""

    def test_orphan_table_is_caught(self):
        src = '<table><tbody id="xTb"></tbody></table>'
        rows, _ = collect(src)
        assert rows and rows[0]["orphan"], "孤儿表（没人填）没被报出来"

    def test_missing_load_state_is_caught(self):
        src = (
            '<table><tbody id="xTb"></tbody></table>'
            "<script>$('xTb').innerHTML='<tr><td>x</td></tr>';</script>"
        )
        rows, _ = collect(src)
        assert rows and rows[0]["no_load"], "缺加载态没被报出来"

    def test_missing_fail_state_is_caught(self):
        """失败只弹 toast（meView 的病）必须被报出来。"""
        src = (
            '<table><tbody id="xTb">${loadingRow(2)}</tbody></table>'
            "<script>async function f(){ try{ $('xTb').innerHTML='<tr><td>x</td></tr>'; }"
            " catch(e){ toast(e.message,'err'); } }</script>"
        )
        rows, _ = collect(src)
        assert rows and rows[0]["no_fail"], "缺失败态没被报出来"

    def test_the_injected_defects_fail_the_real_run(self):
        """把 meView 的失败态从真实文件里删掉，整把尺子必须变红。

        这条是「有牙」的端到端验证：上面三条只验了 `collect()`，
        这里验「判据真的进了退出码」。
        """
        src = INDEX.read_text(encoding="utf-8")
        # 第 201 轮：模型评测页照参考站重排，结果区不再是静态表格（meResultTb 没了），
        # 这条「有牙」验证改用另一张真表：文件管理的 fmTb。
        anchor = "$('fmTb').innerHTML=`<tr><td colspan=\"11\">${errBox(e,'重试','fmLoad()')}</td></tr>`;"
        assert anchor in src, "锚点烂了：fmTb 的失败态写法变了，守卫要跟着改"
        mutated = src.replace(anchor, "toast(e.message,'err');")
        rows, _ = collect(mutated)
        hit = [r for r in rows if r["id"] == "fmTb"]
        assert hit and hit[0]["no_fail"], "删掉失败态后尺子没红 —— 判据空转"


class TestTheRulerIsNotOvereager:
    """特异性：合规形态不许被误报 —— 见谁都报的尺子和真尺子一样没用。"""

    def test_compliant_sample_passes(self):
        src = (
            '<table><tbody id="aTb">${loadingRow(3)}</tbody></table>'
            "<script>function aLoad(){ $('aTb').innerHTML=loadingRow(3);"
            " try{ $('aTb').innerHTML='<tr><td>ok</td></tr>'; }"
            " catch(e){ $('aTb').innerHTML=`<tr><td>${errBox(e)}</td></tr>`; } }</script>"
        )
        rows, probs = collect(src)
        assert not probs, f"合规样本被报了全局问题 {probs}"
        assert not any(r["orphan"] or r["no_load"] or r["no_fail"] for r in rows), (
            f"合规样本被误报 {rows}"
        )

    def test_emptybox_counts_as_a_failure_state(self):
        """`kbDocRender` 用 `emptyBox` 表达失败态 —— 漏了它就是误报源。"""
        src = (
            '<table><tbody id="bTb">${loadingRow(2)}</tbody></table>'
            "<script>$('bTb').innerHTML=`<tr><td>${emptyBox('加载失败','x')}</td></tr>`;</script>"
        )
        rows, _ = collect(src)
        assert rows and not rows[0]["no_fail"], "emptyBox 没被认成失败态"

    def test_per_cell_fail_text_counts(self):
        """逐格兜底（FAIL_TEXT）是合法的另一种失败态（原 `setLoad` 的形态）。"""
        src = (
            '<table><tbody id="cTb">${loadingRow(4)}</tbody></table>'
            "<script>$('cTb').innerHTML=`<tr><td>${FAIL_TEXT}</td></tr>`;</script>"
        )
        rows, _ = collect(src)
        assert rows and not rows[0]["no_fail"], "逐格兜底没被认成失败态"


class TestNonEmptiness:
    """「尺子瞎了」与「页面干净」同形 —— 非空性是唯一的区分。"""

    def test_real_file_measures_enough_tables(self):
        src = INDEX.read_text(encoding="utf-8")
        rows, probs = collect(src)
        assert not probs, f"真实文件有全局问题 {probs}"
        assert len(rows) >= MIN_TBODIES, (
            f"只量到 {len(rows)} 张表（下限 {MIN_TBODIES}）"
        )

    def test_self_check_passes(self, monkeypatch):
        probs = self_check()
        assert not probs, f"尺子自检失败：{probs}"
        # 第 87 轮修：光「真实代码上自检通过」不够 —— 把「缺失败态」那条
        # 敏感性判据整段删掉，自检照样会因为别的判据返回问题列表（甚至
        # 也可能恰好返回 []），这条测试依然绿（M408 正是这样一直
        # 「未被抓住」）。所以要**真验一次**：把 collect() 换成「永远报不出
        # no_fail」的替身，自检必须自己报出「缺失败态」。
        import scripts.check_table_ui as tui

        def blind_collect(_src):
            rows = [
                {
                    "id": f"t{i}Tb",
                    "writes": 1,
                    "orphan": False,
                    "no_load": False,
                    "no_fail": False,
                }
                for i in range(MIN_TBODIES)
            ]
            return rows, []

        monkeypatch.setattr(tui, "collect", blind_collect)
        problems = self_check()
        assert any("缺失败态" in p for p in problems), (
            f"自检没能发现「缺失败态」的尺子 —— 敏感性判据被删了也没人管：{problems}"
        )

    def test_floor_literals_reconcile(self):
        assert MIN_CHECKS == MIN_TBODIES + 2, (
            "MIN_CHECKS ≠ MIN_TBODIES + 2 —— 每 tbody 1 条 + 全局 2 条的对账断了"
        )


class TestTheRunnerJudgesTheRuler:
    """横向验收必须**判退出码**且**认自检行**（§5.14 判据 16/17）。"""

    def test_runner_judges_exit_code(self):
        src = RUNNER.read_text(encoding="utf-8")
        assert '[ "$TUI_RC" -ne 0 ]' in src, (
            "runner 没判 table_ui 的退出码 —— 尺子退 3（没量）会被当成功"
        )
        # 第 87 轮：判了退出码还要**记失败**。把 `then` 后面掏空（`then :; fi`）
        # 时，上面那句只查条件子串的断言仍成立，而真失败被静默吞掉。
        assert re.search(r'\[ "\$TUI_RC" -ne 0 \]; then\s+FAILED\+=', src), (
            "判了退出码却没记失败 —— `then` 后面不是 `FAILED+=`，真失败被吞掉"
        )

    def test_runner_asserts_the_self_check_line(self):
        src = RUNNER.read_text(encoding="utf-8")
        assert '[ "$TUI_SELF" = "尺子自检 通过" ]' in src, (
            "runner 没 grep 尺子自检行 —— 尺子自检失败时数字不可采信却照常通过"
        )
        # 第 87 轮：grep 到自检行还要**据此判负**。把 `||` 后面换成 `true` 时，
        # 上面那句只查条件子串的断言仍成立，而「自检未通过」被静默吞掉。
        assert re.search(r'\[ "\$TUI_SELF" = "尺子自检 通过" \]\s*\|\|\s*FAILED\+=', src), (
            "自检行判负后没记失败 —— `||` 后面不是 `FAILED+=`，自检失败被吞掉"
        )

    def test_runner_judges_each_defect_class(self):
        """三类缺陷各自单独判 —— 退出码 1 可能是别的失败，合并不了。"""
        src = RUNNER.read_text(encoding="utf-8")
        for token in ("无人填充", "缺加载态", "缺失败态"):
            assert token in src, f"runner 没单独判「{token}」"


class TestTheRulerSourceItself:
    """守卫的守卫：尺子源码的结构不能被悄悄改坏。"""

    def test_main_runs_self_check_and_prints_greppable_line(self):
        """自检行必须在主路径也打印（§5.14 判据 15）——否则上层 grep 到空。"""
        src = RULER.read_text(encoding="utf-8")
        m = re.search(r"def main\(\) -> int:\n(.*?)(?=\n(def |import |if __name__))", src, re.S)
        assert m, "找不到 main()"
        body = m.group(1)
        assert "self_check()" in body, "主路径没跑自检"
        assert 'print("尺子自检 通过' in body, "主路径成功时没打印自检行 —— 上层 grep 不到"

    def test_collect_is_pure_no_fs_access(self):
        """`collect()` 必须是纯函数（自检直接喂合成输入的前提）。"""
        src = RULER.read_text(encoding="utf-8")
        m = re.search(r"def collect\(src: str\).*?(?=\ndef |\Z)", src, re.S)
        assert m, "找不到 collect()"
        body = m.group(0)
        assert "read_text" not in body and "open(" not in body, (
            "collect() 里在读文件 —— 自检就没法喂合成输入了"
        )
