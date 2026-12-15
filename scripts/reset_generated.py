"""重置派生数据。保留路径注册行及所有人工数据，以便重扫时恢复关联。"""

import argparse
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from src.config import AppConfig


def reset_sqlite(conn: sqlite3.Connection) -> None:
    """调用方持有写事务，清除可重建的行并保留人工确认依据。"""
    from src.database.schema import clear_intro
    clear_intro(conn)
    conn.execute("""
        DELETE FROM auto_relations
        WHERE NOT EXISTS (
            SELECT 1 FROM overlay_relation_actions o
            WHERE o.source_file_id=auto_relations.source_file_id
              AND o.target_file_id=auto_relations.target_file_id
              AND o.relation_type=auto_relations.relation_type AND o.action='confirm'
        )
    """)
    conn.execute("DELETE FROM auto_metadata")
    conn.execute("""
        UPDATE auto_files SET status='deleted', last_parsed=NULL,
            file_size=NULL, mtime=NULL, last_seen=NULL
        WHERE status != 'archived'
    """)


def clear_search_index(config, owner) -> None:
    """操作配置的单个索引，并检查异步任务的最终状态。"""
    import meilisearch
    from meilisearch.errors import MeilisearchApiError

    uid = config.index_name
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", uid):
        raise ValueError("Invalid Meilisearch index name")
    client = meilisearch.Client(config.url, config.api_key, timeout=10)
    try:
        from src.indexer.publication import manifest
        index = client.index(uid)
        if not owner or None in manifest(index, owner).values():
            raise RuntimeError("搜索库未确认归属，已跳过索引清理")
        task = index.delete_all_documents()
        result = client.wait_for_task(task.task_uid, timeout_in_ms=60000)
    except MeilisearchApiError as exc:
        if exc.code == "index_not_found":
            return
        raise
    if result.status != "succeeded":
        error = result.error or {}
        if error.get("code") != "index_not_found":
            raise RuntimeError(f"{result.status}: {error}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--confirm", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        config = AppConfig.load(args.config)
        # mode=rw 防止配置错误时新建空库。与索引器共用 SQLite 写锁，
        # 直到本次 Meili 任务结束，避免它清掉并发重建的新索引内容。
        uri = Path(config.database.path).resolve().as_uri() + "?mode=rw"
        search_error = None
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            reset_sqlite(conn)
            try:
                from src.indexer.publication import library_id
                if config.meilisearch.enabled:
                    clear_search_index(config.meilisearch, library_id(conn))
            except Exception as exc:
                search_error = str(exc)
    except Exception as exc:
        print(f"[ERROR] SQLite reset did not complete: {exc}", file=sys.stderr)
        return 1
    print("[OK] SQLite reset. File IDs and manual data preserved.")
    if not config.meilisearch.enabled:
        print("[INFO] Search disabled. Existing external index untouched.")
        return 0
    if search_error is not None:
        print(f"[WARNING] Meilisearch index {config.meilisearch.index_name!r} "
              f"could not be confirmed empty: {search_error}. SQLite reset is complete. "
              "Check Meilisearch and retry Clear.bat before rescanning.", file=sys.stderr)
        return 2
    print(f"[OK] Search index {config.meilisearch.index_name!r} is empty.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
