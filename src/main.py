#!/usr/bin/env python3
"""
LabIndex Shiori — 松尾研究室 研究资料横断检索系统
入口文件

用法:
    python -m src.main --help
    python -m src.main init                      (M1)
    python -m src.main scan --full                (M2)
    python -m src.main parse                      (M3)
    python -m src.main index --full               (M4)
    python -m src.main overlay correct ...         (M5)
    python -m src.main serve                      (M6)
    python -m src.main relation                   (M10)

CLI 命令逐步在后续里程碑中实现。
"""
from __future__ import annotations

import argparse
import sys


def cmd_scan(args: argparse.Namespace) -> None:
    """扫描命令入口"""
    from src.config import get_config
    from src.scanner.engine import ScannerEngine

    config = get_config()

    engine = ScannerEngine(config, selected_root=args.root)

    from src.database.schema import init_database
    init_database(config.database.path)

    stats = engine.scan_full() if args.full else engine.scan_incremental()
    if stats.total_errors:
        raise SystemExit(1)


def cmd_parse(args: argparse.Namespace) -> None:
    """解析命令入口"""
    from src.config import get_config
    from src.parser.engine import ParserEngine

    config = get_config()

    from src.database.schema import init_database
    init_database(config.database.path)

    engine = ParserEngine(config, selected_root=args.root)
    stats = engine.parse_all() if args.force else engine.parse_pending()
    if stats["errors"] or stats["skipped"]:
        raise SystemExit(1)


def cmd_classify(args: argparse.Namespace) -> None:
    """单独预览或应用分类规则，不访问搜索引擎。"""
    from src.config import get_config
    from src.indexer.classifier import classify_all

    from pathlib import Path
    cfg = get_config()
    if not Path(cfg.database.path).is_file():
        raise SystemExit("请先初始化并解析资料。")
    stats = classify_all(cfg, preview=not args.apply)
    label = "已更新" if args.apply else "预计更新"
    print(f"{label} {stats['changed']} 份 | 有分类 {stats['classified']} | 未分类 {stats['unclassified']}")


def cmd_index(args: argparse.Namespace) -> None:
    """仅发布已保存的有效文档。"""
    from src.config import get_config
    from src.database.schema import init_database
    from src.indexer.engine import IndexerEngine

    config = get_config()
    if not config.meilisearch.enabled:
        raise SystemExit("相关检索已关闭，无需建索引。")
    init_database(config.database.path)
    engine = IndexerEngine(config)
    if args.full:
        engine.index_all()
    else:
        engine.index_incremental()


def cmd_overlay(args: argparse.Namespace) -> None:
    """Overlay 人工纠错入口"""
    import json
    from src.config import get_config
    from src.overlay.manager import OverlayManager

    config = get_config()
    from src.database.schema import init_database
    init_database(config.database.path)
    mgr = OverlayManager(config)

    if args.action == "correct":
        result = mgr.correct(args.file_id, args.field, args.value)
    elif args.action == "exclude":
        result = mgr.exclude(args.file_id, args.reason)
    elif args.action == "include":
        result = mgr.include(args.file_id)
    elif args.action == "relation-add":
        result = mgr.add_relation(args.file_id_a, args.file_id_b,
                                   getattr(args, "type", "related"), args.note)
    elif args.action == "relation-remove":
        result = mgr.remove_relation(args.relation_id)
    elif args.action == "show":
        result = mgr.show(args.file_id)
    elif args.action == "status":
        result = mgr.status()
    else:
        result = {"status": "error", "message": f"未知操作: {args.action}"}

    print(json.dumps(result, ensure_ascii=False, indent=2))

    if result.get("status") == "error":
        raise SystemExit(1)

    # 操作成功后提示重索引
    if config.meilisearch.enabled and result.get("status") == "ok" and args.action in ("correct", "exclude", "include"):
        print("\n💡 提示: 运行 'python -m src.main index' 将变更推送到 Meilisearch 检索")


def cmd_relation(args: argparse.Namespace) -> None:
    """M10: 关联推算命令入口"""
    from src.config import get_config
    from src.database.schema import init_database
    from src.relation.engine import RelationEngine

    config = get_config()
    from src.relation import upgrade
    if args.preview:
        import json
        report = upgrade.preview(config)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print("预演未改库。核对后使用相同配置运行 relation --apply-upgrade " + report["token"])
        return
    init_database(config.database.path)
    if args.apply_upgrade:
        try:
            report, backup = upgrade.apply(config, args.apply_upgrade)
        except ValueError as error:
            raise SystemExit(str(error))
        print(report)
        print(f"升级完成。升级前备份 {backup}")
        return
    engine = RelationEngine(config)
    try:
        stats = engine.calculate_all()
    except upgrade.UpgradeRequired as error:
        raise SystemExit(str(error))

    if args.show:
        relations = engine.get_all_relations()
        print(f"\n共 {len(relations)} 条关联：")
        for r in relations:
            src_t = (r['source_title'] or '?')[:30]
            tgt_t = (r['target_title'] or '?')[:30]
            # 文件对在库中按 ID 排序，只有证据明确时才输出引文方向。
            separator = {"cites": "→", "cited_by": "←"}.get(r.get("direction"), "—")
            print(f"  [{r['relation_type']}|{r['confidence']}] "
                  f"ID{r['source_file_id']} {separator} ID{r['target_file_id']} "
                  f"({src_t} {separator} {tgt_t})")


def cmd_serve(args: argparse.Namespace) -> None:
    """启动 Web UI"""
    print("🌐 LabIndex Shiori Web UI を起動しています...")
    print("   http://127.0.0.1:5000")
    print("   Ctrl+C で停止\n")

    from src.config import get_config
    from src.database.schema import init_database
    from src.web import app as web
    config = get_config()
    init_database(config.database.path)
    web._config = config
    web.app.run(host="127.0.0.1", port=5000, debug=False)


def cmd_init(args: argparse.Namespace) -> None:
    """初始化数据库"""
    from src.database.schema import init_database
    from src.config import get_config

    config = get_config()
    init_database(config.database.path)
    print(f"✓ 数据库已初始化: {config.database.path}")
    print(f"  扫描根目录: {len(config.scan_roots)} 个")
    for i, root in enumerate(config.scan_roots):
        print(f"    [{i}] {root}")
    print(f"  大主题: {len(config.topics)} 个")
    for topic in config.topics:
        print(f"    - {topic.name} ({len(topic.subtopics)} 子主题)")
    print(f"  默认语言: {config.i18n.default_language}")


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器"""
    parser = argparse.ArgumentParser(
        prog="labindex-shiori",
        description="LabIndex Shiori — 研究资料横断检索系统",
    )
    parser.add_argument(
        "--config", default=None,
        help="配置文件路径（默认自动搜索 config.yaml）",
    )

    subparsers = parser.add_subparsers(dest="command", help="可用命令")

    # init
    subparsers.add_parser("init", help="初始化数据库")

    # scan
    scan_parser = subparsers.add_parser("scan", help="扫描文件（增量/全量）")
    scan_parser.add_argument("--root", type=str, default=None,
                             help="指定扫描根目录（覆盖 config.yaml 的 SCAN_ROOTS，不持久化）")
    scan_mode = scan_parser.add_mutually_exclusive_group()
    scan_mode.add_argument("--incremental", action="store_true", dest="incremental",
                           help="增量扫描（默认，只处理变更文件）")
    scan_mode.add_argument("--full", action="store_true", dest="full",
                           help="全量扫描（强制重新计算所有文件 hash）")
    scan_parser.set_defaults(incremental=False, full=False)

    # parse
    parse_parser = subparsers.add_parser("parse", help="解析文件元数据（新增/变更/强制）")
    parse_parser.add_argument("--root", help="只解析所选目录内的文件")
    parse_parser.add_argument("--force", action="store_true", dest="force",
                              help="强制重新解析所有文件")

    classify = subparsers.add_parser("classify", help="预览全库自动分类变化")
    classify.add_argument("--apply", action="store_true", help="写入分类变化，不更新索引")

    # index
    index_parser = subparsers.add_parser("index", help="仅更新 Meilisearch 索引")
    index_parser.add_argument("--full", action="store_true", dest="full",
                              help="全量重建索引（成功后切换）")

    # overlay
    overlay_parser = subparsers.add_parser("overlay", help="人工纠错（overlay 操作）")
    overlay_sub = overlay_parser.add_subparsers(dest="action", help="overlay 操作")

    p_correct = overlay_sub.add_parser("correct", help="修正字段值")
    p_correct.add_argument("--file-id", type=int, required=True, help="文件 ID")
    p_correct.add_argument("--field", required=True,
                           choices=["title", "keywords", "year", "subtopic", "researcher"],
                           help="字段名")
    p_correct.add_argument("--value", required=True, help="修正值")

    p_exclude = overlay_sub.add_parser("exclude", help="从检索中排除文件")
    p_exclude.add_argument("--file-id", type=int, required=True, help="文件 ID")
    p_exclude.add_argument("--reason", default="", help="排除原因")

    p_include = overlay_sub.add_parser("include", help="恢复被排除的文件")
    p_include.add_argument("--file-id", type=int, required=True, help="文件 ID")

    p_rel_add = overlay_sub.add_parser("relation-add", help="添加关联关系")
    p_rel_add.add_argument("--file-id-a", type=int, required=True, help="文件 A ID")
    p_rel_add.add_argument("--file-id-b", type=int, required=True, help="文件 B ID")
    p_rel_add.add_argument("--type", default="related",
                           choices=["related", "cites", "cited_by"], help="关联类型")
    p_rel_add.add_argument("--note", default="", help="备注")

    p_rel_rm = overlay_sub.add_parser("relation-remove", help="删除关联关系")
    p_rel_rm.add_argument("--relation-id", type=int, required=True, help="关联 ID")

    p_show = overlay_sub.add_parser("show", help="查看指定文件的 overlay 状态")
    p_show.add_argument("--file-id", type=int, required=True, help="文件 ID")
    overlay_sub.add_parser("status", help="查看全局 overlay 统计")

    # relation (M10)
    rel_parser = subparsers.add_parser("relation", help="M10: 研究关联推算")
    mode = rel_parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="只在副本中计算关联差异")
    mode.add_argument("--apply-upgrade", metavar="TOKEN", help="备份并应用已预演的关联更新")
    rel_parser.add_argument("--show", action="store_true", help="显示推算结果")

    # serve
    subparsers.add_parser("serve", help="启动 Web UI（M6 实现）")

    return parser


def main() -> None:
    """主入口"""
    from src.config import reload_config

    parser = build_parser()
    args = parser.parse_args()
    try:
        reload_config(args.config)
    except (FileNotFoundError, ValueError) as exc:
        parser.exit(1, f"配置错误：{exc}\n")

    if args.command == "init":
        cmd_init(args)
    elif args.command == "scan":
        cmd_scan(args)
    elif args.command == "parse":
        cmd_parse(args)
    elif args.command == "classify":
        cmd_classify(args)
    elif args.command == "index":
        cmd_index(args)
    elif args.command == "overlay":
        cmd_overlay(args)
    elif args.command == "relation":
        cmd_relation(args)
    elif args.command == "serve":
        cmd_serve(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
