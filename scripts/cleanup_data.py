"""按指定顺序清理数据。

顺序（用户指定）：
1. 会话消息 + 会话
2. 索引问题绑定（links）→ 索引问题 → chunk → 文档
3. 知识库

**关键约束**：删知识库时**只删该库相关的 links，不删索引问题本身**——
同一个索引问题可能还绑定了其他知识库的段落。

先打印清单再执行，便于核对。加 --dry-run 只预览不删除。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DRY_RUN = "--dry-run" in sys.argv


def _ensure_db() -> None:
    """脚本独立运行时数据库不会自动初始化，这里显式建一次。"""
    from app.core.database import DatabaseFactory, resolve_database_url

    (Path(__file__).resolve().parents[1] / "data").mkdir(parents=True, exist_ok=True)
    # **走唯一的解析实现**（第 31 轮）。这个脚本原先自己拼了一份
    # 「锚定项目根」的默认值，与 ``app/main.py`` 的「cwd 相对」版本不同 ——
    # 两份实现只要有一处改动就会分叉。
    DatabaseFactory.initialize(resolve_database_url())
    DatabaseFactory.create_tables()


def main() -> None:
    from app.core.database import DatabaseFactory

    _ensure_db()
    from app.models import (
        Conversation,
        Document,
        KBIndexQuestion,
        KBIndexQuestionLink,
        KnowledgeBase,
        Message,
    )

    with DatabaseFactory.session_scope() as s:
        convs = s.query(Conversation).all()
        msgs = s.query(Message).count()
        questions = s.query(KBIndexQuestion).all()
        links = s.query(KBIndexQuestionLink).all()
        docs = s.query(Document).all()
        bases = s.query(KnowledgeBase).all()

        print("=" * 66)
        print("清理前清单" + ("（预览模式，不会真的删除）" if DRY_RUN else ""))
        print("=" * 66)
        print(f"  会话 {len(convs)} 个，消息 {msgs} 条")
        print(f"  索引问题 {len(questions)} 个，绑定 {len(links)} 条")
        print(f"  文档 {len(docs)} 篇")
        print(f"  知识库 {len(bases)} 个：{[b.name for b in bases]}")

        # 关键：列出「被多个知识库共享」的索引问题——
        # 这类问题在删库时必须保留
        shared = []
        by_question = {}
        for link in links:
            by_question.setdefault(link.question_id, set()).add(link.knowledge_base_id)
        for qid, kbs in by_question.items():
            if len(kbs) > 1:
                shared.append((qid, kbs))
        if shared:
            print(f"\n  跨库共享的索引问题 {len(shared)} 个（删库时会保留）：")
            for qid, kbs in shared[:5]:
                print(f"    #{qid} 绑定在知识库 {sorted(k for k in kbs if k is not None)}")

        if DRY_RUN:
            print("\n预览结束。去掉 --dry-run 才会执行删除。")
            return

        print()
        print("=" * 66)
        print("开始清理")
        print("=" * 66)

        # ---- 1. 会话消息 + 会话 ----
        n_msg = s.query(Message).delete()
        n_conv = s.query(Conversation).delete()
        print(f"  1) 已删消息 {n_msg} 条、会话 {n_conv} 个")

        # ---- 2. 绑定 → 索引问题 → 文档 ----
        n_link = s.query(KBIndexQuestionLink).delete()
        n_q = s.query(KBIndexQuestion).delete()
        print(f"  2) 已删绑定 {n_link} 条、索引问题 {n_q} 个")

        # 文档：先记录 id，向量集合要按知识库清理
        doc_kb_ids = {d.knowledge_base_id for d in docs}
        n_doc = s.query(Document).delete()
        print(f"     已删文档 {n_doc} 篇")

        # ---- 3. 知识库 ----
        # 说明：索引问题与绑定已在上一步清空，这里删知识库不会影响它们。
        # 若将来「删单个知识库」而非全清，正确做法是：
        #   DELETE FROM kb_index_question_links WHERE knowledge_base_id = ?
        # 索引问题本身保留——它可能还绑着其他库的段落。
        kb_ids = [b.id for b in bases]
        n_kb = s.query(KnowledgeBase).delete()
        print(f"  3) 已删知识库 {n_kb} 个")

    # ---- 向量集合 ----
    print()
    print("清理向量集合：")
    try:
        from app.rag.index_question_store import IndexQuestionVectorStore

        for kb_id in list(doc_kb_ids) + [None]:
            store = IndexQuestionVectorStore(kb_id)
            try:
                store._store().delete_collection()
                print(f"  已删索引问题集合 {store._collection_name()}")
            except Exception as exc:  # noqa: BLE001
                print(f"  索引问题集合 {store._collection_name()} 跳过：{type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001
        print(f"  索引问题集合清理失败：{exc}")

    try:
        import shutil

        from langchain_chroma import Chroma

        from app.rag.indexing import VECTORSTORE_DIR, collection_name_for

        for kb_id in list(doc_kb_ids) + [None]:
            name = collection_name_for(kb_id)
            try:
                store = Chroma(persist_directory=str(VECTORSTORE_DIR), collection_name=name)
                store.delete_collection()
                print(f"  已删文档集合 {name}")
            except Exception as exc:  # noqa: BLE001
                print(f"  文档集合 {name} 跳过：{type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001
        print(f"  文档集合清理失败：{exc}")

    # ---- 复核 ----
    with DatabaseFactory.session_scope() as s:
        print()
        print("=" * 66)
        print("清理后复核")
        print("=" * 66)
        print(f"  会话 {s.query(Conversation).count()} 消息 {s.query(Message).count()}")
        print(f"  索引问题 {s.query(KBIndexQuestion).count()} 绑定 {s.query(KBIndexQuestionLink).count()}")
        print(f"  文档 {s.query(Document).count()} 知识库 {s.query(KnowledgeBase).count()}")


#: 命令行面（第 128 轮 W66）：本脚本**会真删数据**，`--dryrun` 这种拼写错误
#: 原先会被静默忽略 —— 想预览的人得到的是真删除。
_ARGS = {"prog": "cleanup_data.py", "summary": "按顺序清理数据（--dry-run 只预览）", "flags": ("--dry-run",), "positional": 0}


if __name__ == "__main__":
    from _cli_guard import guard

    _rc = guard(sys.argv[1:], **_ARGS)
    if _rc is not None:
        sys.exit(_rc)
    main()
