"""备份 / 恢复演练的守卫（H4）。

这组用例守的是「备份真的能恢复」，而不是「脚本跑完了」：

1. 恢复前后逐表行数与关键表行哈希必须一致（行数相同但内容被改也必须抓到）；
2. 备份路径在仓库内且未被忽略时必须拒绝（备份含用户数据，不能进版本库）；
3. 真入口在临时库上跑完整链路：删除 → 恢复 → 起服务 → `/health`、`/ready`、
   登录、核心列表、消息内容；
4. 默认演练**不动源库**：源库在演练前后的快照必须一致。
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.migrations import upgrade_database  # noqa: E402
from scripts import backup_restore_drill as BR  # noqa: E402


def _url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def _subprocess_env() -> dict:
    return {**os.environ, "PYTHONUTF8": "1"}


def _make_db(path: Path) -> Path:
    upgrade_database(_url(path))
    return path


class TestSnapshotAndCompare:
    def test_restored_copy_is_byte_for_byte_equivalent(self, tmp_path):
        """备份 → 删除 → 恢复：行数、关键表哈希一致。"""
        db = _make_db(tmp_path / "source.db")
        conn = sqlite3.connect(db)
        try:
            conn.execute("INSERT INTO users (username, hashed_password, is_active, is_admin) VALUES ('u1', 'h', 1, 0)")
            conn.commit()
        finally:
            conn.close()
        before = BR.snapshot_database(db)

        backup = tmp_path / "backup.db"
        BR.backup_sqlite(db, backup)
        db.unlink()
        BR.backup_sqlite(backup, db)
        after = BR.snapshot_database(db)

        assert BR.compare_snapshots(before, after) == []
        assert after["counts"]["users"] == 1

    def test_same_row_count_but_changed_content_is_detected(self, tmp_path):
        """行数相同不代表内容相同：哈希必须抓到「某行被改」。"""
        db = _make_db(tmp_path / "tamper.db")
        conn = sqlite3.connect(db)
        try:
            conn.execute("INSERT INTO users (username, hashed_password, is_active, is_admin) VALUES ('u1', 'h', 1, 0)")
            conn.commit()
        finally:
            conn.close()
        before = BR.snapshot_database(db)

        conn = sqlite3.connect(db)
        try:
            conn.execute("UPDATE users SET hashed_password = 'changed' WHERE username = 'u1'")
            conn.commit()
        finally:
            conn.close()
        after = BR.snapshot_database(db)

        problems = BR.compare_snapshots(before, after)
        assert any("users" in p and "内容哈希" in p for p in problems)

    def test_backup_guard_accepts_outside_repo_and_rejects_tracked_location(self):
        """仓库外可以；仓库内未被忽略的位置必须拒绝。

        **不能拿 `tmp_path` 当「仓库外」**：本仓常用 `pytest --basetemp=D:/AIHub/.pytest-tmp`
        把临时根放在仓库里（又被 .gitignore 忽略），这条就退化成「仓库内但已忽略」——
        R238 之前全量跑就是这么红的：看着像备份守卫坏了，其实是**用例前提被 --basetemp 破了**。
        这里显式取系统临时目录，并在断言前先确认它真在仓库外。
        """
        outside = Path(tempfile.gettempdir()) / "af_backup_guard_outside.db"
        assert ROOT not in outside.parents, f"用例前提被破：{outside} 竟落在仓库内"
        assert "仓库外" in BR.assert_backup_is_not_tracked(outside)

        # .gitignore 没有覆盖 .json；这里不创建文件，只验证路径判定。
        with pytest.raises(BR.DrillError, match="未被忽略"):
            BR.assert_backup_is_not_tracked(ROOT / "backup_not_ignored.json")

    def test_backup_guard_accepts_ignored_location_inside_repo(self):
        """.gitignore 的 data/ 覆盖 data/backups：仓库内但已忽略是允许的。"""
        assert "已忽略" in BR.assert_backup_is_not_tracked(ROOT / "data" / "backups" / "x.db")


class TestEnvTemplateHygiene:
    def test_env_example_has_names_but_no_secret_values(self):
        """.env.example 只留变量名：密钥类字段的值必须为空。

        模板里写一个「看起来像密钥」的占位值，复制成 .env 后会被当成真密钥使用
        （例如 JWT 密钥变成 change-me…），这比留空更危险。
        """
        text = (ROOT / ".env.example").read_text(encoding="utf-8")
        secret_lines = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            if any(token in name for token in ("KEY", "SECRET", "TOKEN", "PASSWORD")):
                secret_lines.append((name, value.strip()))
        assert len(secret_lines) >= 8, f"密钥类字段太少，模板可能被改坏：{secret_lines}"
        non_empty = [(name, value) for name, value in secret_lines if value]
        assert not non_empty, f".env.example 里这些密钥字段写了值：{non_empty}"


class TestRealEntryPoint:
    def test_data_only_drill_succeeds(self, tmp_path):
        """--skip-server：完整备份/删除/恢复链路，退出码 0。"""
        db = _make_db(tmp_path / "source.db")
        before = BR.snapshot_database(db)
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "backup_restore_drill.py"),
                "--db",
                str(db),
                "--backup-dir",
                str(tmp_path / "backups"),
                "--skip-server",
                "--json",
            ],
            cwd=str(ROOT),
            env=_subprocess_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        assert proc.returncode == 0, proc.stderr[-1500:]

        result = json.loads(proc.stdout)
        assert result["ok"] is True
        assert result["tables"] >= 30, "恢复后表数不对"
        assert result["rows"] >= 3, "演练数据（用户/对话/消息）没有恢复"
        assert Path(result["backup"]).exists()
        assert BR.compare_snapshots(before, BR.snapshot_database(db)) == [], "演练动了源库"

    def test_full_drill_verifies_restored_service(self, tmp_path):
        """真起服务：/health、/ready、登录、核心列表、消息内容全部通过。"""
        db = _make_db(tmp_path / "source.db")
        before = BR.snapshot_database(db)
        work = tmp_path / "work"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "backup_restore_drill.py"),
                "--db",
                str(db),
                "--backup-dir",
                str(tmp_path / "backups"),
                "--work-dir",
                str(work),
                "--keep",
                "--json",
            ],
            cwd=str(ROOT),
            env=_subprocess_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
        )
        assert proc.returncode == 0, proc.stderr[-2000:]

        result = json.loads(proc.stdout)
        service = result["service"]
        assert service["health"] == "ok"
        assert service["ready"] == "ok"
        assert service["login"] == "ok"
        assert service["messages"] >= 1, "恢复后读不到演练消息"
        assert service["lists"]["对话列表"] >= 1
        assert service["lists"]["知识库列表"] >= 1
        assert (work / "drill.db").exists(), "恢复后的库不在预期位置"
        assert (work / "server.log").exists(), "服务日志没有落盘"
        assert BR.compare_snapshots(before, BR.snapshot_database(db)) == [], "演练动了源库"
