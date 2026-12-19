"""数据库工厂模块。

提供统一的数据库管理功能：
- 数据库连接管理
- ORM会话管理
- 数据库初始化
"""

from contextlib import contextmanager
from pathlib import Path
import re
from typing import Optional

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from .config import get_config
from .logger import get_logger

logger = get_logger(__name__)

#: 项目根目录。**数据库默认路径按它解析，不按当前工作目录**（见
#: :func:`resolve_database_url`）。
_ROOT = Path(__file__).resolve().parents[2]

#: 默认数据库文件名。这个值不是随手选的（第 31 轮取证）：仓库里
#: ``data/aihub.db`` 是**实际存在且在用的**那一个（1.39 MB，当天仍在写），
#: 而 :mod:`app.core.database` 里原先写的 ``data/app.db`` **从来不存在**。
#: 把默认值统一到「已经在用的那个」＝不改行为；反过来会指向一个空库。
_DEFAULT_DB_FILENAME = "aihub.db"

# SQLAlchemy Base
Base = declarative_base()


#: 相对 sqlite 路径的锚点（见 :func:`anchor_relative_sqlite`）。
_SQLITE_PREFIX = "sqlite:///"

#: Windows 盘符开头的路径，例如 ``C:/data/x.db``。
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")


def anchor_relative_sqlite(url: str) -> str:
    """把**相对的** sqlite 路径锚定到项目根目录，并留一条 warning。

    **为什么必须做（第 31 轮实测）**：本仓库的 ``.env`` 里就写着

        DATABASE_URL=sqlite:///data/aihub.db

    —— 一个相对路径。相对路径的含义是「**相对于当前工作目录**」，
    SQLAlchemy 建连接时按 cwd 解释它。于是同一个仓库、同一份配置：

    - 在仓库根启动 → ``<仓库根>/data/aihub.db``（**数据在这里**）
    - ``cd app && python main.py`` → ``app/data/aihub.db``（**另一个空库**）

    症状是「登录不上 / 数据没了」，与真实原因（站在哪个目录）相距很远。
    **cwd 不是一个稳定的身份**，把库的位置交给它，等于让「数据在哪儿」
    取决于运维当时在哪个目录敲的命令。

    只动相对路径；下面三种原样返回：

    - 非 sqlite（``postgresql://…`` 等）
    - ``sqlite://``（内存库）
    - 绝对路径：``sqlite:////abs/path``（POSIX）或 ``sqlite:///C:/x.db``（Windows）

    留痕而不是静默：调用方能在启动日志里看到「你配的是相对的，
    我把它锚到项目根了」。
    """
    if not url.startswith(_SQLITE_PREFIX):
        return url

    rest = url[len(_SQLITE_PREFIX):]
    if not rest or rest.startswith("/") or _WINDOWS_DRIVE_RE.match(rest):
        return url

    anchored = "{}:///{}".format("sqlite", (_ROOT / rest).as_posix())
    logger.warning(
        "数据库 URL 是相对路径（%s）—— 已锚定到项目根目录：%s。"
        "相对路径按「当前工作目录」解释，从别的目录启动会连到另一个库"
        "（表现为「数据不见了」）。建议直接写成绝对路径。",
        url,
        anchored,
    )
    return anchored


def resolve_database_url() -> str:
    """解析数据库连接串。**这是唯一的解析实现**（第 31 轮）。

    优先级（高 → 低）：

    1. 环境变量 ``DATABASE_URL``（部署侧覆盖，最高）
    2. ``config.yaml`` 的 ``database.url``（非空字符串时）
    3. 默认值 ``sqlite:///<项目根>/data/aihub.db``

    两条必须守住的约定：

    **一、锚定项目根目录，不用当前工作目录。**
    原先 ``app/main.py`` 写的是 ``Path("data")``，于是「从 ``app/`` 目录启动」
    会得到 ``app/data/aihub.db`` —— 第二个空库，而 ``make init-db``
    （在仓库根跑）建出来的默认管理员在里面看不见。症状是「登录不上」，
    与真实原因（路径不对）相距很远。
    另外，**即使调用方自己配了个相对路径，也会被
    :func:`anchor_relative_sqlite` 锚到项目根**（``.env`` 里就是这种情况）。

    **二、同一个语义只有这一处实现。**
    修之前有三处声明，而三个默认值里**有两个不一样**：

    ==========================  ==============================
    位置                        默认值
    ==========================  ==============================
    ``app/main.py``             ``data/aihub.db``（cwd 相对）
    ``app/core/database.py``    ``data/app.db``（**该文件不存在**）
    ``config/config.yaml``      ``data/aihub.db``（cwd 相对）
    ==========================  ==============================

    现在三处都走本函数。守卫见
    ``tests/test_config_sources_are_singular.py``。

    Returns:
        可直接交给 :meth:`DatabaseFactory.initialize` 的连接串。
    """
    import os

    env_url = (os.getenv("DATABASE_URL") or "").strip()
    if env_url:
        return anchor_relative_sqlite(env_url)

    cfg_url = str(get_config("database.url", "") or "").strip()
    if cfg_url:
        return anchor_relative_sqlite(cfg_url)

    return "{}:///{}".format("sqlite", (_ROOT / "data" / _DEFAULT_DB_FILENAME).as_posix())


#: SQLite 写锁等待上限（毫秒）。默认 5 秒会让并发写直接抛
#: ``database is locked``；取证时（H3）压到 16 并发还没到写瓶颈，
#: 但任何一次长写事务都会把并发的写请求打成 500。
SQLITE_BUSY_TIMEOUT_MS = 30000


def is_file_sqlite(database_url: str) -> bool:
    """是不是**文件型** SQLite（内存库不支持 WAL，PRAGMA 也没意义）。"""
    if not database_url.startswith("sqlite"):
        return False
    try:
        from sqlalchemy.engine import make_url

        database = make_url(database_url).database
    except Exception:  # noqa: BLE001 - 解析不了就按非文件库处理（不设 PRAGMA，不影响功能）
        return False
    return bool(database) and database != ":memory:"


def set_sqlite_pragmas(dbapi_connection, connection_record=None) -> None:
    """连接建立时统一设置的 SQLite PRAGMA。

    - ``journal_mode=WAL``：读不挡写、写不挡读。默认的 rollback journal 下，
      一个写事务会把所有读也锁住 —— 多线程处理器下就是「页面转圈」。
    - ``busy_timeout``：拿不到写锁时**等**而不是立刻 500。
    - ``synchronous=NORMAL``：WAL 下的推荐值（崩溃最多丢最后一个事务，
      不会损坏库），避免每次提交都 fsync。

    第 122 轮：把同步处理器放进线程池之后，数据库第一次真的会**并发访问**，
    这三条从「可选优化」变成「不设就会出错」。
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    finally:
        cursor.close()


def apply_sqlite_pragmas(engine: Engine, database_url: str) -> Engine:
    """给**任何**为文件 SQLite 新建的引擎装上同一套 PRAGMA（第 124 轮）。

    PRAGMA 清单只有 ``set_sqlite_pragmas`` 一份；这里只负责"把它挂到引擎上"。
    Alembic 的迁移引擎、脚本里临时建的引擎都不会自动带上 ——
    实测多副本同时迁移时库用的是 rollback journal（目录里长的是 ``-journal``
    而不是 ``-wal``），一个写事务把所有读锁住，而且默认只等 5 秒就报 ``SQLITE_BUSY``。
    """
    if is_file_sqlite(database_url):
        from sqlalchemy import event

        event.listen(engine, "connect", set_sqlite_pragmas)
    return engine


def sync_missing_columns(engine: Engine) -> list[str]:
    """为已存在的表补充模型里新增的列，返回 ``表.列`` 清单。

    ``create_all`` 只创建**不存在**的表，不会修改已有表结构。给模型加字段后，
    老库不会自动获得该列，运行时表现为 ``no such column``——这类问题只在
    升级部署时暴露，本地新库测不出来。

    SQLite / MySQL 均支持 ADD COLUMN；仅覆盖「新增可空列」这一常见场景，
    复杂变更走 Alembic 迁移（``app/core/migrations.py``）。
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    added: list[str] = []
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing:
                continue
            have = {col["name"] for col in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in have:
                    continue
                col_type = column.type.compile(engine.dialect)
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}"))
                added.append(f"{table.name}.{column.name}")
    return added


class DatabaseFactory:
    """数据库工厂类。

    使用示例：
        # 初始化数据库（不传参数时走 resolve_database_url()）
        DatabaseFactory.initialize()

        # 或者显式指定
        DatabaseFactory.initialize("sqlite:///data/aihub.db")

        # 获取会话
        with DatabaseFactory.get_session() as session:
            session.add(user)
            session.commit()
    """

    _engine: Optional[Engine] = None
    _session_factory: Optional[sessionmaker] = None
    _initialized: bool = False

    @classmethod
    def initialize(
        cls,
        database_url: Optional[str] = None,
        echo: bool = False,
        pool_size: int = 5,
        max_overflow: int = 10,
    ) -> None:
        """初始化数据库连接。

        Args:
            database_url: 数据库连接URL，例如 sqlite:///data/aihub.db。
                **留空（``None``）时走** :func:`resolve_database_url`
                （环境变量 > ``config.yaml`` 的 ``database.url`` > 默认值）。
            echo: 是否打印SQL语句
            pool_size: 连接池大小（**文件型 SQLite 同样生效**，见下）
            max_overflow: 连接池溢出大小
        """
        if cls._initialized:
            return

        # 从配置获取数据库URL。**走唯一的解析实现**（第 31 轮）：
        # 修之前这里写的是 ``get_config("database.url", "sqlite:///data/app.db")``，
        # 而**没有任何配置文件写过这个键**（幽灵键：代码读、没人写），
        # 于是永远退回那个从来不存在的 ``data/app.db``。
        if database_url is None:
            database_url = resolve_database_url()

        # 创建引擎
        if database_url.startswith("sqlite"):
            # SQLite 的连接池参数**不能丢**（第 122 轮）：``initialize(pool_size=…)``
            # 原先只作用于非 SQLite 分支，写在 SQLite 部署上等于没写。
            # 文件库在 SQLAlchemy 2.x 下默认是 QueuePool(5+10)；WAL 打开之后
            # 读不互斥，池子上限才是真正的并发上限。
            if is_file_sqlite(database_url):
                cls._engine = create_engine(
                    database_url,
                    echo=echo,
                    connect_args={"check_same_thread": False},
                    pool_size=pool_size,
                    max_overflow=max_overflow,
                )
                from sqlalchemy import event

                event.listen(cls._engine, "connect", set_sqlite_pragmas)
            else:
                cls._engine = create_engine(
                    database_url,
                    echo=echo,
                    connect_args={"check_same_thread": False},
                )
        else:
            cls._engine = create_engine(
                database_url,
                echo=echo,
                pool_size=pool_size,
                max_overflow=max_overflow,
            )

        # 创建会话工厂
        cls._session_factory = sessionmaker(
            bind=cls._engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )

        cls._initialized = True
        logger.info(f"数据库初始化完成: {database_url}")

    @classmethod
    def create_tables(cls) -> None:
        """创建所有表，并为已有表补齐新增列。"""
        if cls._engine is None:
            raise RuntimeError("数据库未初始化，请先调用 initialize()")

        Base.metadata.create_all(cls._engine)
        cls._sync_missing_columns()
        cls.migrate_index_question_links()
        logger.info("数据库表创建完成")

    @classmethod
    def migrate_index_question_links(cls) -> None:
        """把索引问题的单绑定字段迁移成 links 记录。

        早期版本在索引问题表上直接存 document_id / chunk_index，只能绑一个段落。
        改成多对多后，老数据要转过来——否则那些绑定会「消失」。

        **幂等**：只为「已有单绑定但还没有对应 link」的记录建 link，
        重复执行不会产生重复行。
        """
        try:
            from sqlalchemy import text

            with cls._engine.connect() as conn:
                # 表还不存在（老库首次升级时 links 刚建好，这里通常已存在）
                rows = conn.execute(
                    text(
                        "SELECT q.id, q.document_id, q.chunk_index, d.knowledge_base_id "
                        "FROM kb_index_questions q "
                        "LEFT JOIN documents d ON d.id = q.document_id "
                        "WHERE q.document_id IS NOT NULL"
                    )
                ).fetchall()
                if not rows:
                    return

                migrated = 0
                for qid, doc_id, chunk_index, kb_id in rows:
                    exists = conn.execute(
                        text(
                            "SELECT 1 FROM kb_index_question_links "
                            "WHERE question_id = :q AND document_id = :d "
                            "AND IFNULL(chunk_index, -1) = IFNULL(:c, -1)"
                        ),
                        {"q": qid, "d": doc_id, "c": chunk_index},
                    ).fetchone()
                    if exists:
                        continue
                    conn.execute(
                        text(
                            "INSERT INTO kb_index_question_links "
                            "(question_id, document_id, chunk_index, knowledge_base_id) "
                            "VALUES (:q, :d, :c, :k)"
                        ),
                        {"q": qid, "d": doc_id, "c": chunk_index, "k": kb_id},
                    )
                    migrated += 1
                conn.commit()
                if migrated:
                    logger.info(f"索引问题绑定迁移完成：{migrated} 条")
        except Exception as exc:  # noqa: BLE001
            # 迁移失败不该阻断启动——最坏情况是链接表为空，
            # 旧字段仍在，功能降级但不崩
            logger.warning(f"索引问题绑定迁移跳过: {exc}")

    @classmethod
    def _sync_missing_columns(cls) -> None:
        """为已存在的表补齐新增列（兼容路径，见 :func:`sync_missing_columns`）。"""
        try:
            added = sync_missing_columns(cls._engine)
            if added:
                logger.info(f"已为既有表补充缺失列: {', '.join(added)}")
        except Exception as exc:  # noqa: BLE001
            # 列同步失败不应阻断启动
            logger.warning(f"补充缺失列失败（不影响启动）: {exc}")

    @classmethod
    def get_session(cls) -> Session:
        """获取数据库会话。

        Returns:
            SQLAlchemy Session实例
        """
        if cls._session_factory is None:
            raise RuntimeError("数据库未初始化，请先调用 initialize()")

        return cls._session_factory()

    @classmethod
    @contextmanager
    def session_scope(cls):
        """会话上下文管理器。

        自动处理提交和回滚。

        使用示例：
            with DatabaseFactory.session_scope() as session:
                session.add(user)
                # 自动提交
        """
        session = cls.get_session()
        try:
            yield session
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error(f"数据库操作失败: {e}")
            raise
        finally:
            session.close()

    @classmethod
    def get_engine(cls) -> Engine:
        """获取数据库引擎。"""
        if cls._engine is None:
            raise RuntimeError("数据库未初始化，请先调用 initialize()")
        return cls._engine

    @classmethod
    def close(cls) -> None:
        """关闭数据库连接。"""
        if cls._engine:
            cls._engine.dispose()
            cls._engine = None
            cls._session_factory = None
            cls._initialized = False
            logger.info("数据库连接已关闭")


# 便捷函数
def init_database(database_url: Optional[str] = None) -> None:
    """初始化数据库的便捷函数。"""
    DatabaseFactory.initialize(database_url)
