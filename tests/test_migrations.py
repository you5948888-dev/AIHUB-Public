"""数据库迁移守卫（第 102 轮 / H1）。

Alembic 之前，建表只有 ``create_all + _sync_missing_columns``：
只能加表、加列，**删列 / 改类型 / 降级 / 追溯版本都做不到**。
这组用例守四件事：

1. 空库 ``upgrade head`` 建全表，且 schema 与模型**没有漂移**；
2. 旧库（有表、无 ``alembic_version``）被无损接管，数据不动；
3. ``downgrade -1`` 真能回滚，且之后还能再升级；
4. 应用启动与 ``scripts/init_db.py`` 真的走了迁移，而不是退回 ``create_tables``。

第 4 条用**子进程**跑真实入口：源码里写没写 ``upgrade_database`` 不算数，
「启动后库里有没有 ``alembic_version``」才算数。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.models  # noqa: E402,F401  (填充 Base.metadata)
from app.core.auth import PasswordHasher  # noqa: E402
from app.core.database import Base  # noqa: E402
from app.core.migrations import (  # noqa: E402
    BASELINE_REVISION,
    MigrationError,
    current_revision,
    downgrade_database,
    head_revision,
    upgrade_database,
)


def _url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def _subprocess_env(db_url: str, **extra: str) -> dict:
    # P-101-2：父进程按 UTF-8 解码，子进程就必须也用 UTF-8（PYTHONUTF8=1），
    # 只设 PYTHONIOENCODING 会让父进程按 cp936 解码而假红。
    return {
        **os.environ,
        "DATABASE_URL": db_url,
        "PYTHONUTF8": "1",
        **extra,
    }


def _script_directory() -> ScriptDirectory:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return ScriptDirectory.from_config(cfg)


class TestFreshDatabase:
    def test_upgrade_creates_every_table_without_schema_drift(self, tmp_path):
        """空库升级后：表齐、版本是 head、autogenerate 无差异。

        最后一条是「模型改了却忘写迁移」的探测器：只要多一个列/索引，
        ``compare_metadata`` 就会返回差异。
        """
        db_url = _url(tmp_path / "fresh.db")
        upgrade_database(db_url)

        engine = create_engine(db_url)
        try:
            tables = set(inspect(engine).get_table_names())
            assert set(Base.metadata.tables) <= tables, "有模型表没被迁移建出来"
            assert "alembic_version" in tables, "迁移没有记录版本"
            assert "audit_logs" in tables, "W25 的审计表没有被迁移建出来"

            with engine.connect() as connection:
                diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
            assert diff == [], f"迁移脚本与模型不一致（缺一条迁移）：{diff}"
        finally:
            engine.dispose()

        assert current_revision(db_url) == head_revision()
        assert head_revision() != BASELINE_REVISION, "新增迁移没让 head 离开基线 —— 本用例就失去意义"

    def test_upgrade_is_idempotent(self, tmp_path):
        """重复执行 upgrade 不许撞「table already exists」。"""
        db_url = _url(tmp_path / "twice.db")
        upgrade_database(db_url)
        upgrade_database(db_url)

        assert current_revision(db_url) == head_revision()
        engine = create_engine(db_url)
        try:
            assert "users" in inspect(engine).get_table_names()
        finally:
            engine.dispose()

    def test_the_baseline_constant_points_at_the_script_base(self):
        """``BASELINE_REVISION`` 不是手写死数：它必须等于迁移链的 base。

        旧库接管 stamp 的是这个常量。写错了 → 旧库会被标到一个不存在的版本。
        """
        script = _script_directory()
        assert script.get_base() == BASELINE_REVISION
        assert len(script.get_heads()) == 1, "迁移链出现分叉：一次 upgrade 会漏掉另一个 head"

    def test_downgrade_rolls_back_and_upgrade_works_again(self, tmp_path):
        """``downgrade base`` 真删表；再 upgrade 能重建。"""
        db_url = _url(tmp_path / "down.db")
        upgrade_database(db_url)

        downgrade_database("base", database_url=db_url)

        engine = create_engine(db_url)
        try:
            tables = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert "users" not in tables, "降级后业务表还在"
        assert "audit_logs" not in tables, "降级到 base 后 0002 建的表还在"
        assert "alembic_version" in tables, "版本表被一起删掉（Alembic 自己管理它）"
        assert current_revision(db_url) is None

        upgrade_database(db_url)
        assert current_revision(db_url) == head_revision()

    def test_downgrade_one_step_only_drops_the_latest_migration(self, tmp_path):
        """``downgrade -1`` 只回滚**最新一步**：前一步与用户的表、数据不能跟着没。

        第 121 轮新增 0002（``audit_logs``）后，「-1 = 清空全库」不再成立；
        第 139 轮新增 0003（``agent_runs.owner_id``）后，「-1 就是删 0002」也不再成立；
        第 149 轮新增 0004（``ingest_tasks``）、第 198 轮新增 0005
        （``knowledge_bases.created_by``）、第 199 轮新增 0006（``kb_tag_links``）、
        第 200 轮新增 0007（``users.department``）同理。
        第 205 轮新增 0008（``analysis_files.task_name``）、
        第 207 轮新增 0009（``knowledge_bases.index_question_mode``）、
        第 208 轮新增 0010（``dataset_samples`` 的来源/状态四列）、
        第 210 轮新增 0011（``analysis_files.source``）、
        第 211 轮新增 0012（``knowledge_bases.source``）、
        第 212 轮新增 0013（``analysis_files.events/persons/organizations``）、
        第 213 轮新增 0014（``dataset_samples.status`` 词汇表）、
        第 216 轮新增 0015（``training_models`` 整表）、
        第 217 轮新增 0016（``analysis_files.content/parsed_chars``）、
        第 270 轮新增 0017（``issue_feedbacks`` 整表）、
        第 235 轮新增 0018（``model_providers`` 的权限/上下文/监控/创建者）、
        第 237 轮新增 0019（``analysis_tags`` 的 enabled/description 与分类的 enabled）同理。
        所以这里**连着退十九步**，各步只撤销自己加的东西——
        也防止以后有人把 ``-1`` 写成 ``base``。
        """
        db_url = _url(tmp_path / "down_one.db")
        upgrade_database(db_url)

        engine = create_engine(db_url)
        try:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO users (id, username, hashed_password, is_active, is_admin, must_change_password) "
                        "VALUES (1, 'keepme', 'hash', 1, 0, 0)"
                    )
                )
        finally:
            engine.dispose()

        # 第 1 步：撤 0023（ppt_materials 的 owner_id / owner，第 819 轮新增）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0022_model_provider_params"
        engine = create_engine(db_url)
        try:
            cols_23 = {c["name"] for c in inspect(engine).get_columns("ppt_materials")}
        finally:
            engine.dispose()
        assert "owner_id" not in cols_23 and "owner" not in cols_23, "0023 没有被降级"

        # 第 2 步：撤 0022（model_providers 的 params_json，第 806 轮新增）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0021_model_provider_azure"
        engine = create_engine(db_url)
        try:
            mp_cols_22 = {c["name"] for c in inspect(engine).get_columns("model_providers")}
        finally:
            engine.dispose()
        assert "params_json" not in mp_cols_22, "0022 没有被降级"
        assert "api_version" in mp_cols_22, "只回滚一步却把 0021 的列也撤了"

        # 第 3 步：撤 0021（model_providers 的 Azure 三列，第 678 轮新增）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0020_ppt_materials"
        engine = create_engine(db_url)
        try:
            insp = inspect(engine)
            mp_cols_21 = {c["name"] for c in insp.get_columns("model_providers")}
            tables_21 = set(insp.get_table_names())
        finally:
            engine.dispose()
        for col in ("api_version", "azure_endpoint", "deployment_name"):
            assert col not in mp_cols_21, f"0021 没有被降级：{col}"
        assert "ppt_materials" in tables_21, "只回滚一步却把 0020 的表也删了"

        # 第 2 步：只撤 0020（ppt_materials 整表）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0019_tag_enabled_description"
        engine = create_engine(db_url)
        try:
            tables_20 = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert "ppt_materials" not in tables_20, "0020 没有撤掉 ppt_materials"
        assert "analysis_tags" in tables_20, "只回滚一步却把 0019 的表也动了"

        # 第 3 步：只撤 0019（analysis_tags 的 enabled/description、分类的 enabled）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0018_model_provider_extras"
        engine = create_engine(db_url)
        try:
            insp = inspect(engine)
            tag_cols_19 = {c["name"] for c in insp.get_columns("analysis_tags")}
            cat_cols_19 = {c["name"] for c in insp.get_columns("analysis_tag_categories")}
            mp_cols_19 = {c["name"] for c in insp.get_columns("model_providers")}
        finally:
            engine.dispose()
        assert "enabled" not in tag_cols_19, "0019 没有撤掉 analysis_tags.enabled"
        assert "description" not in tag_cols_19, "0019 没有撤掉 analysis_tags.description"
        assert "enabled" not in cat_cols_19, "0019 没有撤掉 analysis_tag_categories.enabled"
        assert "visibility" in mp_cols_19, "只回滚一步却把 0018 的列也撤了"

        # 第 2 步：只撤 0018（model_providers 的权限/上下文长度/上下文字数/监控/创建者）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0017_issue_feedbacks"
        engine = create_engine(db_url)
        try:
            mp_cols_18 = {c["name"] for c in inspect(engine).get_columns("model_providers")}
            tables_18 = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        for col in ("visibility", "context_length", "context_words", "monitor", "creator"):
            assert col not in mp_cols_18, f"0018 没有被降级：{col}"
        assert "issue_feedbacks" in tables_18, "只回滚一步却把 0017 的表也删了"

        # 第 2 步：只撤 0017（issue_feedbacks 整表）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0016_analysis_file_content"
        engine = create_engine(db_url)
        try:
            tables_17 = set(inspect(engine).get_table_names())
            af_cols_17 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
        finally:
            engine.dispose()
        assert "issue_feedbacks" not in tables_17, "0017 没有被降级"
        assert "content" in af_cols_17, "只回滚一步却把 0016 的列也撤了"

        # 第 3 步：只撤 0016（analysis_files.content / parsed_chars）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0015_training_models"
        engine = create_engine(db_url)
        try:
            af_cols_16 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
            tables_16 = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert "content" not in af_cols_16, "0016 没有被降级"
        assert "training_models" in tables_16, "只回滚一步却把 0015 的表也撤了"

        # 第 2 步：只撤 0015（training_models 整表）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0014_sample_status_vocab"
        engine = create_engine(db_url)
        try:
            tables_15 = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert "training_models" not in tables_15, "0015 没有被降级"
        assert "dataset_samples" in tables_15, "只回滚一步却把别的表也撤了"

        # 第 2 步：只撤 0014（dataset_samples.status 词汇表回退）
        downgrade_database("-1", database_url=db_url)
        assert current_revision(db_url) == "0013_analysis_file_extract"
        engine = create_engine(db_url)
        try:
            ds_cols_14 = {c["name"] for c in inspect(engine).get_columns("dataset_samples")}
            af_cols_14 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
        finally:
            engine.dispose()
        assert "events" in af_cols_14, "只回滚一步却把 0013 的列也撤了"
        assert "status" in ds_cols_14, "0014 不该删列（它只改词汇表）"

        # 第 2 步：只撤 0013（analysis_files 的 events / persons / organizations）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            af_cols_13 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
            kb_cols_13 = {c["name"] for c in inspect(engine).get_columns("knowledge_bases")}
        finally:
            engine.dispose()
        assert "events" not in af_cols_13, "0013 没有被降级"
        assert "source" in kb_cols_13, "只回滚一步却把 0012 的列也撤了"
        assert current_revision(db_url) == "0012_kb_source"

        # 第 2 步：只撤 0012（knowledge_bases.source）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            kb_cols_12 = {c["name"] for c in inspect(engine).get_columns("knowledge_bases")}
            af_cols_12 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
        finally:
            engine.dispose()
        assert "source" not in kb_cols_12, "0012 没有被降级"
        assert "source" in af_cols_12, "只回滚一步却把 0011 的列也撤了"
        assert current_revision(db_url) == "0011_analysis_file_source"

        # 第 2 步：只撤 0011（analysis_files.source）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            af_cols_11 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
            ds_cols_11 = {c["name"] for c in inspect(engine).get_columns("dataset_samples")}
        finally:
            engine.dispose()
        assert "source" not in af_cols_11, "0011 没有被降级"
        assert "source_type" in ds_cols_11, "只回滚一步却把 0010 的列也撤了"
        assert current_revision(db_url) == "0010_sample_source_status"

        # 第 2 步：只撤 0010（dataset_samples 的四个来源/状态列）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            ds_cols_10 = {c["name"] for c in inspect(engine).get_columns("dataset_samples")}
            kb_cols_10 = {c["name"] for c in inspect(engine).get_columns("knowledge_bases")}
        finally:
            engine.dispose()
        assert "source_type" not in ds_cols_10, "0010 没有被降级"
        assert "index_question_mode" in kb_cols_10, "只回滚一步却把 0009 的列也撤了"
        assert current_revision(db_url) == "0009_kb_index_question_mode"

        # 第 2 步：只撤 0009（knowledge_bases.index_question_mode）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            kb_cols_9 = {c["name"] for c in inspect(engine).get_columns("knowledge_bases")}
            af_cols_9 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
        finally:
            engine.dispose()
        assert "index_question_mode" not in kb_cols_9, "0009 没有被降级"
        assert "task_name" in af_cols_9, "只回滚一步却把 0008 的列也撤了"
        assert current_revision(db_url) == "0008_analysis_task_name"

        # 第 2 步：只撤 0008（analysis_files.task_name）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            af_cols_8 = {c["name"] for c in inspect(engine).get_columns("analysis_files")}
            user_cols_8 = {c["name"] for c in inspect(engine).get_columns("users")}
        finally:
            engine.dispose()
        assert "task_name" not in af_cols_8, "0008 没有被降级"
        assert "department" in user_cols_8, "只回滚一步却把 0007 的列也撤了"
        assert current_revision(db_url) == "0007_user_department"

        # 第 2 步：只撤 0007（users.department）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            user_cols_7 = {c["name"] for c in inspect(engine).get_columns("users")}
            tables_7 = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert "department" not in user_cols_7, "0007 没有被降级"
        assert "kb_tag_links" in tables_7, "只回滚一步却把 0006 的表也删了"
        assert current_revision(db_url) == "0006_kb_tag_links"

        # 第 2 步：只撤 0006（kb_tag_links）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            tables_6 = set(inspect(engine).get_table_names())
            kb_cols_6 = {c["name"] for c in inspect(engine).get_columns("knowledge_bases")}
        finally:
            engine.dispose()
        assert "kb_tag_links" not in tables_6, "0006 没有被降级"
        assert "created_by" in kb_cols_6, "只回滚一步却把 0005 的列也撤了"
        assert current_revision(db_url) == "0005_kb_created_by"

        # 第 2 步：只撤 0005（knowledge_bases.created_by）
        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            kb_columns = {c["name"] for c in inspect(engine).get_columns("knowledge_bases")}
            tables_now = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert "created_by" not in kb_columns, "0005 没有被降级"
        assert "ingest_tasks" in tables_now, "只回滚一步却把 0004 的表也删了"
        assert current_revision(db_url) == "0004_ingest_tasks"

        downgrade_database("-1", database_url=db_url)

        engine = create_engine(db_url)
        try:
            tables = set(inspect(engine).get_table_names())
            run_columns = {c["name"] for c in inspect(engine).get_columns("agent_runs")}
            with engine.connect() as conn:
                username = conn.execute(text("SELECT username FROM users WHERE id = 1")).scalar()
        finally:
            engine.dispose()
        assert "ingest_tasks" not in tables, "0004 没有被降级"
        assert "owner_id" in run_columns, "只回滚一步却把 0003 的列也撤了"
        assert "audit_logs" in tables, "只回滚一步却把 0002 的表也删了"
        assert "users" in tables, "只回滚一步却把 0001 的表也删了"
        assert username == "keepme"
        assert current_revision(db_url) == "0003_agent_run_owner"

        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            tables = set(inspect(engine).get_table_names())
            run_columns = {c["name"] for c in inspect(engine).get_columns("agent_runs")}
        finally:
            engine.dispose()
        assert "owner_id" not in run_columns, "0003 没有被降级"
        assert "audit_logs" in tables, "只回滚一步却把 0002 的表也删了"
        assert current_revision(db_url) == "0002_audit_logs"

        downgrade_database("-1", database_url=db_url)
        engine = create_engine(db_url)
        try:
            tables = set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert "audit_logs" not in tables, "0002 没有被降级"
        assert "agent_runs" in tables, "退到基线时把 0001 的表也删了"
        assert current_revision(db_url) == BASELINE_REVISION

        upgrade_database(db_url)
        assert current_revision(db_url) == head_revision()
        engine = create_engine(db_url)
        try:
            assert "owner_id" in {c["name"] for c in inspect(engine).get_columns("agent_runs")}, "重新升级没补回列"
            assert "ingest_tasks" in set(inspect(engine).get_table_names()), "重新升级没补回任务表"
        finally:
            engine.dispose()

    def test_downgrade_refuses_an_unmanaged_database(self, tmp_path):
        """没有版本记录的库不许降级：那会把「没纳管」误当成「上一版」。"""
        db_url = _url(tmp_path / "unmanaged.db")
        create_engine(db_url).dispose()

        with pytest.raises(MigrationError, match="未纳入版本控制"):
            downgrade_database("-1", database_url=db_url)


class TestLegacyDatabase:
    def _build_legacy(self, path: Path) -> str:
        """造一个「Alembic 之前」的库：全表 + 数据，但缺一个表、少一批列。"""
        db_url = _url(path)
        engine = create_engine(db_url)
        try:
            with engine.begin() as conn:
                # 旧版 agent_runs 只有两列；create_all 会跳过已存在的表。
                conn.execute(text("CREATE TABLE agent_runs (run_id VARCHAR(64) PRIMARY KEY, task TEXT)"))
            Base.metadata.create_all(engine)
            with engine.begin() as conn:
                # 模拟更早版本还没有工作流版本表
                conn.execute(text("DROP TABLE workflow_versions"))
                conn.execute(
                    text(
                        "INSERT INTO users (id, username, hashed_password, is_active, is_admin, must_change_password) "
                        "VALUES (1, 'legacy', 'hash', 1, 0, 0)"
                    )
                )
                conn.execute(text("INSERT INTO conversations (id, user_id, title, is_active) VALUES (1, 1, 'old', 1)"))
                conn.execute(
                    text(
                        "INSERT INTO messages (id, conversation_id, role, content, is_active) "
                        "VALUES (1, 1, 'user', 'hello', 1)"
                    )
                )
                conn.execute(text("INSERT INTO agent_runs (run_id, task) VALUES ('legacy-run', 'do it')"))
        finally:
            engine.dispose()
        return db_url

    def test_legacy_database_is_adopted_without_data_loss(self, tmp_path):
        """有表、无 ``alembic_version`` 的旧库：自动接管，数据一行不少。

        接管时必须先补表/补列再 stamp —— 直接 ``upgrade head`` 会撞
        「table users already exists」；直接 stamp head 又会让老库缺列。
        """
        db_url = self._build_legacy(tmp_path / "legacy.db")

        upgrade_database(db_url)

        assert current_revision(db_url) == head_revision()
        engine = create_engine(db_url)
        try:
            tables = set(inspect(engine).get_table_names())
            assert "alembic_version" in tables
            assert "audit_logs" in tables, "旧库接管时没有补建 audit_logs"
            assert "workflow_versions" in tables, "接管时没有补建缺失的表"
            columns = {c["name"] for c in inspect(engine).get_columns("agent_runs")}
            assert {"trace_json", "status", "created_at"} <= columns, "接管时没有补齐缺失的列"

            with engine.connect() as connection:
                user = connection.execute(text("SELECT username FROM users WHERE id = 1")).scalar()
                conversation = connection.execute(text("SELECT title FROM conversations WHERE id = 1")).scalar()
                message = connection.execute(text("SELECT content FROM messages WHERE id = 1")).scalar()
                run_task = connection.execute(text("SELECT task FROM agent_runs WHERE run_id = 'legacy-run'")).scalar()
                user_count = connection.execute(text("SELECT COUNT(*) FROM users")).scalar()
        finally:
            engine.dispose()

        assert (user, conversation, message, run_task) == ("legacy", "old", "hello", "do it")
        assert user_count == 1, "接管过程复制了旧数据"


class TestRealEntryPoints:
    def test_app_startup_runs_migrations(self, tmp_path):
        """真实启动逻辑在空库上跑完，库里必须有 ``alembic_version``。

        只断言「表建出来了」不够：旧的 ``create_tables`` 也能建表，
        但它不会留下版本记录 —— 那正是本轮要消灭的「追不到版本」。
        """
        db_url = _url(tmp_path / "startup.db")
        code = (
            "import json\n"
            "from sqlalchemy import inspect\n"
            "from app.main import init_database_on_startup\n"
            "from app.core.database import DatabaseFactory\n"
            "from app.core.migrations import current_revision\n"
            "init_database_on_startup()\n"
            "print('AF_TABLES=' + json.dumps(sorted(inspect(DatabaseFactory.get_engine()).get_table_names())))\n"
            "print('AF_REV=' + str(current_revision()))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=_subprocess_env(db_url, AF_ADMIN_PASSWORD="Startup-Pass-1"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]

        lines = dict(line.split("=", 1) for line in proc.stdout.splitlines() if line.startswith("AF_"))
        tables = set(json.loads(lines["AF_TABLES"]))
        assert {"alembic_version", "users", "conversations", "audit_logs"} <= tables
        assert lines["AF_REV"] == head_revision()

    def test_init_db_script_creates_a_usable_admin(self, tmp_path):
        """``scripts/init_db.py`` 在新库上要真的建出带口令的管理员。

        第 102 轮取证：它原先复制了一份管理员创建逻辑，只建 User 不设
        ``hashed_password``，NOT NULL 上必然失败——但脚本仍打印「初始化完成」。
        """
        db_url = _url(tmp_path / "init.db")
        password = "Init-Pass-1"
        proc = subprocess.run(
            [sys.executable, "scripts/init_db.py"],
            cwd=str(ROOT),
            env=_subprocess_env(db_url, AF_ADMIN_PASSWORD=password),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        assert proc.returncode == 0, proc.stderr[-1000:]

        engine = create_engine(db_url)
        try:
            with engine.connect() as connection:
                row = connection.execute(
                    text("SELECT username, hashed_password, must_change_password FROM users WHERE is_admin = 1")
                ).fetchone()
        finally:
            engine.dispose()

        assert row is not None, "init_db 没建出管理员"
        assert PasswordHasher.verify(password, row[1]), "管理员的初始口令不可用"
        assert row[2] in (0, False), "显式指定口令时不应强制改密"

    def test_cli_upgrade_then_current(self, tmp_path):
        """命令行入口是给人用的：``upgrade`` 后 ``current`` 必须报 head。"""
        db_url = _url(tmp_path / "cli.db")
        upgrade = subprocess.run(
            [sys.executable, "scripts/db_migrate.py", "--url", db_url, "upgrade"],
            cwd=str(ROOT),
            env=_subprocess_env(db_url),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        assert upgrade.returncode == 0, upgrade.stderr[-1000:]

        current = subprocess.run(
            [sys.executable, "scripts/db_migrate.py", "--url", db_url, "current"],
            cwd=str(ROOT),
            env=_subprocess_env(db_url),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        assert current.returncode == 0, current.stderr[-1000:]
        assert head_revision() in current.stdout
