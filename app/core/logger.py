"""日志工厂模块。

提供统一的日志管理功能：
- 结构化日志（JSON格式）
- 分级日志（DEBUG/INFO/WARNING/ERROR）
- 日志轮转（按大小/时间）
- 多输出（控制台、文件）
- 请求追踪ID

**第 30 轮：``initialize()`` 从来没被应用调用过 —— 全站 108 条 INFO 全是空转。**

取证（真实服务 + 真端口，不是推理）：

    root handlers before: []          ← 一个 handler 都没有
    LoggerFactory._initialized: False ← 从来没人调过 initialize()
    probe logger effective level: 30  ← WARNING（因为没 handler，
                                         Python 退回 logging.lastResort）
    logger.info("...")  → 输出里没有这一行
    logger.warning("...") → 输出里有这一行

后果是**只看得见坏消息，看不见好消息**：``logger.warning`` / ``logger.error``
会经由 ``logging.lastResort``（WARNING 级）打到 stderr，而 ``logger.info``
被静默丢弃。全仓 ``logger.info`` 共 108 处、``logger.warning`` 87 处 ——
也就是说**应用 55% 的日志语句一个字都不会出现**。

最刺眼的一处：``app/middleware/auth.py`` 里
``logger.info("鉴权中间件已启用，JWT 密钥来源: %s", source)``。
把鉴权打开的运维**看不到这条确认**，只有关着的时候那条 warning 看得见 ——
于是「我到底开没开」只能靠猜，或者去调一个接口。

**为什么以前没被发现**：症状是「少了几行日志」，没有任何报错、没有任何异常，
而验收脚本看的是接口返回和界面，不看日志。这正是本项目反复吃亏的那一类
**静默失败**：不是做错了，是做了但没人知道它没生效。

## 本次接线的三条约束（都是踩过的坑）

1. **级别只设在「本应用的 logger」上，不动 root。**
   把 root 设成 INFO 会把 httpx（每个请求一行）、sqlalchemy.engine
   （每条 SQL 一行）、chromadb 的 INFO 一起放出来，日志量涨一个量级，
   而真正想看的应用日志被埋掉。本应用所有 logger 都经由 ``get_logger()``
   产生，所以「在 ``get_logger`` 里按当前配置设级别」就足够覆盖全部。
   第三方库保持它们自己的级别（默认继承 root 的 WARNING）。

2. **绝不 ``root_logger.handlers.clear()``。** 我们只摘掉**上次自己装的**
   （打了 ``_af_managed`` 标记）。别人的 handler 住在同一个 root 上：
   pytest 的 caplog 就是往 root 挂 handler 来抓日志的，
   清一次会让 ``caplog.text`` 变成空字符串 —— 那是把测试工具打瞎，
   而不是「配置日志」。

3. **格式串非法要降级留痕。** 级别与格式来自 ``config.yaml``，
   运维写错一个 ``%`` 就可能让 ``logging.Formatter`` 抛异常。
   直接抛等于「配置写错 → 应用起不来」，比日志难看严重得多；
   静默用默认值又违反「降级必须留痕」。所以：捕获 → 用默认值 → 打一条 warning。
"""

import json
import logging
import logging.handlers
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

# 默认格式。``config.yaml`` 的 ``logging.format`` / ``logging.date_format``
# 若不写就用这两个 —— 它们与配置文件里的值保持一致，改一处即可。
_DEFAULT_FMT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_DEFAULT_DATEFMT = "%Y-%m-%d %H:%M:%S"

# 我们自己装的 handler 上的标记。**只摘自己装的**，别人的一律不动。
_AF_MANAGED = "_af_managed"

# 项目根目录。**日志目录不能依赖当前工作目录** —— 与 ``config.py`` 里
# 「默认配置文件按项目根解析」是同一个坑：从别的目录启动，
# ``Path("logs")`` 会在那个目录里新建一个 ``logs/``，
# 于是「日志去哪了」变成一个要看启动方式才知道的问题。
_ROOT = Path(__file__).resolve().parents[2]


class SharedFileRotatingHandler(logging.handlers.RotatingFileHandler):
    """多副本共用一个日志目录时，轮转失败**不能拖垮日志本身**。

    取证（第 124 轮，两个副本同机跑同一个 ``logs/``）：
    ``app.log`` 到达 10 MB 时两个进程都想把它改名成 ``app.log.1``，
    而对方还握着句柄 —— Windows 直接 ``PermissionError: [WinError 32]``，
    并且**每一条日志**都会重试一次轮转、抛一次错误回溯到 stderr。
    实测 300 请求 ×2 副本产生 1.7 MB 噪声，合并吞吐从单副本的 174 rps
    掉到 117 rps（**0.67×，加副本反而变慢**）。

    这里不猜谁该让路：谁撞上了就改用**自己进程独占**的文件名
    ``app.<pid>.log``（同一目录），继续正常轮转 —— 自己的文件没人抢。
    单副本部署永远走不到这条分支，文件名与运维习惯（``tail -f logs/app.log``）不变。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._af_private = False

    def doRollover(self):  # noqa: D102 - 覆盖标准库
        try:
            super().doRollover()
        except OSError as exc:
            if not self._switch_to_private_file(exc):
                # 换私有文件名也失败（目录只读之类）—— 不能抛出：
                # 日志处理器报错会让调用方的业务代码看到无关的栈。
                return

    def _switch_to_private_file(self, exc: OSError) -> bool:
        """改用本进程独占的文件名。返回是否换成功。"""
        if self._af_private:
            return False
        original = Path(self.baseFilename)
        private = original.with_name(f"{original.stem}.{os.getpid()}{original.suffix}")
        if self.stream:
            try:
                self.stream.close()
            except OSError:
                pass
            self.stream = None
        self.baseFilename = str(private)
        self._af_private = True
        try:
            self.stream = self._open()
        except OSError:
            self.stream = None
            return False
        sys.stderr.write(f"[af-logger] {original.name} 轮转被其他进程占用（{exc}），改用 {private.name}\n")
        return True


class StructuredFormatter(logging.Formatter):
    """结构化日志格式化器（JSON格式）。"""

    def format(self, record: logging.LogRecord) -> str:
        """将日志记录格式化为JSON。"""
        log_data = {
            "timestamp": datetime.fromtimestamp(record.created).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }

        # 添加请求追踪ID（如果存在）
        if hasattr(record, "request_id"):
            log_data["request_id"] = record.request_id

        # 添加异常信息
        if record.exc_info and record.exc_info[1]:
            log_data["exception"] = {
                "type": record.exc_info[0].__name__,
                "message": str(record.exc_info[1]),
                "traceback": self.formatException(record.exc_info),
            }

        # 添加额外字段
        if hasattr(record, "extra_data"):
            log_data["extra"] = record.extra_data

        return json.dumps(log_data, ensure_ascii=False)


class LoggerFactory:
    """日志工厂类。

    使用示例：
        # 获取logger
        logger = LoggerFactory.get_logger("my_module")

        # 使用request_id记录日志
        logger.info("处理请求", extra={"request_id": "req-123"})

        # 记录异常
        try:
            1 / 0
        except Exception as e:
            logger.error("发生错误", exc_info=True)
    """

    _loggers: dict[str, logging.Logger] = {}
    _initialized: bool = False
    _log_dir: Path = Path("logs")
    _log_level: str = "INFO"
    # 应用自己的日志级别。``None`` 表示「还没 initialize」——
    # 此时新建的 logger 保持 NOTSET，行为与接线之前完全一致（继承 root 的
    # WARNING）。**这一点是刻意的**：测试与脚本不调 initialize，
    # 它们看到的日志行为不该因为本次改动而变。
    _app_level: Optional[int] = None
    # initialize 之前攒下的告警（配置读不出来、格式串非法……）。
    # 那时 handler 还没装好，直接打会丢掉，所以攒着，装好之后统一打。
    _pending_warnings: list[str] = []

    @classmethod
    def initialize(
        cls,
        log_dir: str = "logs",
        log_level: str = "INFO",
        enable_console: bool = True,
        enable_file: bool = True,
        enable_json: bool = False,
        max_bytes: int = 10 * 1024 * 1024,  # 10MB
        backup_count: int = 5,
        fmt: Optional[str] = None,
        datefmt: Optional[str] = None,
    ) -> None:
        """初始化日志工厂。

        Args:
            log_dir: 日志文件目录
            log_level: 日志级别（**作用在本应用的 logger 上，不改 root**）
            enable_console: 是否输出到控制台
            enable_file: 是否输出到文件
            enable_json: 是否使用JSON格式
            max_bytes: 单个日志文件最大大小
            backup_count: 保留的备份文件数量
            fmt: 文本格式串（来自 ``logging.format``），非法则退回默认值并留痕
            datefmt: 时间格式串（来自 ``logging.date_format``）
        """
        if cls._initialized:
            return

        cls._log_dir = Path(log_dir)
        if not cls._log_dir.is_absolute():
            # 相对路径按**项目根**解析，不按当前工作目录 ——
            # 否则 `python -m app.main` 与 `cd app && python main.py`
            # 会把日志写到两个不同的地方，而日志本来就是用来排查的。
            cls._log_dir = _ROOT / cls._log_dir
        cls._log_level = str(log_level).upper()
        level = getattr(logging, cls._log_level, None)
        if not isinstance(level, int):
            # 配错的级别不能静默退回：运维会以为「我设了 DEBUG」。
            bad_level, cls._log_level, level = cls._log_level, "INFO", logging.INFO
            cls._pending_warnings = [f"logging.level 不是合法级别（{bad_level!r}），按 INFO 处理"]
        cls._log_dir.mkdir(parents=True, exist_ok=True)

        root_logger = logging.getLogger()

        # **只摘自己上次装的**。root 上还住着别人的 handler
        # （pytest 的 caplog 就是往 root 挂 handler 来抓日志的），
        # clear() 会把它们一起清掉 —— 那是把测试工具打瞎，不是配置日志。
        for h in list(root_logger.handlers):
            if getattr(h, _AF_MANAGED, False):
                root_logger.removeHandler(h)

        formatter, format_warnings = cls._build_formatter(enable_json, fmt, datefmt)

        # 控制台处理器。级别留 NOTSET —— 该不该记由各 logger 自己的级别决定，
        # 这里再拦一道会让「按模块调级别」变得不可能。
        if enable_console:
            console_handler = logging.StreamHandler(sys.stdout)
            setattr(console_handler, _AF_MANAGED, True)
            console_handler.setFormatter(formatter)
            root_logger.addHandler(console_handler)

        # 文件处理器（按大小轮转）
        if enable_file:
            file_handler = SharedFileRotatingHandler(
                cls._log_dir / "app.log", maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
            )
            setattr(file_handler, _AF_MANAGED, True)
            file_handler.setFormatter(formatter)
            root_logger.addHandler(file_handler)

            # 错误日志单独文件
            error_handler = SharedFileRotatingHandler(
                cls._log_dir / "error.log", maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
            )
            setattr(error_handler, _AF_MANAGED, True)
            error_handler.setLevel(logging.ERROR)
            error_handler.setFormatter(formatter)
            root_logger.addHandler(error_handler)

        # **级别设在「已经由 get_logger 创建过的」每一个 logger 上。**
        # 模块顶层的 `logger = get_logger(__name__)` 在 import 期就执行了，
        # 那时 initialize 还没跑（它在 lifespan 里），所以必须补设一遍；
        # 之后再创建的由 get_logger 自己带上。
        cls._app_level = level
        for lg in cls._loggers.values():
            lg.setLevel(level)

        cls._initialized = True

        for msg in format_warnings + getattr(cls, "_pending_warnings", []):
            logging.getLogger(__name__).warning(msg)
        cls._pending_warnings = []

    @classmethod
    def _build_formatter(cls, enable_json: bool, fmt: Optional[str], datefmt: Optional[str]):
        """构造 formatter；格式串非法时退回默认值并**留下痕迹**。

        运维在 ``config.yaml`` 里写错一个 ``%`` 就让应用起不来，
        比日志难看严重得多；但静默用默认值又违反「降级必须留痕」。
        所以这里是「捕获 → 用默认值 → 记一条待输出的 warning」。

        **必须真的拿一条记录去 format 一遍**：``logging.Formatter`` 的
        构造函数只把字符串存下来，不校验 —— 写错 ``%(no_such_field)s``
        在构造时一声不吭，直到真正打日志时才在 ``format()`` 里抛
        ``ValueError``，而那是在请求处理路径上。所以校验点只能在这里。
        """
        warnings: list[str] = []
        if enable_json:
            return StructuredFormatter(), warnings
        use_fmt = fmt or _DEFAULT_FMT
        use_datefmt = datefmt or _DEFAULT_DATEFMT
        try:
            formatter = logging.Formatter(use_fmt, datefmt=use_datefmt)
            # 拿一条真实记录试一次 —— 这是唯一能暴露坏格式串的办法。
            probe = logging.LogRecord(
                name="probe", level=logging.INFO, pathname=__file__, lineno=0,
                msg="probe", args=(), exc_info=None,
            )
            formatter.format(probe)
            return formatter, warnings
        except Exception as e:
            warnings.append(
                f"logging.format / logging.date_format 非法（{type(e).__name__}: {e}），"
                f"已退回默认格式 {_DEFAULT_FMT!r}"
            )
            return logging.Formatter(_DEFAULT_FMT, datefmt=_DEFAULT_DATEFMT), warnings

    @classmethod
    def get_logger(cls, name: str) -> logging.Logger:
        """获取logger实例。

        Args:
            name: logger名称，通常使用模块名

        Returns:
            logging.Logger实例
        """
        if name not in cls._loggers:
            logger = logging.getLogger(name)
            # initialize 之后新建的 logger 也要带上应用级别，否则它会退回
            # 继承 root 的 WARNING —— 那样「有的模块 INFO 能看见、
            # 有的看不见」会变成一个看运气的现象。
            if cls._app_level is not None:
                logger.setLevel(cls._app_level)
            cls._loggers[name] = logger

        return cls._loggers[name]

    @classmethod
    def generate_request_id(cls) -> str:
        """生成请求追踪ID。"""
        return str(uuid.uuid4())[:8]

    @classmethod
    def initialize_from_config(cls, **overrides: Any) -> Dict[str, Any]:
        """按 ``config.yaml`` 的 ``logging`` 段初始化日志。

        **为什么读配置这件事写在 logger.py 里而不是 main.py 里**：
        除了应用启动，``scripts/init_db.py`` 这类脚本也需要同一套行为。
        放在这里，两处共用一份「键名 → 参数」的映射，不会分叉。

        **为什么是惰性 import + try/except**：日志模块是最后一道兜底。
        如果它因为「配置模块坏了」而 import 失败，那么连「配置坏了」这条
        消息都打不出来 —— 那就成了「为了记日志而记不成日志」。
        配置读不到时退回硬编码默认值，并且**把这件事记下来**。

        Args:
            **overrides: 透传给 :meth:`initialize`（测试用 tmp 目录、关掉文件
                输出时用；生产调用不传）。

        Returns:
            实际生效的参数（供启动日志与测试断言使用）。
        """
        section: Dict[str, Any] = {}
        try:
            from .config import get_config  # 惰性：避免 logger ←→ config 的导入环

            section = get_config("logging", {}) or {}
            if not isinstance(section, dict):
                cls._pending_warnings.append(
                    f"config.yaml 的 logging 段不是映射（{type(section).__name__}），已按默认值处理"
                )
                section = {}
        except Exception as e:  # pragma: no cover - 仅在配置模块本身坏掉时走到
            cls._pending_warnings.append(f"读取 logging 配置失败（{e}），已按默认值处理")
            section = {}

        level = str(section.get("level") or "INFO")
        fmt = section.get("format")
        datefmt = section.get("date_format")
        params = dict(log_level=level, fmt=fmt, datefmt=datefmt)
        #: 日志目录：``AF_LOG_DIR`` > ``logging.dir`` > 默认 ``logs``。
        #: 多副本同机部署需要各副本一份目录，否则它们会抢同一个轮转文件（见
        #: :class:`SharedFileRotatingHandler`）。相对路径仍按项目根解析。
        log_dir = os.environ.get("AF_LOG_DIR") or section.get("dir")
        if log_dir:
            params["log_dir"] = str(log_dir)
        params.update(overrides)
        cls.initialize(**params)
        return {"level": cls._log_level, "format": fmt or _DEFAULT_FMT,
                "date_format": datefmt or _DEFAULT_DATEFMT}

    @classmethod
    def reset(cls) -> None:
        """把工厂恢复成「从未初始化」——**仅供测试使用**。

        没有它的话，``_initialized`` 这个幂等标记会让第二个用例永远
        看不到 initialize 的效果，于是「配置真的生效了吗」根本没法测。
        摘掉的只有自己装的 handler，别人的一律不动。
        """
        root_logger = logging.getLogger()
        for h in list(root_logger.handlers):
            if getattr(h, _AF_MANAGED, False):
                root_logger.removeHandler(h)
                try:
                    h.close()
                except Exception:
                    pass
        cls._initialized = False
        cls._app_level = None
        cls._pending_warnings = []
        for lg in cls._loggers.values():
            lg.setLevel(logging.NOTSET)


# 便捷函数
def get_logger(name: str) -> logging.Logger:
    """获取logger的便捷函数。"""
    return LoggerFactory.get_logger(name)
