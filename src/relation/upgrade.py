"""关联规则更新先预演。时间戳、行号和解释文本的排列顺序不计入业务差异。"""

from contextlib import closing
from copy import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from uuid import uuid4

from src.database.schema import init_database


class UpgradeRequired(RuntimeError):
    """旧规则的整库升级不能隐含在单份修正里。"""


def _digest(settings, version=2):
    payload = json.dumps([version, settings], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _extended_patterns(rules):
    # 旧的 zip 会丢弃超出前序模式数量的承接模式。仅受影响的库需要预演。
    return len(rules.succession_patterns) > len(rules.predecessor_patterns)


def fingerprint(config):
    rules = config.relation
    settings = vars(rules).copy()
    if not rules.title_similarity_enabled:
        settings["title_similarity_threshold"] = 0.5
    return _digest(settings, 3 if _extended_patterns(rules) else 2)


def required(conn, config):
    """兼容此前按全部配置计算的指纹，不跳过有效规则的升级。"""
    row = conn.execute("SELECT relation_rules FROM library_state WHERE id=1").fetchone()
    if row[0] is None or row[0] == fingerprint(config):
        return False
    return _extended_patterns(config.relation) or row[0] != _digest(vars(config.relation))


def require_current(conn, config):
    """不允许借修改元数据或确认一条引文静默升级全库。"""
    if required(conn, config):
        raise UpgradeRequired("请先执行 python -m src.main relation --preview，核对后按提示升级关联。")


def _snapshot(conn):
    """按文件对和类型记录方向、分数和已确认条目，区分业务结果与自增行号。"""
    result = {}
    for a, b, kind, confidence, raw in conn.execute(
            "SELECT source_file_id,target_file_id,relation_type,confidence,detail FROM expanded_relations"):
        try:
            data = json.loads(raw or "{}")
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        citations = data.get("citation_edges") or [data]
        direction = sorted((r.get("citing_file_id") or 0, r.get("cited_file_id") or 0,
                            r.get("entry_key") or "", r.get("status") or "")
                           for r in citations if isinstance(r, dict)) if kind == "citation" else []
        result[(a, b, kind)] = (confidence, direction,
                                [data.get(k) for k in ("cosine_sim", "jaccard", "dice", "score")],
                                sorted(i["id"] for i in data.get("representatives", []) if isinstance(i, dict) and "id" in i))
    return result


def changes(conn, config):
    """重算和差异验证在同一个事务内，失败时调用方回滚。"""
    from src.relation.engine import RelationEngine
    before = _snapshot(conn)
    RelationEngine(config, quiet=True).rebuild_in_transaction(conn, upgrading=True)
    after = _snapshot(conn)
    overlap = before.keys() & after.keys()
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    changed = sorted(k for k in overlap if before[k] != after[k])
    # 摘要同时绑定升级前后键、分数、方向和规则，防止预演后数据库变化。
    raw = json.dumps([fingerprint(config), sorted(before.items()), sorted(after.items())], sort_keys=True)
    confirmed = {(a, key, b) for a, key, b in conn.execute(
        "SELECT citing_file_id,entry_key,target_file_id FROM overlay_citation_choices")}
    linked = {(a, key, b) for value in after.values() for a, b, key, status in value[1] if status == "confirmed"}
    return dict(before=len(before), after=len(after), added=len(added), removed=len(removed),
                changed=len(changed), direction_or_choice=sum(before[k][1] != after[k][1] for k in changed),
                unmatched_choices=len(confirmed - linked), sample_keys=(added[:5] + removed[:5] + changed[:5]),
                token=hashlib.sha256(raw.encode()).hexdigest()[:24])


def preview(config):
    """源库只读，连建表与迁移也只能发生在副本中。"""
    with tempfile.TemporaryDirectory() as tmp:
        trial = copy(config)
        trial.database = copy(config.database)
        trial.database.path = str(Path(tmp) / "preview.db")
        uri = Path(config.database.path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(trial.database.path)) as db:
            src.backup(db)
            init_database(trial.database.path)
            db.row_factory = sqlite3.Row
            with db:
                db.execute("BEGIN IMMEDIATE")
                return changes(db, trial)


def apply(config, token):
    """持有写锁后备份一致快照，只有与预演匹配的结果才提交。"""
    path = Path(config.database.path).resolve()
    backup = path.with_name(path.name + ".before-relations-" + uuid4().hex + ".bak")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(backup)) as dest:
            src.backup(dest)
            if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("备份校验失败，停止升级")
        report = changes(db, config)
        if report["token"] != token:
            raise ValueError("预演与实际结果不一致，已回滚。请重新预演。")
        return report, backup
