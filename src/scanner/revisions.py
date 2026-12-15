"""同路径内容替换时保留历史文件 ID。这里只处理 SQLite 行，不移动或改名源文件。"""

from contextlib import contextmanager


@contextmanager
def _atomic(conn):
    """扫描器会跳过单个坏文件，单次换稿也必须整体回滚。"""
    conn.execute("SAVEPOINT switch_revision")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO switch_revision")
        raise
    finally:
        conn.execute("RELEASE switch_revision")


def register_change(conn, path, size, mtime, digest, now):
    """相同路径及相同指纹才复用 ID。精确还原旧稿时也恢复其人工判断。"""
    with _atomic(conn):
        old = conn.execute("SELECT * FROM auto_files WHERE path=?", (path,)).fetchone()
        if old["hash"] == digest:
            conn.execute("""UPDATE auto_files SET file_size=?,mtime=?,last_seen=?,
                            status='active',last_parsed=NULL WHERE id=?""", (size, mtime, now, old["id"]))
            return
        # 旧库的 path 有唯一约束。保留文件注册行与外键，把原路径另存到历史表。
        conn.execute("""INSERT INTO revision_history(file_id,original_path,archived_at)
                        VALUES(?,?,?) ON CONFLICT(file_id) DO UPDATE SET archived_at=excluded.archived_at""",
                     (old["id"], path, now))
        conn.execute("UPDATE auto_files SET status='archived',path=? WHERE id=?",
                     (f"shiori:revision/{old['id']}", old["id"]))
        prior = conn.execute("""SELECT f.id FROM revision_history h JOIN auto_files f ON f.id=h.file_id
                                WHERE h.original_path=? AND f.hash=? AND f.status='archived'
                                ORDER BY h.archived_at DESC LIMIT 1""", (path, digest)).fetchone()
        if prior:
            conn.execute("""UPDATE auto_files SET path=?,file_size=?,mtime=?,last_seen=?,
                            status='active',last_parsed=NULL WHERE id=?""",
                         (path, size, mtime, now, prior[0]))
        else:
            conn.execute("""INSERT INTO auto_files(path,filename,extension,file_size,mtime,hash,
                            scan_root_index,first_seen,last_seen)
                            VALUES(?,?,?,?,?,?,?,?,?)""",
                         (path, old["filename"], old["extension"], size, mtime, digest,
                          old["scan_root_index"], now, now))
        # 旧 ID 已不可检索，后续由全量或清单同步清除旧索引条目。
        conn.execute("DELETE FROM pending_index_sync WHERE file_id=?", (old["id"],))


def reviews(conn, *, current_id=None):
    """维护页只突出有人工判断的历史版本；详情可查看该路径的全部版本。"""
    rows = conn.execute("""
        SELECT f.id,old.id AS prior_id,f.path,old.hash AS previous_hash,f.hash AS current_hash,
               h.archived_at,COALESCE(m.title,f.filename) AS title,om.title AS old_title,
               f.last_parsed IS NOT NULL AS parsed,
               EXISTS(SELECT 1 FROM overlay_exclusions WHERE file_id=old.id) AS excluded,
               (SELECT count(*) FROM overlay_relations WHERE file_id_a=old.id OR file_id_b=old.id)
                 + (SELECT count(*) FROM overlay_relation_actions WHERE source_file_id=old.id OR target_file_id=old.id)
                 + (SELECT count(*) FROM overlay_citation_choices WHERE citing_file_id=old.id OR target_file_id=old.id)
                 + (SELECT count(*) FROM study_members WHERE file_id=old.id AND included=1)
                 AS decisions,
               EXISTS(SELECT 1 FROM revision_reviews v WHERE v.file_id=f.id AND v.prior_id=old.id) AS reviewed
        FROM revision_history h JOIN auto_files old ON old.id=h.file_id AND old.status='archived'
        JOIN auto_files f ON f.path=h.original_path AND f.status='active'
        LEFT JOIN auto_metadata om ON om.file_id=old.id
        LEFT JOIN auto_metadata m ON m.file_id=f.id
        WHERE (? IS NULL OR f.id=?) ORDER BY h.archived_at DESC
    """, (current_id, current_id))
    result = []
    for row in rows:
        item = dict(row)
        item["corrections"] = dict(conn.execute(
            "SELECT field_name,corrected_value FROM overlay_corrections WHERE file_id=?", (row["prior_id"],)))
        if current_id or item["corrections"] or row["excluded"] or row["decisions"]:
            result.append(item)
    return result
