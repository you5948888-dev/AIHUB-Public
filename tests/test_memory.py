"""记忆模块测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.memory import LongTermMemory, MemoryManager, ShortTermMemory


class TestShortTermMemory:
    """短期记忆测试。"""

    def setup_method(self):
        """测试前准备。"""
        self.memory = ShortTermMemory(max_size=10)

    def test_add_and_get(self):
        """测试添加和获取。"""
        self.memory.add("你好", "user")
        self.memory.add("你好！有什么可以帮助你的？", "assistant")

        recent = self.memory.get_recent(10)
        assert len(recent) == 2
        assert recent[0].content == "你好"
        assert recent[1].content == "你好！有什么可以帮助你的？"

    def test_max_size(self):
        """测试最大容量。"""
        for i in range(15):
            self.memory.add(f"消息{i}", "user")

        recent = self.memory.get_recent(100)
        assert len(recent) == 10  # 最多保留10条

    def test_get_context(self):
        """测试获取上下文。"""
        self.memory.add("什么是RAG？", "user")
        self.memory.add("RAG是检索增强生成技术。", "assistant")

        context = self.memory.get_context(max_tokens=1000)
        assert "什么是RAG" in context
        assert "检索增强生成" in context

    def test_clear(self):
        """测试清空。"""
        self.memory.add("测试", "user")
        self.memory.clear()

        recent = self.memory.get_recent(10)
        assert len(recent) == 0


class TestMemoryManager:
    """记忆管理器测试。"""

    def setup_method(self):
        """测试前准备。"""
        self.manager = MemoryManager(user_id=1, conversation_id=1)

    def test_add_message(self):
        """测试添加消息。"""
        self.manager.add_message("测试问题", "user")
        self.manager.add_message("测试回答", "assistant")

        recent = self.manager.get_recent_messages(10)
        assert len(recent) == 2

    def test_get_context(self):
        """测试获取上下文。"""
        self.manager.add_message("问题", "user")
        self.manager.add_message("答案", "assistant")

        context = self.manager.get_context(max_tokens=1000)
        assert "问题" in context
        assert "答案" in context

    def test_importance_calculation(self):
        """测试重要性计算。"""
        # 用户消息应该有较高重要性
        importance1 = self.manager._calculate_importance("普通问题", "user")
        importance2 = self.manager._calculate_importance("普通回答", "assistant")

        assert importance1 > importance2

    def test_important_keywords(self):
        """测试重要关键词。"""
        importance1 = self.manager._calculate_importance("普通问题", "user")
        importance2 = self.manager._calculate_importance("毕业学分要求", "user")

        assert importance2 > importance1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class TestExportSurfaceStaysDeleted:
    """第 119 轮 W34：两个零消费导出方法删除。

    ``ShortTermMemory.to_list`` 与 ``MemoryManager.clear_short_term`` 在 W4 记忆旋钮
    收缩后失去消费者；读到它们只会以为「有导出/清空入口」。
    """

    def test_export_helpers_are_gone(self):
        assert not hasattr(ShortTermMemory, "to_list"), "to_list 又回来了：没有调用点"
        assert not hasattr(MemoryManager, "clear_short_term"), "clear_short_term 又回来了：没有调用点"

    def test_memory_still_works_through_live_methods(self):
        """删的只是导出面：写入/读取/检索必须还在。"""
        for cls, names in (
            (ShortTermMemory, ("add", "get_recent", "get_context", "clear")),
            (MemoryManager, ("add_message", "get_context", "get_recent_messages", "search_history")),
        ):
            for name in names:
                assert hasattr(cls, name), f"{cls.__name__}.{name} 是活方法，不该被删掉"
