"""数据库初始化脚本。

使用方法：
    python scripts/init_db.py
"""

import sys
from pathlib import Path

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core import LoggerFactory, DatabaseFactory
from app.core.database import resolve_database_url
from app.core.migrations import upgrade_database

# 初始化日志
LoggerFactory.initialize(log_level="INFO")
logger = LoggerFactory.get_logger(__name__)


def init_database():
    """初始化数据库。"""
    # **数据库 URL 走唯一的解析实现**（第 31 轮）。
    # 修之前这里是 ``ConfigFactory.load("config/config.yaml")``，两个毛病：
    #   1. 路径是 **cwd 相对**的 —— 从别处跑会静默退回 ``data/app.db``
    #      （一个应用从来不用的库），而 init-db 看起来「成功」了；
    #   2. ``ConfigFactory.load()`` 会**替换全局配置**（``_config``），
    #      于是这个脚本顺带把进程内的其它配置项一起换成了那份小文件的内容。
    database_url = resolve_database_url()

    # 确保data目录存在
    data_dir = Path("data")
    data_dir.mkdir(parents=True, exist_ok=True)

    # 初始化数据库
    DatabaseFactory.initialize(database_url)

    # 建表/升级走 Alembic（与 app 启动同一条路径）
    upgrade_database(database_url)
    DatabaseFactory.migrate_index_question_links()

    logger.info("数据库初始化完成")

    # 管理员创建复用启动路径的唯一实现（口令生成 / 强制改密都在那里）。
    # 这里原有一份复制品：只建 User 不设 hashed_password，新库上必然
    # IntegrityError——「初始化完成」其实没建出可用账号。
    from app.services.bootstrap import ensure_default_admin

    ensure_default_admin()


if __name__ == "__main__":
    init_database()
    print("数据库初始化完成！")
