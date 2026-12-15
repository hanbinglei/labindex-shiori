# LabIndex Shiori

[![中文](https://img.shields.io/badge/README-中文-red)](README.zh.md)
[![日本語](https://img.shields.io/badge/README-日本語-blue)](README.ja.md)

**M22 · 0.22.0** · Windows · Python 3.11+ · Japanese, Chinese and English

Shiori helps a lab find papers across years on a local disk or a read-only NAS. Search for a topic, inspect the matching fields, open the original, and group papers for side-by-side reading. The web interface runs on this computer at `http://127.0.0.1:5000`.

- **Literal search** uses SQLite. Every query term must appear in a single document's saved title, keywords, abstract, authors, researcher name or filename. Arbitrary body text and text inside scanned images are outside the index.
- **Related results** optionally use Meilisearch. You can still search locally when it is offline. The app checks index ownership and revisions before trusting results.
- **Researcher profiles and the graph** show possible connections across academic years. Open a link to check its evidence. Similarity or an earlier date alone cannot establish research succession.
- **Study bags and quality review** support reading notes, source locations, document comparisons, missing years, parsing issues, duplicate candidates and manual corrections. A replacement file at an old path requires review.

## First run on Windows

Run these commands in PowerShell in a fresh checkout or unpacked distribution. Keep an existing `config.yaml` when upgrading.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

1. Set `SCAN_ROOTS` in `config.yaml` to folders you can read. The template selects top-level year folders such as `202403_lab`. For a general folder, set `scanner.top_level_year_pattern` to `''`. The scanner accepts PDF, DOCX and PPTX. Review the excluded folders before starting.
2. For local search only, set `meilisearch.enabled` to `false`. The Lite package already does this. Standard mode defaults to `true`. For a source checkout, supply a compatible Windows `meilisearch.exe` in the project root to use related results. Keep your private key in `MEILI_MASTER_KEY` or the ignored local configuration.
3. Run `Start.bat`, then `Scan.bat` and select a folder within the configured roots. Refresh the browser after scanning. Type `0` in the launcher window to stop. `Parse.bat` retries parsing registered files without discovering new paths.

The daily scan and parse workflows update relations, apply classification across the library and synchronize the enabled search service. To repair only the index, use `.\.venv\Scripts\python.exe -m src.launcher index`. Preview classification separately with `-m src.main classify` and apply it explicitly with `--apply`.

## Upgrade an existing library

Close Shiori and back up your configuration, SQLite database and `data/manual_lineage_edges.json` before replacing program files. Update the Python dependencies. Before scanning or editing, check whether the relation rules need an upgrade.

```powershell
.\.venv\Scripts\python.exe -m src.main relation --preview
```

Review the changes and unmatched manual choices. If acceptable, run the command printed by the preview with its token. Applying the upgrade creates another database backup. With related search enabled, rebuild using `.\.venv\Scripts\python.exe -m src.launcher index --full`. Keep the service local. Database files, exported notes, dumps and private configuration belong outside version control.

## Test and package from source

- Run `python -m unittest discover -s tests`. Set `SHIORI_TEST_MEILI` to the engine executable for isolated integration tests.
- With Node.js, Playwright and `CHROME_BIN` set to Chromium or Chrome, run `node --test tests/test_web_browser.cjs`.
- Run `python scripts/package_release.py Shiori-Lite.zip --lite` for a local-only package or `python scripts/package_release.py Shiori-Source.zip --source` for source and tests. For the standard Windows package, provide the engine and omit both flags. Use a new output filename for each build.

## License

MIT
