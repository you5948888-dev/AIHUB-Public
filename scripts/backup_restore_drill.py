#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""备份 / 恢复演练（H4）。

这件事为什么值得一个专门脚本：`cp data/aihub.db backup.db` 看起来像备份，
但它**不验证恢复**。等真出事时才会发现备份是空的、少表、或者根本没被恢复过。
本脚本把「备份 → 删除 → 恢复 → 逐表行数 + 关键表行哈希 → 起服务读核心列表」
串成一次演练，任何一步不对就返回非 0。

安全边界（默认**不碰**源库）：

* 把源库复制到临时演练目录，后续的删除/恢复都发生在副本上。脚本没有
  「直接删源库」的开关：恢复演练不该拿生产库当赌注。
* 备份目录默认 ``data/backups``（被 ``.gitignore`` 的 ``data/`` 覆盖）。
  备份落在仓库内却没被忽略时脚本直接失败 —— 备份里有用户数据，不能进版本库。
* 演练用口令在进程内随机生成，不打印；服务日志只写临时目录。

用法：
    python scripts/backup_restore_drill.py                 # 演练默认库（副本）
    python scripts/backup_restore_drill.py --db data/x.db  # 演练指定库（副本）
    python scripts/backup_restore_drill.py --skip-server    # 只验数据，不起服务

退出码：0 通过 / 1 失败 / 2 参数错误 / 4 没量成（服务未就绪等）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

#: 关键表：恢复后逐行取哈希。行数相同不代表内容相同（例如某行被换成空串）。
KEY_TABLES = ("users", "conversations", "messages", "agent_runs")

#: 恢复后要读的核心列表（名称, 路径）。只要求 200 且 `data` 是列表。
CORE_LISTS = (
    ("对话列表", "/api/conversations"),
    ("知识库列表", "/api/knowledge-base/bases"),
)


class DrillError(RuntimeError):
    """演练失败（数据不一致 / 恢复后服务不可用）。"""


class DrillEnvironmentError(RuntimeError):
    """没量成（参数不成立、服务起不来），不能与「数据坏了」同形。"""


def _utc_now_text() -> str:
    # SQLAlchemy 的 SQLite DateTime 按 "YYYY-MM-DD HH:MM:SS.ffffff" 解析。
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def resolve_sqlite_path(database_url: Optional[str] = None) -> Path:
    """把数据库 URL / 文件路径解析成 SQLite 文件路径；非 SQLite 明确报「不支持」。"""
    if database_url is None:
        from app.core.database import resolve_database_url

        database_url = resolve_database_url()
    if database_url.startswith("sqlite"):
        raw = database_url.split("sqlite:///", 1)[-1]
        path = Path(raw)
    elif "://" in database_url:
        raise DrillEnvironmentError(
            f"本演练只支持 SQLite（当前 {database_url.split(':', 1)[0]}）。"
            "Postgres 请用 pg_dump/pg_restore 走同一条验收链。"
        )
    else:
        path = Path(database_url)
    if not path.is_absolute():
        path = ROOT / path
    return path


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30)
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def backup_sqlite(source: Path, destination: Path) -> None:
    """用 SQLite 在线备份 API 复制数据库（比文件拷贝安全，含 WAL 状态）。"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    src = _connect(source)
    dst = _connect(destination)
    try:
        src.backup(dst)
    finally:
        # Windows 上不关闭句柄，后续 unlink 会报 WinError 32。
        dst.close()
        src.close()


def _table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' " "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def snapshot_database(path: Path) -> dict[str, Any]:
    """逐表行数 + 关键表逐行哈希（排序后哈希，和物理页顺序无关）。"""
    conn = _connect(path)
    try:
        tables = _table_names(conn)
        counts: dict[str, int] = {}
        for table in tables:
            counts[table] = int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])

        hashes: dict[str, str] = {}
        for table in KEY_TABLES:
            if table not in counts:
                continue
            rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
            normalized = sorted(json.dumps(row, ensure_ascii=False, default=str, sort_keys=True) for row in rows)
            digest = hashlib.sha256()
            for row in normalized:
                digest.update(row.encode("utf-8"))
                digest.update(b"\n")
            hashes[table] = digest.hexdigest()
        return {"tables": len(tables), "counts": counts, "hashes": hashes}
    finally:
        conn.close()


def compare_snapshots(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """纯函数：返回差异列表，空列表 = 恢复前后完全一致。"""
    problems: list[str] = []
    if before["tables"] != after["tables"]:
        problems.append(f"表数量不同：备份前 {before['tables']}，恢复后 {after['tables']}")
    before_counts = before["counts"]
    after_counts = after["counts"]
    for table in sorted(set(before_counts) | set(after_counts)):
        b = before_counts.get(table)
        a = after_counts.get(table)
        if a != b:
            problems.append(f"表 {table} 行数不同：备份前 {b}，恢复后 {a}")
    for table in sorted(set(before["hashes"]) | set(after["hashes"])):
        b = before["hashes"].get(table)
        a = after["hashes"].get(table)
        if a != b:
            problems.append(f"关键表 {table} 内容哈希不同（行数相同也可能被改过）")
    return problems


def seed_drill_data(path: Path, password: str) -> dict[str, Any]:
    """在演练库里放一条可验证的数据链：用户 → 对话 → 消息。

    用**直接 SQL**而不是 ORM：本脚本不应依赖应用的单例是否被初始化；
    但也正因为直接写库，必须用应用同一套口令哈希，否则恢复后登录不上。
    """
    from app.core.auth import PasswordHasher

    suffix = f"{os.getpid()}-{secrets.token_hex(3)}"
    username = f"drill_{suffix}"
    conversation_title = f"备份演练-{suffix}"
    message_content = f"恢复后应读到的消息-{suffix}"
    now = _utc_now_text()

    conn = _connect(path)
    try:
        cur = conn.execute(
            "INSERT INTO users (username, hashed_password, nickname, is_active, is_admin, "
            "must_change_password, created_at, updated_at) VALUES (?, ?, ?, 1, 1, 0, ?, ?)",
            (username, PasswordHasher.hash(password), "演练用户", now, now),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO conversations (user_id, title, is_active, created_at, updated_at) " "VALUES (?, ?, 1, ?, ?)",
            (user_id, conversation_title, now, now),
        )
        conversation_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, is_active, created_at) "
            "VALUES (?, 'user', ?, 1, ?)",
            (conversation_id, message_content, now),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "username": username,
        "conversation_id": conversation_id,
        "conversation_title": conversation_title,
        "message_content": message_content,
    }


def _inside_repo(path: Path) -> Optional[Path]:
    try:
        return path.resolve().relative_to(ROOT)
    except ValueError:
        return None


def assert_backup_is_not_tracked(path: Path) -> str:
    """备份必须在仓库外，或在仓库内但被 git 忽略。返回一句可读的理由。"""
    rel = _inside_repo(path)
    if rel is None:
        return "仓库外"
    try:
        proc = subprocess.run(
            ["git", "check-ignore", "--quiet", rel.as_posix()],
            cwd=str(ROOT),
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DrillEnvironmentError(f"无法执行 git check-ignore（{exc}）") from exc
    if proc.returncode != 0:
        raise DrillError(f"备份落在仓库内且未被忽略：{rel.as_posix()}（备份可能被提交）")
    return f"仓库内但已忽略：{rel.as_posix()}"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _get_json(url: str, token: Optional[str] = None, timeout: float = 10.0) -> tuple[int, Any]:
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(body)
        except json.JSONDecodeError:
            detail = body[:200]
        return exc.code, detail


def _post_json(url: str, payload: dict, timeout: float = 10.0) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            detail = json.loads(body)
        except json.JSONDecodeError:
            detail = body[:200]
        return exc.code, detail


def verify_restored_service(
    db_path: Path,
    drill: dict[str, Any],
    password: str,
    port: int,
    timeout: float,
    log_path: Path,
) -> dict[str, Any]:
    """用恢复后的库起真服务：/health、/ready、登录、核心列表、消息内容。"""
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "PORT": str(port),
        "PYTHONUTF8": "1",
        "AF_AUTH_ENABLED": "true",
        # 第 144 轮：出厂默认开着验证码。本演练量的是「恢复后的库能不能用」，
        # 不是验证码；关掉它（显式声明，不靠默认值）—— 验证码有专门的
        # tests/test_login_captcha.py 与 verify_ui_auth.py 端到端覆盖。
        "AF_CAPTCHA_ENABLED": "false",
        # 随机密钥只在本次演练进程内使用，不打印、不落盘。
        "AF_JWT_SECRET": secrets.token_urlsafe(48),
        # 复用演练口令：避免启动逻辑把随机管理员口令打进日志。
        "AF_ADMIN_PASSWORD": password,
    }
    env.pop("PYTHONPATH", None)

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8", errors="replace") as log_file:
        process = subprocess.Popen(
            [sys.executable, "-m", "app.main"],
            cwd=str(ROOT),
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise DrillEnvironmentError(f"服务进程提前退出（rc={process.returncode}），日志：{log_path}")
                try:
                    status, _ = _get_json(f"{base}/health", timeout=2)
                    if status == 200:
                        break
                except (urllib.error.URLError, OSError):
                    pass
                time.sleep(0.5)
            else:
                raise DrillEnvironmentError(f"服务未在 {timeout:.0f}s 内就绪，日志：{log_path}")

            ready_status, ready_body = _get_json(f"{base}/ready")
            if ready_status != 200:
                raise DrillError(f"/ready 返回 {ready_status}：{ready_body}")

            login_status, login_body = _post_json(
                f"{base}/api/auth/login",
                {"username": drill["username"], "password": password},
            )
            if login_status != 200:
                raise DrillError(f"恢复后登录失败（HTTP {login_status}）：{login_body}")
            token = login_body["data"]["access_token"]

            lists: dict[str, int] = {}
            for label, path in CORE_LISTS:
                status, body = _get_json(f"{base}{path}", token=token)
                if status != 200:
                    raise DrillError(f"{label}（{path}）返回 {status}：{body}")
                data = (body or {}).get("data")
                if isinstance(data, list):
                    count = len(data)
                elif isinstance(data, dict) and isinstance(data.get("items"), list):
                    # 知识库列表的数据在 `data.items` 里（对话列表仍是 `data` 数组）。
                    count = len(data["items"])
                else:
                    raise DrillError(f"{label}（{path}）的 data 形状不认识：{type(data).__name__}")
                lists[label] = count

            status, body = _get_json(f"{base}/api/conversations/{drill['conversation_id']}/messages", token=token)
            if status != 200:
                raise DrillError(f"恢复后读消息失败（HTTP {status}）：{body}")
            messages = (body or {}).get("data")
            if not isinstance(messages, list):
                raise DrillError("消息接口的 data 不是列表")
            contents = {m.get("content") for m in messages if isinstance(m, dict)}
            if drill["message_content"] not in contents:
                raise DrillError("恢复后读不到演练消息（数据链断了）")

            return {
                "health": "ok",
                "ready": "ok",
                "login": "ok",
                "lists": lists,
                "messages": len(messages),
            }
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def run_drill(args: argparse.Namespace) -> dict[str, Any]:
    source = resolve_sqlite_path(args.db)
    if not source.exists():
        raise DrillEnvironmentError(f"源库不存在：{source}")
    if source.stat().st_size == 0:
        raise DrillEnvironmentError(f"源库是空文件：{source}")

    backup_dir = Path(args.backup_dir)
    if not backup_dir.is_absolute():
        backup_dir = ROOT / backup_dir

    work_root = Path(tempfile.mkdtemp(prefix="af-drill-")) if args.work_dir is None else Path(args.work_dir)
    work_root.mkdir(parents=True, exist_ok=True)

    password = secrets.token_urlsafe(18)
    drill_db = work_root / "drill.db"
    backup_file = backup_dir / f"drill-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    try:
        # 后续删除/恢复只发生在副本上，源库全程只读。
        backup_sqlite(source, drill_db)
        drill = seed_drill_data(drill_db, password)
        before = snapshot_database(drill_db)

        backup_sqlite(drill_db, backup_file)
        backup_guard = assert_backup_is_not_tracked(backup_file)
        backup_size = backup_file.stat().st_size

        # 删除演练库（连同 WAL/SHM），模拟「库没了」。
        for suffix in ("", "-wal", "-shm"):
            Path(str(drill_db) + suffix).unlink(missing_ok=True)
        if drill_db.exists():
            raise DrillError(f"删除演练库失败：{drill_db}")

        shutil.copy2(backup_file, drill_db)
        after = snapshot_database(drill_db)
        problems = compare_snapshots(before, after)
        if problems:
            raise DrillError("恢复校验失败：" + "；".join(problems))

        service: dict[str, Any] = {"skipped": True}
        if not args.skip_server:
            port = args.port or _free_port()
            service = verify_restored_service(
                drill_db,
                drill,
                password,
                port,
                args.timeout,
                work_root / "server.log",
            )

        return {
            "ok": True,
            "source": str(source),
            "backup": str(backup_file),
            "backup_size": backup_size,
            "backup_guard": backup_guard,
            "tables": after["tables"],
            "rows": sum(after["counts"].values()),
            "key_hashes": after["hashes"],
            "service": service,
            "work_dir": str(work_root),
        }
    finally:
        if not args.keep:
            shutil.rmtree(work_root, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AIHUB 备份 / 恢复演练")
    parser.add_argument("--db", default=None, help="SQLite 文件或 URL；默认走 resolve_database_url()")
    parser.add_argument(
        "--backup-dir",
        default="data/backups",
        help="备份目录（默认 data/backups；必须被 git 忽略或在仓库外）",
    )
    parser.add_argument("--port", type=int, default=None, help="恢复后服务端口（默认随机空闲端口）")
    parser.add_argument("--timeout", type=float, default=90, help="等服务就绪的秒数")
    parser.add_argument("--skip-server", action="store_true", help="只验数据，不启动服务")
    parser.add_argument("--work-dir", default=None, help="演练临时目录（默认系统临时目录）")
    parser.add_argument("--keep", action="store_true", help="保留演练目录与服务日志")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_drill(args)
    except DrillEnvironmentError as exc:
        print(f"没量成：{exc}", file=sys.stderr)
        return 4
    except (DrillError, OSError, sqlite3.Error) as exc:
        print(f"演练失败：{exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        service = result["service"]
        service_text = (
            "跳过"
            if service.get("skipped")
            else (f"/health=ok /ready=ok 登录=ok 列表={service['lists']} 消息={service['messages']}")
        )
        print(
            "备份恢复演练通过："
            f"{result['tables']} 张表 / {result['rows']} 行；"
            f"备份 {result['backup_size']} 字节（{result['backup_guard']}）；"
            f"服务 {service_text}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
