"""工具模块测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.tools import (
    BaseTool,
    CreditCalculatorTool,
    DateTimeTool,
    MajorInfoTool,
    ToolParameter,
    ToolRegistry,
)


class TestToolRegistry:
    """工具注册表测试。"""

    def setup_method(self):
        """测试前准备。"""
        ToolRegistry.clear()

    def test_register_tool(self):
        """测试注册工具。"""
        tool = DateTimeTool()
        ToolRegistry.register(tool)

        assert "get_current_datetime" in ToolRegistry.get_all_tools()

    def test_get_schemas(self):
        """测试获取Schema。"""
        tool = MajorInfoTool()
        ToolRegistry.register(tool)

        schemas = ToolRegistry.get_schemas()
        assert len(schemas) == 1
        assert schemas[0]["function"]["name"] == "get_major_info"

    def test_execute_tool(self):
        """测试执行工具。"""
        tool = DateTimeTool()
        ToolRegistry.register(tool)

        result = ToolRegistry.execute_tool("get_current_datetime")
        assert "年" in result and "月" in result

    def test_execute_not_found(self):
        """测试工具不存在。"""
        with pytest.raises(Exception):
            ToolRegistry.execute_tool("nonexistent_tool")


class _BrokenTool(BaseTool):
    name = "broken_tool"
    description = "总是失败"

    def get_parameters(self):
        return []

    def execute(self, **kwargs):
        raise RuntimeError("内部炸了")


class TestToolSchemaAndErrors:
    """第 131 轮 W51：`ToolSchema` 与 `ToolExecutionError` 必须真的被构造/抛出。"""

    def setup_method(self):
        ToolRegistry.clear()

    def test_schema_is_validated_against_an_empty_name(self):
        from pydantic import ValidationError

        class NamelessTool(BaseTool):
            name = ""
            description = "没有名字"

            def get_parameters(self):
                return []

            def execute(self, **kwargs):
                return ""

        with pytest.raises(ValidationError):
            NamelessTool().to_schema()

    def test_to_schema_keeps_the_openai_shape(self):
        schema = MajorInfoTool().to_schema()
        assert schema["type"] == "function"
        assert schema["function"]["parameters"]["required"] == ["major_name"]

    def test_tool_failure_is_wrapped_with_code_and_tool_name(self):
        from app.runtime.errors import ToolExecutionError

        ToolRegistry.register(_BrokenTool())
        with pytest.raises(ToolExecutionError) as excinfo:
            ToolRegistry.execute_tool("broken_tool")

        assert excinfo.value.code == "tool_error"
        assert excinfo.value.details["tool"] == "broken_tool"
        assert excinfo.value.details["error_type"] == "RuntimeError"
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        assert "broken_tool" in str(excinfo.value)

    def test_runner_turns_the_error_into_a_structured_result(self):
        from app.agents.runner import _execute_tool

        ToolRegistry.register(_BrokenTool())
        result = _execute_tool(ToolRegistry, "broken_tool", {})
        assert result["reason"] == "failed"
        assert result["code"] == "tool_error"


class TestMajorInfoTool:
    """专业信息工具测试。"""

    def test_get_parameters(self):
        """测试获取参数。"""
        tool = MajorInfoTool()
        params = tool.get_parameters()

        assert len(params) == 1
        assert params[0].name == "major_name"

    def test_execute(self):
        """测试执行。"""
        tool = MajorInfoTool()
        result = tool.execute(major_name="人工智能")

        assert "人工智能" in result
        assert "160" in result

    def test_execute_not_found(self):
        """测试专业不存在。"""
        tool = MajorInfoTool()
        result = tool.execute(major_name="不存在的专业")

        assert "未找到" in result


class TestCreditCalculatorTool:
    """学分计算工具测试。"""

    def test_execute_basic(self):
        """测试基本执行。"""
        tool = CreditCalculatorTool()
        result = tool.execute(major="人工智能")

        assert "160" in result

    def test_execute_with_completed(self):
        """测试带已修学分。"""
        tool = CreditCalculatorTool()
        result = tool.execute(major="人工智能", completed_credits=100)

        assert "100" in result
        assert "60" in result  # 剩余学分


class TestDateTimeTool:
    """日期时间工具测试。"""

    def test_execute(self):
        """测试执行。"""
        tool = DateTimeTool()
        result = tool.execute()

        assert "年" in result
        assert "月" in result
        assert "日" in result


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
