"""数据库迁移入口（Alembic）。

用法：
    python scripts/db_migrate.py upgrade              # 升级到 head（自动接管旧库）
    python scripts/db_migrate.py upgrade 0001_initial # 升到指定 revision
    python scripts/db_migrate.py downgrade            # 回滚上一版
    python scripts/db_migrate.py downgrade base       # 回滚到空库
    python scripts/db_migrate.py current              # 当前 revision
    python scripts/db_migrate.py head                 # 脚本 head

数据库 URL 走唯一解析器（环境变量 DATABASE_URL > config.yaml > 默认值）；
也可用 ``--url`` 显式指定，便于对临时库做演练。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.migrations import (  # noqa: E402
    MigrationError,
    current_revision,
    downgrade_database,
    head_revision,
    upgrade_database,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AIHUB 数据库迁移（Alembic）")
    parser.add_argument(
        "command",
        choices=("upgrade", "downgrade", "current", "head"),
        help="要执行的迁移动作",
    )
    parser.add_argument(
        "revision",
        nargs="?",
        default=None,
        help="目标 revision（upgrade 默认 head，downgrade 默认 -1）",
    )
    parser.add_argument("--url", default=None, help="显式数据库 URL（默认走 resolve_database_url）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        if args.command == "upgrade":
            upgrade_database(args.url, args.revision or "head")
            print(f"已升级到 {current_revision(args.url)}")
        elif args.command == "downgrade":
            downgrade_database(args.revision or "-1", args.url)
            current = current_revision(args.url)
            print(f"已回滚到 {current or 'base（无 revision）'}")
        elif args.command == "current":
            current = current_revision(args.url)
            print(current or "未纳管（数据库里没有 alembic_version）")
        else:
            print(head_revision())
    except MigrationError as exc:
        print(f"迁移失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
