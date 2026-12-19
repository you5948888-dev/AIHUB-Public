"""工具市场目录（只读目录；安装状态的唯一真源在数据库）。

**「安装 / 卸载」只对真有落点的取值存在**（第 114 轮 W1）：

* 内置工具是代码，随进程加载，本来就没有「装 / 卸」这回事 →
  `uninstallable=False`，接口对它返回 400 并说明去哪儿停用；
* 自定义工具存在库里，`installed` 就是 `CustomTool.enabled`，
  运行器按这个标志过滤（`app/tools/custom_tool.py::load_custom_tools` 只取 `enabled == 1`）。

改之前的形态：`installed` 写死 `True`，`install_tool()` / `uninstall_tool()`
只翻一个进程内存字典，**没人读它、重启即失效** —— 界面点「卸载」之后
工具照旧进 schema、照旧能被智能体调用。这一族缺陷由
`scripts/check_request_field_consumption.py`（A 尺子）与
`scripts/check_unwired_modules.py`（C 尺子）在门 C 里守住。
"""

from typing import Any, Dict, List, Optional

from .registry import ToolRegistry


class ToolMarketplace:
    """工具市场目录：注册表里的内置工具 + 数据库里的自定义工具。"""

    def __init__(self, registry: ToolRegistry):
        self.registry = registry
        self.marketplace_tools: Dict[str, Dict[str, Any]] = {}

    def register_tool(self, tool_id: str, tool_info: Dict[str, Any]) -> None:
        """登记一个条目到目录。"""
        self.marketplace_tools[tool_id] = tool_info

    def get_tool(self, tool_id: str) -> Optional[Dict[str, Any]]:
        """按 id 取目录条目。"""
        return self.marketplace_tools.get(tool_id)

    def has_tool(self, tool_id: str) -> bool:
        """目录里有没有这个工具（用于区分「不存在」与「存在但不可卸载」）。"""
        return tool_id in self.marketplace_tools

    def list_tools(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        """列目录，可按分类过滤。"""
        if category:
            return [t for t in self.marketplace_tools.values() if t.get("category") == category]
        return list(self.marketplace_tools.values())

    def search_tools(self, query: str) -> List[Dict[str, Any]]:
        """按名称 / 描述搜索目录。"""
        results = []
        for tool in self.marketplace_tools.values():
            if query.lower() in tool.get("name", "").lower() or query.lower() in tool.get("description", "").lower():
                results.append(tool)
        return results
