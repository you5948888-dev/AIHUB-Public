"""字段契约体检工具自身的守卫（第 18 轮）。

`scripts/check_field_contract.py` 是用来找「前端读了后端没有的字段名」的量尺。
量尺本身也会坏——**守卫若对旧代码也全绿，就等于没守住任何东西**，
所以这里既测它的识别能力，也拿本轮真修掉的三处做回归。

工具不是包（`scripts/` 没有 `__init__.py`），用 importlib 按路径加载。
"""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
TOOL_PATH = ROOT / "scripts" / "check_field_contract.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("check_field_contract", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_field_contract"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tool():
    assert TOOL_PATH.exists(), "字段契约体检脚本不见了"
    return _load_tool()


class TestToolSeesWhatItShould:
    """量尺本身要能认出该认的东西。"""

    def test_it_matches_a_router_prefixed_path(self, tool):
        """路由写在 `APIRouter(prefix=...)` 下时，前缀要补上才可能对上。

        这一条是本轮的真实翻车点：只读装饰器里的路径，204 个接口里
        只有 1 处能对上，等于量了个寂寞。
        """
        endpoints = tool.load_endpoints()
        keys = tool.match_endpoint(endpoints, "post", "/api/advanced/reflection/evaluate")
        assert keys is not None, "带 prefix 的路由没能对上（前缀没补）"
        assert "quality_score" in keys, "路由函数体里的字典键没有被采集到"

    def test_it_skips_array_element_reads(self, tool):
        """`d.list.map(x=>x.id)` 里的 `x.id` 是元素字段，不该被当成响应字段。"""
        text = "const d=unwrap(await get('/api/x'));\nconst ids=(d.list||[]).map(x=>x.id);\n"
        depths = tool._array_method_depths(text)
        pos = text.index("x.id") + 2
        assert depths[pos] == "map", "数组回调里的字段没有被识别出来（会产生大量假阳性）"
        assert depths[text.index("d.list")] is None, "回调外的读取被误判成了数组元素"

    def test_scan_bounds_reads_by_statement(self, tool, tmp_path, monkeypatch):
        """同名变量的读取不能串到隔壁函数去。

        本项目里 `const d=...` 到处都是；只看「后面 N 行」会把别的 `d` 算进来。
        """
        html = (
            "async function a(){\n"
            "  const d=unwrap(await get('/api/one'));\n"
            "  use(d.alpha);\n"
            "}\n"
            "async function b(){\n"
            "  const d=unwrap(await get('/api/two'));\n"
            "  use(d.beta);\n"
            "}\n"
        )
        fake = tmp_path / "index.html"
        fake.write_text(html, encoding="utf-8")
        monkeypatch.setattr(tool, "INDEX", fake)
        fields = {(url, field) for _m, url, _v, _ln, field in tool.scan()}
        assert ("/api/one", "alpha") in fields
        assert ("/api/two", "beta") in fields
        assert ("/api/one", "beta") not in fields, "隔壁函数的读取串进来了"
        assert ("/api/two", "alpha") not in fields, "隔壁函数的读取串进来了"


class TestTheThreeFieldsWeFixedStayFixed:
    """回归：本轮真修掉的三处，量尺上不该再报出来。

    注意 `items` 仍会出现在报告里——那是 `d.items||[]` 的**兜底分支**，
    现在有 `Array.isArray(d)?d:` 在前面顶着，属于合法的防御性代码。
    """

    def _report(self, tool, capsys):
        # 不起服务也能跑：脚本的键名来自源码，不依赖 OpenAPI
        code = tool.main()
        return code, capsys.readouterr().out

    def test_no_frontend_reads_a_field_the_endpoint_never_returns(self, tool, capsys):
        _code, out = self._report(tool, capsys)
        for field in ("· score ", "· requests ", "· tokens "):
            assert field not in out, f"{field.strip()} 又被报出来了（字段名又对不上了）：\n{out}"
