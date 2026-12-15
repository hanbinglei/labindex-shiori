"""手工研究资料袋。只引用既有文件，不移动原件，不参与自动关联计算。"""
import sqlite3

from src.database.schema import EFFECTIVE_DOCUMENTS

FIELDS = ("object", "quantity", "unit", "boundary", "loading", "location", "limits")


class Conflict(Exception):
    pass


def number(data, field):
    value = data.get(field)
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError(field)
    return value


def text(data, field, limit, required=False):
    value = data.get(field, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(field)
    return value.strip()


def snapshot(db):
    bags = {r["id"]: dict(r, members=[]) for r in db.execute("SELECT * FROM study_bags ORDER BY id DESC")}
    if not bags:
        return []
    notes = {}
    for row in db.execute("SELECT * FROM study_notes"):
        notes.setdefault((row["bag_id"], row["file_id"]), {})[row["field"]] = {
            k: row[k] for k in ("value", "location", "quote")}
    sql = f"""SELECT m.*, d.id IS NOT NULL AS available, d.title,d.filename,d.doc_type,d.path,
              d.academic_year,d.researcher, f.hash
              FROM study_members m JOIN auto_files f ON f.id=m.file_id
              LEFT JOIN ({EFFECTIVE_DOCUMENTS}) d ON d.id=m.file_id ORDER BY m.file_id"""
    for row in db.execute(sql):
        item = dict(row)
        item["notes"] = notes.get((row["bag_id"], row["file_id"]), {})
        bags[row["bag_id"]]["members"].append(item)
    return list(bags.values())


def change(db, data):
    op = data.get("op")
    if op == "create":
        try:
            return db.execute("INSERT INTO study_bags(name) VALUES(?)",
                              (text(data, "name", 120, True),)).lastrowid
        except sqlite3.IntegrityError:
            raise Conflict from None
    bid = number(data, "bag_id")
    version = number(data, "version")
    updated = db.execute("UPDATE study_bags SET version=version+1 WHERE id=? AND version=?"
                         " AND (archived=0 OR ?)", (bid, version, op == "restore"))
    if not updated.rowcount:
        raise Conflict
    if op in ("archive", "restore"):
        db.execute("UPDATE study_bags SET archived=? WHERE id=?", (op == "archive", bid))
        return bid
    fid = number(data, "file_id")
    if op == "remove":
        if not db.execute("UPDATE study_members SET included=0 WHERE bag_id=? AND file_id=? AND included=1",
                          (bid, fid)).rowcount:
            raise Conflict
        return bid
    if not db.execute(f"SELECT 1 FROM ({EFFECTIVE_DOCUMENTS}) WHERE id=?", (fid,)).fetchone():
        raise Conflict
    if op == "add":
        db.execute("""INSERT INTO study_members(bag_id,file_id) VALUES(?,?)
                      ON CONFLICT(bag_id,file_id) DO UPDATE SET included=1""", (bid, fid))
    elif op == "note":
        field = text(data, "field", 30)
        if field not in FIELDS:
            raise ValueError("field")
        if not db.execute("UPDATE study_members SET role=? WHERE bag_id=? AND file_id=? AND included=1",
                          (text(data, "role", 64), bid, fid)).rowcount:
            raise Conflict
        db.execute("""INSERT INTO study_notes VALUES(?,?,?,?,?,?)
                      ON CONFLICT(bag_id,file_id,field) DO UPDATE SET
                      value=excluded.value, location=excluded.location, quote=excluded.quote""",
                   (bid, fid, field, text(data, "value", 600),
                    text(data, "location", 300), text(data, "quote", 2000)))
    else:
        raise ValueError("op")
    return bid
