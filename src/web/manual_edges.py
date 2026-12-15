"""人工系谱 JSON 的读写与跨进程互斥。"""

import json
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class EdgeStoreError(Exception):
    """读取或提交失败，可安全返回给客户端。"""


def _year(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int:
        raise ValueError("Invalid year")
    return value


def edge_key(edge):
    if not isinstance(edge, dict):
        raise ValueError("Invalid manual edge")
    source, target = edge.get("source"), edge.get("target")
    if not all(isinstance(v, str) and v.strip() for v in (source, target)):
        raise ValueError("Invalid source or target")
    return source, _year(edge.get("source_year")), target, _year(edge.get("target_year"))


def _reject_constant(value):
    raise ValueError("Invalid JSON number")


def read_edges(path: Path):
    try:
        with path.open(encoding="utf-8") as stream:
            edges = json.load(stream, parse_constant=_reject_constant)
        if not isinstance(edges, list):
            raise ValueError("Expected a list")
        for edge in edges:
            key = edge_key(edge)
            edge["source_year"], edge["target_year"] = key[1], key[3]
            if "confidence" in edge and not isinstance(edge["confidence"], str):
                raise ValueError("Invalid confidence")
        return edges
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError) as exc:
        raise EdgeStoreError("Cannot read manual lineage edges") from exc


_thread_lock = threading.Lock()


@contextmanager
def _write_lock(path):
    # 锁定独立文件；替换数据文件不会改变锁的对象。
    with _thread_lock, path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        # 关闭文件描述符时系统自动释放锁。
        yield


@contextmanager
def _staged_file(path, **options):
    # Windows 要先关闭临时文件句柄，才能原子替换目标。
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".",
                                      delete=False, **options)
    try:
        with tmp:
            yield tmp
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _commit(path, edges):
    with _staged_file(path, mode="w", encoding="utf-8") as dest:
        json.dump(edges, dest, ensure_ascii=False, indent=2, allow_nan=False)
        try:
            old = path.open("rb")
        except FileNotFoundError:
            return
        with old, _staged_file(path.with_suffix(path.suffix + ".bak"), mode="wb") as backup:
            shutil.copyfileobj(old, backup)


def update_edges(path: Path, key, *, remove: bool):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _write_lock(path):
            edges = read_edges(path)
            remaining = [edge for edge in edges if edge_key(edge) != key]
            exists = len(remaining) < len(edges)
            if remove:
                if not exists:
                    return "not_found"
                _commit(path, remaining)
                return "removed"
            if exists:
                return "exists"
            source, source_year, target, target_year = key
            edges.append(dict(source=source, source_year=source_year, target=target,
                              target_year=target_year, relation_type="manual", confidence="候选"))
            _commit(path, edges)
            return "added"
    except (OSError, ValueError, RecursionError) as exc:
        raise EdgeStoreError("Cannot write manual lineage edges") from exc
