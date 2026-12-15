"""核对实际发布到 Meilisearch 的文件集合。只发送库标识和内容摘要，不增加搜索字段。"""

import hashlib
import json


class ForeignIndex(RuntimeError):
    """索引至少有一条记录明确归属于其他资料库。"""


def library_id(conn):
    """每个新建 SQLite 库获得独立标识，备份恢复保留该标识。"""
    return conn.execute("SELECT library_id FROM library_state WHERE id=1").fetchone()[0]


def stamp(conn, documents):
    """把可见文件的有效字段绑定到所属库；顺序、序列化格式不影响摘要。"""
    owner = library_id(conn)
    expected = {}
    for item in documents:
        encoded = json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        item.update(shioriLibrary=owner, shioriRevision=digest)
        expected[item["id"]] = digest
    return expected


def manifest(index, owner):
    """分页读编号和摘要。数目相同也不能证明属于同一库及同一批资料。"""
    actual = {}
    while True:
        page = index.get_documents({"fields": ["id", "shioriLibrary", "shioriRevision"],
                                    "offset": len(actual), "limit": 1000})
        before = len(actual)
        for item in page.results:
            identity = getattr(item, "shioriLibrary", None)
            if identity is not None and identity != owner:
                raise ForeignIndex("该搜索索引属于其他资料库，请核对端口和 index_name。")
            actual[item.id] = getattr(item, "shioriRevision", None) if identity else None
        if len(actual) == page.total:
            return actual
        if len(actual) == before or len(actual) > page.total:
            raise RuntimeError("读取索引清单时资料集合发生变化，请重试。")


def publish(conn, uid, expected, index):
    """验证全部文件后再记录版本并允许调用方清除待同步状态。"""
    if manifest(index, library_id(conn)) != expected:
        raise RuntimeError("索引核对失败，保留待同步状态。")
    encoded = json.dumps(sorted(expected.items())).encode("utf-8")
    conn.execute("""UPDATE library_state SET generation=generation+1, index_uid=?,
                    published_count=?, published_digest=? WHERE id=1""",
                 (uid, len(expected), hashlib.sha256(encoded).hexdigest()))
