"""
LabIndex Shiori — 扫描引擎（只读增量扫描）

=== 硬约束 ===
1. 只读强制：所有文件操作用 open(path, 'rb') 只读，绝不写 NAS
2. 路径护栏：每个文件在处理前校验是否在 SCAN_ROOTS 范围内
3. fail-safe：单文件失败只跳过不中断，NAS 断连优雅退出
4. mtime+size 预筛优化：先比对，不变则跳过 hash 计算
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

from src.config import AppConfig

logger = logging.getLogger(__name__)

# -----------------------------------------------------------
# 常量
# -----------------------------------------------------------
_HASH_BUF_SIZE = 65536       # 64KB 缓冲区，大文件高效 hash
_PROGRESS_INTERVAL = 50      # 每处理 N 个文件输出一次进度


class ScanStats:
    """扫描统计（线程安全、仅主线程读写）"""

    __slots__ = (
        "total_found", "total_new", "total_changed",
        "total_unchanged", "total_deleted", "total_skipped",
        "total_errors", "start_time",
    )

    def __init__(self):
        self.total_found = 0
        self.total_new = 0
        self.total_changed = 0
        self.total_unchanged = 0
        self.total_deleted = 0
        self.total_skipped = 0
        self.total_errors = 0
        self.start_time = time.time()

    @property
    def elapsed(self) -> str:
        """返回人类可读的运行时间"""
        t = time.time() - self.start_time
        if t < 60:
            return f"{t:.1f}s"
        return f"{t // 60:.0f}m{t % 60:.0f}s"


class ScannerEngine:
    """
    扫描引擎

    用法:
        config = AppConfig.load()
        engine = ScannerEngine(config)
        stats = engine.scan_incremental()   # 增量
        stats = engine.scan_full()          # 全量
    """

    def __init__(self, config: AppConfig, selected_root: Optional[str] = None):
        self.config = config
        self.selected_root = os.path.abspath(selected_root) if selected_root else None
        self.stats = ScanStats()

        # 已扫描的文件路径集合（用于检测删除）
        self._seen_paths: Set[str] = set()

        # 数据库连接（在 _run_scan 中打开，_process_file 复用）
        self._conn: Optional[sqlite3.Connection] = None

        # 当前遍历的根目录索引
        self._current_root_idx: int = 0

    # ============================================================
    # 公开接口
    # ============================================================

    def scan_incremental(self) -> ScanStats:
        """
        增量扫描：比对 mtime+size，未变则跳过 hash
        首次全量扫描（DB 无记录时）等价于全量扫描的行为
        """
        self._reset()
        self._print("🔍 增量扫描开始")
        return self._run_scan(force_rehash=False)

    def scan_full(self) -> ScanStats:
        """
        全量扫描：强制重新计算所有文件的 hash
        """
        self._reset()
        self._print("🔍 全量扫描开始")
        return self._run_scan(force_rehash=True)

    # ============================================================
    # 内部：扫描主流程
    # ============================================================

    def _reset(self) -> None:
        """重置扫描状态"""
        self.stats = ScanStats()
        self._seen_paths.clear()
        self._conn = None
        self._current_root_idx = 0

    def _run_scan(self, force_rehash: bool) -> ScanStats:
        """
        扫描主循环

        Args:
            force_rehash: True=强制全量hash / False=mtime+size预筛跳过

        Raises:
            OSError: NAS 断连等严重错误，优雅退出
        """
        db_path = self.config.database.path
        self._conn = sqlite3.connect(db_path, timeout=60)
        self._conn.row_factory = sqlite3.Row

        try:
            # 加载数据库现有记录（path → record 字典）
            self._conn.execute("BEGIN IMMEDIATE")
            db_records = self._load_db_records()
            complete_roots = []

            # 遍历每个 SCAN_ROOT
            for root_idx, root, apply_year_filter in self._scan_scopes():
                self._current_root_idx = root_idx
                self._print(f"\n📂 扫描目录 [{root_idx}]: {root}")
                if apply_year_filter:
                    self._print(f"   仅遍历一级目录名匹配 {self._top_filter().pattern} 的目录")

                # 检查根目录是否可访问
                if not os.path.isdir(root):
                    self._print(f"   ❌ 无法访问: {root}（路径不存在或无权限）", err=True)
                    self.stats.total_errors += 1
                    continue

                # 递归遍历
                errors = self.stats.total_errors
                self._walk_root(root, root_idx, db_records, force_rehash, apply_year_filter)
                if self.stats.total_errors == errors and os.path.isdir(root):
                    complete_roots.append((os.path.abspath(root), apply_year_filter))
                else:
                    self._print(f"   根目录未完整扫描，保留历史文件状态: {root}", err=True)

            self._detect_deletions(db_records, complete_roots)

            # 提交事务
            self._conn.commit()

            # 输出报告
            self._print_summary()
            return self.stats

        except (OSError, ConnectionError, PermissionError) as e:
            # NAS 断连等严重错误 → 回滚 + 优雅退出
            self._conn.rollback()
            self._print(f"\n❌ 严重错误: {e}", err=True)
            self._print(
                "   扫描中断，请检查 NAS 连接后重试。"
                "数据库未写入增量数据。",
                err=True,
            )
            raise
        finally:
            if self._conn:
                self._conn.close()
                self._conn = None

    def _scan_scopes(self):
        """年度规则相对于配置的资料总目录；选择子目录时保持同一过滤范围。"""
        pattern = self._top_filter()
        if self.selected_root is None:
            return [(i, root, bool(pattern) and not pattern.match(os.path.basename(os.path.normpath(root))))
                    for i, root in enumerate(self.config.scan_roots)]

        selected = self.selected_root
        parents = [(i, os.path.abspath(root)) for i, root in enumerate(self.config.scan_roots)
                   if self._is_path_in_scope(selected, root)]
        if not parents:
            # --root 也可显式指定独立资料目录，保留原有单独扫描入口。
            return [(0, selected, bool(pattern) and not pattern.match(os.path.basename(selected)))]
        idx, parent = max(parents, key=lambda pair: len(pair[1]))
        at_parent = os.path.normcase(parent) == os.path.normcase(selected)
        parent_filters_years = bool(pattern) and not pattern.match(os.path.basename(parent))
        if at_parent:
            return [(idx, selected, parent_filters_years)]
        parts = os.path.relpath(selected, parent).split(os.sep)
        if parent_filters_years:
            if not pattern.match(parts[0]):
                raise ValueError(f"所选目录超出配置的年度范围：{selected}")
        if any(self._should_exclude(part) or self._should_skip_data_dir(part) for part in parts):
            raise ValueError(f"所选目录在配置的排除范围内：{selected}")
        return [(idx, selected, False)]

    def filter_scoped_records(self, rows):
        """为选目录解析筛出本次扫描覆盖的历史记录，无需访问原件。"""
        scopes = self._scan_scopes()
        return [row for row in rows if any(
            self._covers_file(row["path"], row["extension"], root, filter_year)
            for _, root, filter_year in scopes
        )]

    def _covers_file(self, path, extension, root, filter_year):
        if extension not in self.config.scanner.supported_extensions or not self._is_path_in_scope(path, root):
            return False
        dirs = os.path.relpath(path, root).split(os.sep)[:-1]
        if filter_year and (not dirs or not self._top_filter().match(dirs[0])):
            return False
        return not any(self._should_exclude(d) or self._should_skip_data_dir(d) for d in dirs)

    def _walk_root(
        self,
        root: str,
        root_idx: int,
        db_records: Dict[str, dict],
        force_rehash: bool,
        apply_year_filter: bool,
    ) -> None:
        """递归遍历一个扫描根目录，支持两层目录过滤"""
        root = os.path.abspath(root)

        top_re = self._top_filter() if apply_year_filter else None

        def read_error(exc: OSError):
            self.stats.total_errors += 1
            self._print(f"   无法遍历目录: {exc}", err=True)

        for dirpath, dirnames, filenames in os.walk(root, onerror=read_error):
            if top_re and dirpath == root:
                dirnames[:] = [d for d in dirnames if top_re.match(d)
                               and not self._should_exclude(d) and not self._should_skip_data_dir(d)]
                if not dirnames:
                    self._print("   未找到匹配的顶层目录，跳过删除判定", err=True)
                    self.stats.total_errors += 1
                continue
            dirnames[:] = [
                d for d in dirnames
                if not self._should_exclude(d) and not self._should_skip_data_dir(d)
            ]
            for filename in filenames:
                self._process_file(os.path.join(dirpath, filename), root, root_idx,
                                   db_records, force_rehash)

    def _top_filter(self):
        pattern = self.config.scanner.top_level_year_pattern
        if pattern:
            try:
                return re.compile(pattern)
            except re.error:
                return re.compile(r"^\d{6}_")
        return None

    # ============================================================
    # 路径范围护栏
    # ============================================================

    @staticmethod
    def _is_path_in_scope(full_path: str, root: str) -> bool:
        """
        校验文件路径是否在 SCAN_ROOT 范围内
        按路径组件比较，支持驱动器根目录、大小写和 UNC。
        """
        try:
            path = os.path.normcase(os.path.abspath(full_path))
            base = os.path.normcase(os.path.abspath(root))
            return os.path.commonpath((path, base)) == base
        except (ValueError, OSError):
            return False

    # ============================================================
    # 排除目录判断
    # ============================================================

    def _should_exclude(self, dir_name: str) -> bool:
        """检查目录名是否在排除列表中"""
        name = os.path.normcase(dir_name)
        return any(name == os.path.normcase(item) for item in self.config.scanner.exclude_dirs)

    def _should_skip_data_dir(self, dir_name: str) -> bool:
        """
        检查目录名是否匹配数据目录跳过规则
        去掉圈数字前缀后，匹配 skip_data_dir_patterns 中的模式
        """
        patterns = self.config.scanner.skip_data_dir_patterns
        if not patterns:
            return False
        # 去掉开头的圈数字标记（①②③④⑤等）
        stripped = re.sub(r"^[①②③④⑤⑥⑦⑧⑨⑩]+", "", dir_name).strip()
        for pat in patterns:
            if re.search(pat, stripped, re.IGNORECASE if os.name == "nt" else 0):
                return True
        return False

    # ============================================================
    # 单文件处理
    # ============================================================

    def _process_file(
        self,
        full_path: str,
        root: str,
        root_idx: int,
        db_records: Dict[str, dict],
        force_rehash: bool,
    ) -> None:
        """
        处理单个文件

        流程:
            路径护栏 → 扩展名白名单 → 稳定期检查 → mtime+size 预筛 → hash → 分类
            fail-safe: 任何异常只跳过该文件不中断整体

        只读保障:
            - 只用 os.stat（只读元数据）
            - 只用 open(path, 'rb') 读文件内容
            - 绝不写 NAS 路径
        """
        # --- 1. 路径范围护栏 ---
        if not self._is_path_in_scope(full_path, root):
            self.stats.total_skipped += 1
            return

        self.stats.total_found += 1
        path_key = os.path.normcase(full_path)
        if path_key in self._seen_paths:
            return
        self._seen_paths.add(path_key)

        try:
            # --- 2. 只读 stat 获取文件信息 ---
            stat_info = os.stat(full_path)
            file_size = stat_info.st_size
            mtime = stat_info.st_mtime
            filename = os.path.basename(full_path)
            extension = os.path.splitext(full_path)[1].lower()

            # --- 3a. 扩展名白名单过滤 ---
            # 不在 supported_extensions 中的文件直接跳过（不索引）
            if extension not in self.config.scanner.supported_extensions:
                self.stats.total_skipped += 1
                return

            # --- 3b. Office 临时文件过滤 ---
            # ~$ 开头的文件是 Office 打开时生成的锁文件，非真实文档
            if filename.startswith("~$") or "~$" in filename:
                self.stats.total_skipped += 1
                return

            # --- 3c. 稳定期检查：跳过正在写入的文件 ---
            # 如果文件的 mtime 距今不足 stable_threshold_sec 秒，
            # 说明可能正在被写入，跳过到下一次扫描
            now = time.time()
            age = now - mtime
            if 0 <= age < self.config.scanner.stable_threshold_sec:
                logger.info(
                    "跳过可能未写完的文件 [%s] (mtime=%.1fs ago, 阈值=%ds)",
                    full_path, age, self.config.scanner.stable_threshold_sec,
                )
                self.stats.total_skipped += 1
                return

            # --- 4. 查询数据库历史记录 ---
            db_rec = db_records.get(path_key)

            if db_rec is None:
                # === 新增文件 ===
                file_hash = self._hash_file(full_path)
                self._insert_file(full_path, filename, extension, file_size, mtime, file_hash, root_idx)
                self.stats.total_new += 1

            elif db_rec["status"] == "deleted":
                # 回到相同路径时更新原行，保留人工数据引用的 ID。
                new_hash = self._hash_file(full_path)
                self._update_file(db_rec["path"], file_size, mtime, new_hash)
                self.stats.total_changed += 1

            elif force_rehash:
                # === 全量模式：强制重新计算 hash ===
                new_hash = self._hash_file(full_path)
                if new_hash != db_rec["hash"]:
                    self._update_file(db_rec["path"], file_size, mtime, new_hash)
                    self.stats.total_changed += 1
                else:
                    # hash 未变，只更新时间戳
                    self._update_file_touch(db_rec["path"], mtime)
                    self.stats.total_unchanged += 1

            else:
                # === 增量模式：mtime+size 预筛 ===
                # 关键优化：mtime 和 size 都没变 → 跳过 hash 计算
                if (mtime == db_rec["mtime"]) and (file_size == db_rec["file_size"]):
                    self.stats.total_unchanged += 1
                else:
                    # mtime 或 size 变了 → 需要重新 hash
                    new_hash = self._hash_file(full_path)
                    if new_hash != db_rec["hash"]:
                        self._update_file(db_rec["path"], file_size, mtime, new_hash)
                        self.stats.total_changed += 1
                    else:
                        # 内容没变但 mtime 变了（touch、copy 等操作）
                        self._update_file_touch(db_rec["path"], mtime)
                        self.stats.total_unchanged += 1

            # --- 4. 进度输出 ---
            if self.stats.total_found % _PROGRESS_INTERVAL == 0:
                self._print(
                    f"  ⏳ 已处理 {self.stats.total_found} 个文件"
                    f"（新增 {self.stats.total_new} / "
                    f"变更 {self.stats.total_changed}）"
                )

        except Exception as e:
            # fail-safe：单个文件失败只跳过，不中断扫描
            logger.warning("跳过文件 [%s]: %s", full_path, e)
            self.stats.total_errors += 1
            self.stats.total_skipped += 1

    # ============================================================
    # SHA256 只读 hash
    # ============================================================

    @staticmethod
    def _hash_file(file_path: str) -> str:
        """
        以只读方式计算文件 SHA256

        只读保障：
            - open(path, 'rb') 只读模式
            - 不创建、不修改任何文件

        Args:
            file_path: 文件绝对路径

        Returns:
            小写十六进制 SHA256 字符串
        """
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(_HASH_BUF_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()

    # ============================================================
    # 删除检测
    # ============================================================

    def _detect_deletions(self, db_records: Dict[str, dict], complete_roots: List[Tuple[str, bool]]) -> None:
        """只在完整遍历、过滤规则覆盖且再次确认缺失时，将原行标记为删除。"""
        for key, rec in db_records.items():
            if rec["status"] != "active" or key in self._seen_paths:
                continue
            path = rec["path"]
            for root, apply_year_filter in complete_roots:
                if not self._covers_file(path, rec["extension"], root, apply_year_filter):
                    continue
                try:
                    os.stat(path)
                except FileNotFoundError:
                    # 即使遍历成功，复核时根也可能已断线。
                    if os.path.isdir(root):
                        self._conn.execute("UPDATE auto_files SET status='deleted' WHERE path=?", (path,))
                        self.stats.total_deleted += 1
                except OSError as exc:
                    self.stats.total_errors += 1
                    self._print(f"   无法确认文件状态: {exc}", err=True)
                break

    # ============================================================
    # 数据库操作
    # ============================================================

    def _load_db_records(self) -> Dict[str, dict]:
        """
        加载现有及已删除文件的 DB 记录（path → dict）
        用于快速比对和删除检测

        注意：一次性加载全部记录到内存。
        当前量级（数千文件）完全可行；若未来扩展到数万级以上，
        可改为分批查询或 SQLite 临时表。
        """
        cursor = self._conn.execute(
            "SELECT path, filename, extension, file_size, mtime, hash, status "
            "FROM auto_files WHERE status IN ('active', 'deleted')"
        )
        return {os.path.normcase(row["path"]): dict(row) for row in cursor.fetchall()}

    def _insert_file(
        self,
        path: str,
        filename: str,
        extension: str,
        file_size: int,
        mtime: float,
        file_hash: str,
        root_idx: int,
    ) -> None:
        """插入新文件记录"""
        now = datetime.now().isoformat()
        self._conn.execute(
            """
            INSERT INTO auto_files
                (path, filename, extension, file_size, mtime, hash,
                 status, scan_root_index, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
            """,
            (path, filename, extension, file_size, mtime, file_hash,
             root_idx, now, now),
        )

    def _update_file(
        self,
        path: str,
        file_size: int,
        mtime: float,
        file_hash: str,
    ) -> None:
        """内容变化时分离新旧版本，相同内容恢复原有身份。"""
        from src.scanner.revisions import register_change
        register_change(self._conn, path, file_size, mtime, file_hash, datetime.now().isoformat())

    def _update_file_touch(self, path: str, mtime: float) -> None:
        """仅更新时间戳（hash 未变时使用）"""
        now = datetime.now().isoformat()
        self._conn.execute(
            "UPDATE auto_files SET mtime=?, last_seen=? WHERE path=?",
            (mtime, now, path),
        )

    # ============================================================
    # 输出
    # ============================================================

    def _print(self, msg: str, end: str = "\n", err: bool = False) -> None:
        """统一输出（默认 stdout，err=True 走 stderr）"""
        fp = sys.stderr if err else sys.stdout
        print(msg, end=end, file=fp, flush=True)

    def _print_summary(self) -> None:
        """输出扫描总结"""
        s = self.stats
        self._print("")
        self._print("=" * 50)
        self._print("📊 扫描完成")
        self._print(f"   总文件数:     {s.total_found}")
        self._print(f"   ├ 新增:       {s.total_new}")
        self._print(f"   ├ 变更:       {s.total_changed}")
        self._print(f"   ├ 未变化:     {s.total_unchanged}")
        self._print(f"   ├ 删除:       {s.total_deleted}")
        self._print(f"   └ 跳过:       {s.total_skipped}（错误: {s.total_errors}）")
        self._print(f"   耗时:         {s.elapsed}")
        self._print("=" * 50)
