"""配置工厂模块。

提供统一的配置管理功能：
- 配置文件加载（YAML、JSON、.env）
- 环境变量覆盖
- 配置验证
- 配置热更新（可选）
"""

import os
from pathlib import Path
from typing import Any, Optional

import yaml
from dotenv import load_dotenv

# 默认配置文件：**按项目根目录解析，不依赖当前工作目录**。
# 以前默认值是一个裸的 "config.yaml"，从别的目录启动就找不到，
# 而且找不到时**没有任何提示**。
_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_CONFIG_PATH = str(_ROOT / "config.yaml")
_DEFAULT_ENV_PATH = str(_ROOT / ".env")


class ConfigFactory:
    """配置工厂类。

    使用示例：
        # 初始化配置
        config = ConfigFactory.load("config.yaml")

        # 获取配置值
        db_host = config.get("database.host", "localhost")

        # 获取嵌套配置
        llm_config = config.get_section("llm")
    """

    _instance: Optional["ConfigFactory"] = None
    # **这三个都只写在类上，不写实例**（第 31 轮）。
    # 修之前 ``load()`` 写的是 ``instance._config`` / ``instance._config_path``，
    # 而这里声明的是类属性 —— 于是同一个单例有两个存储位置，
    # ``ConfigFactory._config`` 恒为 ``{}`` 而真正的值在实例上。
    # 症状：同一个用例**单独跑绿、整套跑红**。
    # 守卫见 ``tests/test_config_sources_are_singular.py``。
    _config: dict[str, Any] = {}
    _config_path: Optional[Path] = None
    # 是否已经尝试过加载。**惰性加载的开关**——见 ``_ensure_loaded``。
    _loaded: bool = False

    def __new__(cls):
        """单例模式。"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    def load(
        cls,
        config_path: str = _DEFAULT_CONFIG_PATH,
        env_file: str = _DEFAULT_ENV_PATH,
        override_env: bool = True,
    ) -> "ConfigFactory":
        """加载配置文件。

        **``_config`` / ``_config_path`` 必须写在类上，不能写在实例上**（第 31 轮）。
        修之前这里写的是 ``instance._config = …``，而类里声明的是
        ``_config: dict = {}`` —— 于是**同一个单例有两个存储位置**：

            ConfigFactory._config        → 恒为 {}（类属性，从来没被赋值过）
            ConfigFactory()._config      → 真正的配置（实例属性）

        实测：``load()`` 之后 ``ConfigFactory._config is ConfigFactory()._config``
        为 **False**，类属性永远是空字典。任何通过类访问它的人
        （包括测试里的 ``monkeypatch.setattr(ConfigFactory, "_config", …)``）
        都会对着一个空字典操作，而真正的值在实例上。

        症状很有辨识度：**同一个用例单独跑绿、整套跑红** ——
        整套跑时前面已经有人调过 ``load()``，实例属性存在，
        于是类属性上的改动不再被读到。

        Args:
            config_path: 配置文件路径
            env_file: 环境变量文件路径
            override_env: 是否用环境变量覆盖配置

        Returns:
            ConfigFactory实例
        """
        instance = cls()
        cls._config_path = Path(config_path)
        cls._loaded = True

        # 加载环境变量
        if Path(env_file).exists():
            load_dotenv(env_file)

        # 加载YAML配置
        if cls._config_path.exists():
            with open(cls._config_path, "r", encoding="utf-8") as f:
                cls._config = yaml.safe_load(f) or {}
        else:  # pragma: no cover - 路径错到这一步说明部署有问题
            from .logger import get_logger

            get_logger(__name__).error(
                "配置文件不存在：%s —— 所有配置项都会退回代码里的默认值，"
                "而代码里**没有任何地方**会因此报错。",
                cls._config_path,
            )
            cls._config = {}

        # 用环境变量覆盖配置
        if override_env:
            instance._override_from_env()

        return instance

    @classmethod
    def _ensure_loaded(cls) -> None:
        """首次读取配置时按需加载 ``config.yaml``。

        **为什么需要这个**：``load()`` 以前**从来没有被任何地方调用过**
        （全仓只有一处调用，在 ``scripts/init_db.py``，而且指向一个不存在的
        ``config/config.yaml``）。于是 ``ConfigFactory._config`` 一直是空字典，
        每一个 ``get_config("任意键", 默认值)`` 都静默返回默认值 ——
        整个 ``config.yaml`` 是一份**死配置**：改了不生效，也没人报错。

        实测（第 23 轮）：``ConfigFactory().to_dict()`` 返回 ``{}``，
        ``get_config("llm.model")`` 返回 ``None``。

        惰性加载而不是「在 main.py 里调一次」：配置的读取点分散在
        core / middleware / api 各处，靠「记得在入口调用」迟早会漏；
        而且脚本、测试、CLI 各有各的入口。
        """
        if cls._loaded:
            return
        cls.load()

    def _override_from_env(self) -> None:
        """用环境变量覆盖配置。"""
        # LLM配置
        if os.getenv("LLM_PROVIDER"):
            self._config.setdefault("llm", {})["provider"] = os.getenv("LLM_PROVIDER")
        if os.getenv("LLM_MODEL"):
            self._config.setdefault("llm", {})["model"] = os.getenv("LLM_MODEL")
        if os.getenv("LLM_API_KEY"):
            self._config.setdefault("llm", {})["api_key"] = os.getenv("LLM_API_KEY")

        # 服务器配置
        if os.getenv("HOST"):
            self._config.setdefault("server", {})["host"] = os.getenv("HOST")
        if os.getenv("PORT"):
            self._config.setdefault("server", {})["port"] = int(os.getenv("PORT", "8090"))

        # 数据库配置：**刻意不把 DATABASE_URL 回写进 _config**。
        # 这里原先有一条 ``database.url = os.getenv("DATABASE_URL")``，而
        # ``resolve_database_url()`` 的第 2 优先级正是 ``database.url`` ——
        # 于是形成回环：环境变量一旦被读进这份**进程级缓存**，
        # 之后即使撤掉环境变量，配置里仍然留着那个 URL。
        # 实测代价（第 114 轮）：先跑 ``tests/test_agent_tools.py`` 再跑
        # ``tests/test_permissions.py``，后者新建的 app 会连到**前一个模块
        # 已经删掉的临时库**，4 条鉴权用例从 403 变成 401，
        # 而失败信息指向一段无辜的鉴权代码。
        # 生产侧同一条路径也成立：环境变量改过又撤掉的进程，会一直连旧库。
        # 环境变量本来就在 ``resolve_database_url()`` 的第 1 优先级生效，
        # 这份回写既多余又有害。守卫见
        # ``tests/test_config_sources_are_singular.py``。

        # 通义千问API Key
        if os.getenv("TONGYI_API_KEY"):
            self._config.setdefault("llm", {})["api_key"] = os.getenv("TONGYI_API_KEY")

        # 鉴权总开关。与 AF_JWT_SECRET 一样走环境变量，便于「同一份代码、
        # 不同部署用不同策略」——把开关写死在 config.yaml 里会逼着每台机器
        # 都去改仓库里的文件。
        auth_flag = os.getenv("AF_AUTH_ENABLED")
        if auth_flag is not None:
            self._config.setdefault("auth", {})["enabled"] = auth_flag.strip().lower() in (
                "1",
                "true",
                "yes",
                "on",
            )

        # 账号状态缓存秒数（第 29 轮）。同样走环境变量：
        # 「这台机器要不要为了更短的生效窗口多花一点查询」是部署决策，
        # 不该逼着每台机器去改仓库里的 config.yaml。
        # 非法值不在这里拦——`account_state_ttl()` 会退回默认值并打 warning，
        # 那样「配错了」会留下痕迹，而在这里静默忽略不会。
        ttl_raw = os.getenv("AF_AUTH_ACCOUNT_STATE_TTL_SECONDS")
        if ttl_raw is not None:
            self._config.setdefault("auth", {})["account_state_ttl_seconds"] = ttl_raw

        # 图形验证码（第 144 轮）。开关与有效期都是部署决策：
        # 内网演示可以关掉，暴露到公网的实例应当开着。
        #
        # **空字符串按「没设置」处理**，与 AF_AUTH_ENABLED 不同：.env.example
        # 里把值留空是常见写法，而在 AF_AUTH_ENABLED 的语义下「留空」会被读成
        # 关闭——那是总开关，写错至少看得见；验证码留空若被读成关闭，
        # 登录页照常显示验证码栏，后端却不再校验，肉眼完全看不出来。
        captcha_flag = (os.getenv("AF_CAPTCHA_ENABLED") or "").strip().lower()
        if captcha_flag:
            self._config.setdefault("auth", {}).setdefault("captcha", {})["enabled"] = captcha_flag in (
                "1",
                "true",
                "yes",
                "on",
            )
        captcha_ttl = (os.getenv("AF_CAPTCHA_TTL_SECONDS") or "").strip()
        if captcha_ttl:
            self._config.setdefault("auth", {}).setdefault("captcha", {})["ttl_seconds"] = captcha_ttl

        # 入库队列模式（第 149 轮）：inline / worker 是部署决策——
        # 单机演示用 inline 最省事，容器多副本必须设 worker。
        # 空字符串按「没设置」处理，非法值留给 ingest_queue 退回 inline 并告警。
        ingest_mode = (os.getenv("AF_INGEST_MODE") or "").strip()
        if ingest_mode:
            self._config.setdefault("ingest", {})["mode"] = ingest_mode

    def get(self, key: str, default: Any = None) -> Any:
        """获取配置值。

        支持点号分隔的嵌套键，例如：llm.model

        Args:
            key: 配置键
            default: 默认值

        Returns:
            配置值
        """
        ConfigFactory._ensure_loaded()

        keys = key.split(".")
        value = self._config

        for k in keys:
            if isinstance(value, dict):
                value = value.get(k)
            else:
                return default

        return value if value is not None else default

    def get_section(self, section: str) -> dict[str, Any]:
        """获取配置段。

        Args:
            section: 配置段名称

        Returns:
            配置段字典
        """
        ConfigFactory._ensure_loaded()
        return self._config.get(section, {})

    def set(self, key: str, value: Any) -> None:
        """设置配置值。

        Args:
            key: 配置键（支持点号分隔）
            value: 配置值

        **必须先 ``_ensure_loaded()``**（第 30 轮）。修之前这里少这一步，
        于是「第一次读之前先 set」的写法会**被静默丢弃**：
        ``set`` 往空的 ``_config`` 里写，紧接着第一次 ``get`` 触发惰性加载，
        整个 ``_config`` 被文件内容覆盖 —— 刚写进去的值不见了，
        而且没有任何报错。

        实测症状：``tests/test_config.py::test_get_nested_key``
        在「单独跑这个文件」时失败（``set("llm.model","qwen")`` 后读回
        ``"qwen-turbo"``），而在整套跑时通过 —— 因为整套跑时有更早的用例
        已经把配置加载好了。**「单独跑红、整套跑绿」本身就是这个缺陷的味道。**

        第 118 轮前的调用方（``QAService`` 的「更新多智能体配置」，已随 W27 删除）
        先 ``set`` 四个键再 ``get_section`` —— 若此前没有任何代码读过配置，
        这四个设置会全部丢失，接口返回的还是文件里的旧值；这条陷阱对任何
        「先写后读」的进程内改配置仍然成立。
        """
        ConfigFactory._ensure_loaded()

        keys = key.split(".")
        config = self._config

        for k in keys[:-1]:
            config = config.setdefault(k, {})

        config[keys[-1]] = value

    def to_dict(self) -> dict[str, Any]:
        """导出为字典。"""
        ConfigFactory._ensure_loaded()
        return self._config.copy()

    def reload(self) -> None:
        """重新加载配置文件。"""
        ConfigFactory.load(str(self._config_path or _DEFAULT_CONFIG_PATH))


# 便捷函数
def get_config(key: str, default: Any = None) -> Any:
    """获取配置值的便捷函数。"""
    return ConfigFactory().get(key, default)


def get_config_section(section: str) -> dict[str, Any]:
    """获取配置段的便捷函数。"""
    return ConfigFactory().get_section(section)
