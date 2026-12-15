# LabIndex Shiori

[![English](https://img.shields.io/badge/README-English-green)](README.md)
[![中文](https://img.shields.io/badge/README-中文-red)](README.zh.md)

**M22 · 0.22.0** ／ Windows ／ Python 3.11 以上 ／ 日本語・中国語・英語

Shiori は研究室のパソコンや NAS に蓄積された資料を、年度をまたいで探すためのツールです。原本は読み取り専用で扱います。操作画面はこのパソコンの `http://127.0.0.1:5000` で開きます。

- **検索**　SQLite に保存したタイトル、キーワード、抄録、著者名、研究者名、ファイル名が対象です。空白で区切った語がすべて同じ資料に含まれるものを表示します。本文全体やスキャン画像内の文字は検索対象外です。
- **関連資料**　Meilisearch を利用すると、関連する別の候補を探せます。サービスの停止中もローカル検索は使えます。
- **研究者ごとの資料と系譜図**　年度をまたぐ関連候補とその根拠を確認できます。年代の前後や文章の類似だけでは研究の継承を判断できません。
- **資料の整理と確認**　複数の資料をまとめ、出典やメモを残して比較できます。資料チェックでは年の欠落、重複候補、解析状況などを確認できます。同じパスのファイルが差し替わった場合は以前の判断を再確認してください。

## Windows での初回設定

新規に取得したプロジェクトの直下で PowerShell を開きます。既存環境を更新するときは設定ファイルを上書きしないでください。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

1. `config.yaml` の `SCAN_ROOTS` に読み取り可能なフォルダーを指定します。初期設定では直下にある `202403_lab` のような年度別フォルダーを選別します。一般のフォルダーを対象とする場合は `scanner.top_level_year_pattern` に `''` を指定し、除外設定も確認してください。対象形式は PDF、DOCX、PPTX です。
2. ローカル検索だけを使う場合は `meilisearch.enabled` を `false` にします。軽量版では初めから無効です。標準設定は `true` です。ソースから利用する場合、関連資料の検索には Windows 用の互換性のある `meilisearch.exe` をプロジェクト直下に用意します。鍵は環境変数 `MEILI_MASTER_KEY` または非公開のローカル設定で管理します。
3. `Start.bat` で起動し、`Scan.bat` で設定範囲内のフォルダーを選びます。完了後にブラウザーを再読み込みします。終了時は起動ウィンドウで `0` を入力します。`Parse.bat` は登録済みのファイルを再解析するための入口です。

スキャンと再解析では関連の再計算、全体の自動分類、有効な検索サービスへの同期を行います。索引だけを修復するには `.\.venv\Scripts\python.exe -m src.launcher index` を実行します。分類変更は `-m src.main classify` で事前確認し、反映する場合のみ `--apply` を付けます。

## 既存環境の更新

サービスを停止し、設定、SQLite データベース、手動で登録した系譜の `data/manual_lineage_edges.json` をバックアップします。プログラムと依存パッケージを更新したら、スキャンや修正の前に関連ルールの変更を確認します。

```powershell
.\.venv\Scripts\python.exe -m src.main relation --preview
```

差分と照合できなかった手動の選択を確認し、反映してよい場合に限り、表示されたトークン付きのコマンドを実行します。適用前にデータベースのバックアップが作成されます。関連検索を利用する場合は `.\.venv\Scripts\python.exe -m src.launcher index --full` で索引を再構築します。

設定、データベース、書き出したメモは公開しないでください。テストと配布用ファイルの作成方法は [英語版](README.md) を参照してください。

## ライセンス

MIT
