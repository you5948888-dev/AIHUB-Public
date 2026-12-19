"""LLM抽象层模块。

提供统一的LLM接口：
- LLM工厂模式
- 多模型适配器
- 模型路由策略
"""

from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, AsyncIterator, Dict, List, Optional

from .config import ConfigFactory
from .exceptions import ErrorCode, ExceptionFactory
from .logger import get_logger

logger = get_logger(__name__)


class LLMProvider(str, Enum):
    """LLM 提供商 —— 只列**本文件真有实现类**的两种。

    第 114 轮：``_create_llm()`` 只有 TongyiLLM/OpenAILLM 两条分支，CLAUDE 与 LOCAL
    没有对应实现类（``grep class .*LLM`` 只有这两个），选中就 raise。
    既然实现不在，就不该在声明面里占位——声明面 = 能力面。
    """

    TONGYI = "tongyi"
    OPENAI = "openai"


class BaseLLM(ABC):
    """LLM基类。"""

    def __init__(self, config: Dict[str, Any]):
        """初始化LLM。

        Args:
            config: 模型配置
        """
        self.config = config
        self.model_name = config.get("model", "unknown")
        self.logger = get_logger(f"llm.{self.__class__.__name__}")

    @abstractmethod
    def invoke(self, prompt: str, **kwargs) -> str:
        """调用LLM。

        Args:
            prompt: 提示词
            **kwargs: 额外参数

        Returns:
            模型响应
        """
        pass

    @abstractmethod
    async def ainvoke(self, prompt: str, **kwargs) -> str:
        """异步调用LLM。

        Args:
            prompt: 提示词
            **kwargs: 额外参数

        Returns:
            模型响应
        """
        pass

    @abstractmethod
    def stream(self, prompt: str, **kwargs) -> AsyncIterator[str]:
        """流式调用LLM。

        Args:
            prompt: 提示词
            **kwargs: 额外参数

        Yields:
            模型响应片段
        """
        pass


class TongyiLLM(BaseLLM):
    """通义千问LLM适配器。"""

    def __init__(self, config: Dict[str, Any]):
        """初始化通义千问LLM。"""
        super().__init__(config)
        self._init_client()

    def _init_client(self):
        """初始化客户端。"""
        try:
            from langchain_community.llms.tongyi import Tongyi

            api_key = self.config.get("api_key")
            if not api_key:
                raise ExceptionFactory.validation("通义千问API Key未配置")

            self.client = Tongyi(
                model=self.model_name,
                dashscope_api_key=api_key,
                temperature=self.config.get("temperature", 0.3),
                max_tokens=self.config.get("max_tokens", 2048),
            )
            self.logger.info(f"通义千问LLM初始化成功: {self.model_name}")
        except ImportError:
            raise ExceptionFactory.llm_error("请安装 langchain-community")
        except Exception as e:
            raise ExceptionFactory.llm_error(f"通义千问LLM初始化失败: {e}")

    def invoke(self, prompt: str, **kwargs) -> str:
        """调用通义千问。"""
        try:
            response = self.client.invoke(prompt, **kwargs)
            return response
        except Exception as e:
            self.logger.error(f"通义千问调用失败: {e}")
            raise ExceptionFactory.llm_error(f"通义千问调用失败: {e}")

    async def ainvoke(self, prompt: str, **kwargs) -> str:
        """异步调用通义千问。"""
        try:
            response = await self.client.ainvoke(prompt, **kwargs)
            return response
        except Exception as e:
            self.logger.error(f"通义千问异步调用失败: {e}")
            raise ExceptionFactory.llm_error(f"通义千问异步调用失败: {e}")

    async def stream(self, prompt: str, **kwargs) -> AsyncIterator[str]:
        """流式调用通义千问。"""
        try:
            async for chunk in self.client.astream(prompt, **kwargs):
                yield chunk
        except Exception as e:
            self.logger.error(f"通义千问流式调用失败: {e}")
            raise ExceptionFactory.llm_error(f"通义千问流式调用失败: {e}")


class OpenAILLM(BaseLLM):
    """OpenAI LLM适配器。"""

    def __init__(self, config: Dict[str, Any]):
        """初始化OpenAI LLM。"""
        super().__init__(config)
        self._init_client()

    def _init_client(self):
        """初始化客户端。"""
        try:
            from langchain_openai import ChatOpenAI

            api_key = self.config.get("api_key")
            if not api_key:
                raise ExceptionFactory.validation("OpenAI API Key未配置")

            self.client = ChatOpenAI(
                model=self.model_name,
                openai_api_key=api_key,
                temperature=self.config.get("temperature", 0.3),
                max_tokens=self.config.get("max_tokens", 2048),
            )
            self.logger.info(f"OpenAI LLM初始化成功: {self.model_name}")
        except ImportError:
            raise ExceptionFactory.llm_error("请安装 langchain-openai")
        except Exception as e:
            raise ExceptionFactory.llm_error(f"OpenAI LLM初始化失败: {e}")

    def invoke(self, prompt: str, **kwargs) -> str:
        """调用OpenAI。"""
        try:
            from langchain_core.messages import HumanMessage

            response = self.client.invoke([HumanMessage(content=prompt)], **kwargs)
            return response.content
        except Exception as e:
            self.logger.error(f"OpenAI调用失败: {e}")
            raise ExceptionFactory.llm_error(f"OpenAI调用失败: {e}")

    async def ainvoke(self, prompt: str, **kwargs) -> str:
        """异步调用OpenAI。"""
        try:
            from langchain_core.messages import HumanMessage

            response = await self.client.ainvoke([HumanMessage(content=prompt)], **kwargs)
            return response.content
        except Exception as e:
            self.logger.error(f"OpenAI异步调用失败: {e}")
            raise ExceptionFactory.llm_error(f"OpenAI异步调用失败: {e}")

    async def stream(self, prompt: str, **kwargs) -> AsyncIterator[str]:
        """流式调用OpenAI。"""
        try:
            from langchain_core.messages import HumanMessage

            async for chunk in self.client.astream([HumanMessage(content=prompt)], **kwargs):
                if chunk.content:
                    yield chunk.content
        except Exception as e:
            self.logger.error(f"OpenAI流式调用失败: {e}")
            raise ExceptionFactory.llm_error(f"OpenAI流式调用失败: {e}")


class LLMFactory:
    """LLM工厂类。

    使用示例：
        # 初始化工厂
        LLMFactory.initialize()

        # 获取LLM实例
        llm = LLMFactory.get_llm()

        # 调用LLM
        response = llm.invoke("你好")
    """

    _instance: Optional["LLMFactory"] = None
    _llm: Optional[BaseLLM] = None
    _initialized: bool = False

    def __new__(cls):
        """单例模式。"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    def initialize(cls, provider: Optional[str] = None) -> None:
        """初始化LLM工厂。

        Args:
            provider: LLM提供商（可选，默认从配置读取）
        """
        if cls._initialized:
            return

        config = ConfigFactory()
        llm_config = config.get_section("llm")

        # 确定提供商
        if provider is None:
            provider = llm_config.get("provider", "tongyi")

        # 获取API Key
        api_key = llm_config.get("api_key")
        if not api_key:
            import os

            api_key = os.getenv("TONGYI_API_KEY") or os.getenv("OPENAI_API_KEY")

        llm_config["api_key"] = api_key

        # 创建LLM实例
        cls._llm = cls._create_llm(provider, llm_config)
        cls._initialized = True

        logger.info(f"LLM工厂初始化完成: {provider}")

    @classmethod
    def _create_llm(cls, provider: str, config: Dict[str, Any]) -> BaseLLM:
        """创建LLM实例。

        Args:
            provider: LLM提供商
            config: 配置

        Returns:
            LLM实例
        """
        if provider == LLMProvider.TONGYI:
            return TongyiLLM(config)
        elif provider == LLMProvider.OPENAI:
            return OpenAILLM(config)
        else:
            raise ExceptionFactory.llm_error(f"不支持的LLM提供商: {provider}")

    @classmethod
    def get_llm(cls) -> BaseLLM:
        """获取LLM实例。

        Returns:
            LLM实例
        """
        if not cls._initialized:
            cls.initialize()
        return cls._llm

    @classmethod
    def reset(cls) -> None:
        """重置工厂。"""
        cls._llm = None
        cls._initialized = False


# 便捷函数
def get_llm() -> BaseLLM:
    """获取LLM实例的便捷函数。"""
    return LLMFactory.get_llm()
