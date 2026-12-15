"""从明确列出的运行文件构建 Windows 分发包；输出路径必须是新文件。"""

import argparse
from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_MODULES = {
    "": ["__init__", "config", "main", "launcher"],
    "database": ["__init__", "schema"],
    "i18n": ["__init__"],
    "indexer": ["__init__", "classifier", "engine", "publication"],
    "overlay": ["__init__", "manager"],
    "parser": ["__init__", "docx_parser", "engine", "path_parser", "pdf_parser",
               "pptx_parser", "front_matter", "reference_extractor", "text_cleaning"],
    "relation": ["__init__", "engine", "direction", "citations", "upgrade"],
    "scanner": ["__init__", "engine", "revisions"],
    "web": ["__init__", "app", "manual_edges", "quality", "search", "studies", "passages"],
}


def build(output, executable, *, source=False, lite=False):
    if source and lite:
        raise ValueError("请选择源码包或轻量运行包")
    files = [
        "README.md", "requirements.txt", "config.example.yaml", "pick_folder.ps1",
        "Start.bat", "Scan.bat", "Parse.bat", "Clear.bat", "scripts/reset_generated.py",
        "src/web/templates/index.html", "src/web/static/js/app.js", "src/web/static/js/citations.js",
        "src/web/static/css/style.css", "src/web/static/js/quality.js", "src/web/static/js/studies.js",
        "locales/ja.json", "locales/zh.json", "locales/en.json",
    ]
    files.extend(name for name in ("README.zh.md", "README.ja.md") if (ROOT / name).is_file())
    for package, modules in RUNTIME_MODULES.items():
        for name in modules:
            files.append((Path("src") / package / (name + ".py")).as_posix())
    if source:
        # 源码交付不继承本地 Git 历史、配置、数据库或外部引擎。
        files.extend([".gitattributes", ".gitignore", "pyproject.toml", "scripts/package_release.py",
                      "scripts/update_researcher.py", "src/parser/cad_parser.py", "src/parser/xlsx_parser.py",
                      "tests/test_web_browser.cjs"])
        files.extend(path.relative_to(ROOT).as_posix() for path in sorted((ROOT / "tests").glob("test_*.py")))
    entries = [(ROOT / name, name) for name in files]
    if not source and not lite:
        entries.append((executable, "meilisearch.exe"))
    for path, name in entries:
        if not path.is_file():
            raise FileNotFoundError(name)
    # x 模式避免覆盖同名包。失败时只清理本次创建的文件。
    with output.open("xb") as target:
        try:
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path, name in entries:
                    target_name = "LabIndex Shiori/" + name
                    if lite and name in ("config.example.yaml", "requirements.txt"):
                        content = path.read_text(encoding="utf-8")
                        if name == "config.example.yaml":
                            key = "meilisearch:\n  enabled: true"
                            if content.count(key) != 1:
                                raise ValueError("无法确认模板中的引擎配置")
                            content = content.replace(key, "meilisearch:\n  enabled: false")
                        else:
                            content = "".join(line for line in content.splitlines(True)
                                              if not line.startswith("meilisearch=="))
                        archive.writestr(target_name, content.encode("utf-8"))
                    else:
                        archive.write(path, target_name)
        except BaseException:
            target.close()
            output.unlink()
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine", type=Path, default=ROOT / "meilisearch.exe")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--lite", action="store_true", help="轻量包，默认关闭引擎并省略其 SDK")
    mode.add_argument("--source", action="store_true", help="源码与测试，不含外部引擎和 Git 历史")
    args = parser.parse_args()
    build(args.output, args.engine, source=args.source, lite=args.lite)
