[English](README.md) | 日本語

# zilpych

`zilpy` が ZIL から生成した Python ゲーム（`zilpy/<game>`）を、**Z-machine 実行バイナリ（`.z3` / `.z4`）** または **Glulx 実行バイナリ（`.ulx`）** へ変換・ビルドするトランスコンパイラ **zilpych** です。

`zilpy/` 配下のゲームソースは変更せず、そのまま入力として読み込みます。

---

## 3 つのバックエンド

コンパイラ・アセンブラ・インタプリタの実行ファイルは **リポジトリに同梱していません**。各自でダウンロードして所定のフォルダに配置してください（[前提環境と外部ツール](#前提環境と外部ツール) を参照）。

| バックエンド | 出力形式 | 必要な外部ツール（各自で用意） | 特徴・位置づけ |
|---|---|---|---|
| **ZAP (`--zap`)** | `.zap` → `.z3` / `.z4` | `zapf.exe`（`zilf\bin\`） + `dfrotz.exe` | **Z-machine ネイティブ**。Inform 6 を経由せず ZAP アセンブリを直接出力するため、V3 の 255 オブジェクト / 31 プロパティ / 240 グローバルや V4 の上限をフルに利用可能。`zapf -A` で 96 個の abbreviation を自動最適化。 |
| **Glulx (`--glulx`)** | `.inf` → `.ulx` | `inform6.exe` + `glulxe.exe`（`inform6\bin\`） | **Z-machine のサイズ上限なし**。Z-machine メモリを模した `zr_mem` 配列と `ZilGlulx.h` を使う。 |
| **Inform 6 V3（既定）** | `.inf` → `.z3` | `inform6.exe` + `dfrotz.exe`（`inform6\bin\`） + `patch.py` | 先行実装。128 KB に収まるタイトル（`zork1`〜`3`）のみ対応。 |

---

## 前提環境と外部ツール

- **Python 3**（`python` コマンドが `PATH` に通っていること）
- **外部ツールチェーンは `zilpych` に同梱していません。** 各自で以下からダウンロードし、`inform6\bin\` および `zilf\bin\` フォルダを作成して配置してください。
  - **Inform 6** → `inform6\bin\inform6.exe` に配置: https://github.com/DavidKinder/Inform6
  - **Frotz / Dumb Frotz** → `inform6\bin\dfrotz.exe` に配置: https://github.com/DavidGriffith/frotz
  - **Glulxe**（CheapGlk 版）→ `inform6\bin\glulxe.exe` に配置: https://github.com/erkyrath/glulxe / https://github.com/erkyrath/cheapglk
  - **ZILF**（1.10.0 で検証）→ `zilf\bin\zapf.exe` に配置: https://foss.heptapod.net/zilf/zilf

---

## ディレクトリ構成

```text
zilpych/
├── zilpy/                 # [同梱] 入力: zilpy が生成した Python ゲーム群（zork1, zork2, zork3・無改変）
├── zilpych/               # [同梱] トランスコンパイラ本体
│   ├── __main__.py        # CLI (--zap / --glulx / --merge / --det-random / --trace / --lint)
│   ├── build.py           # ビルドパイプライン (zapf / inform6 / patch.py / --lint)
│   ├── split.py           # モジュール単位の出力ファイル (Include / .INSERT) と --merge
│   ├── game.py            # Python AST 読み取り + zilrt ランタイム語彙取得
│   ├── gen_zap.py         # ZAP バックエンド全体生成 (V3 / V4 自動判定)
│   ├── emit_zap.py        # Python AST → ZAP 命令列コンパイラ
│   ├── genx.py            # Glulx バックエンド全体生成 (zr_mem)
│   ├── ZilGlulx.h         # Glulx 実行時ヘルパー
│   ├── gen.py             # Inform 6 V3 バックエンド全体生成
│   ├── emit_code.py       # Python AST → Inform 6 コンパイラ
│   ├── builtins.py        # ZIL 組み込み → Inform 6 写像
│   ├── ZilInform.h        # Inform 6 V3 実行時ヘルパー
│   └── patch.py           # Inform 6 V3 辞書パッチ
├── inform6/               # [未同梱: 各自で作成]
│   ├── bin/               # ダウンロードした inform6.exe, dfrotz.exe, glulxe.exe を配置
│   ├── src/               # Inform 6 V3 ソースの出力先
│   └── build/             # ビルド済みストーリーの出力先 (zap/, gx/ 等)
└── zilf/                  # [未同梱: 各自で作成]
    └── bin/               # ダウンロードした zapf.exe を配置
```

---

## 使い方

以下のコマンドを実行する前に、出力先フォルダ（`inform6\build\zap`、`inform6\build\gx`、`inform6\src` 等）を作成するか、`-o` で任意の出力先を指定してください。

### 1. ZAP バックエンド（ネイティブ `.z3` / `.z4`）

```powershell
# 単体ビルド（--lint で詳細な進捗・上限チェック・サイズ内訳を表示）
python -m zilpych zilpy\zork1 -o inform6\build\zap\zork1.zap --zap --lint
python -m zilpych.build --zap --lint inform6\build\zap\zork1.zap inform6\build\zap\zork1.z3

# dfrotz で実行
.\inform6\bin\dfrotz.exe -p inform6\build\zap\zork1.z3
```

### 2. Glulx バックエンド（`.ulx`）

```powershell
python -m zilpych zilpy\zork1 -o inform6\build\gx\zork1.inf --glulx --lint
python -m zilpych.build --glulx --lint inform6\build\gx\zork1.inf inform6\build\gx\zork1.ulx
.\inform6\bin\glulxe.exe inform6\build\gx\zork1.ulx
```

### 3. Inform 6 V3 バックエンド（`.z3`）

```powershell
python -m zilpych zilpy\zork1 -o inform6\src\zork1.inf --lint
python -m zilpych.build --lint inform6\src\zork1.inf inform6\build\zork1.z3
```

### 4. 出力ファイル（Python ファイルごと）と `--merge`

既定では、ゲームの Python ファイルごとにルーチンを別ファイルに出力します。出力が元の Python ソースと 1 対 1 に対応します。
`-o inform6\src\zork1.inf` の場合は次のとおりです。

```text
inform6\src\zork1.inf           # メイン: 属性・オブジェクト・テーブル・辞書・zr_* ヘルパーと Include
inform6\src\zork1\gverbs.inf    # zilpy\zork1\gverbs.py のルーチン
inform6\src\zork1\gparser.inf   # … ファイルごとに 1 つ (zork1 は 8 ファイル)
```

- Inform 6 (V3 / Glulx) は `Include "zork1/gverbs.inf";` で、ZAP (`zork1\gverbs.zap`) は `.INSERT` で読み込みます。
- オブジェクト・テーブル・辞書と生成されるヘルパーはゲーム全体から作るので、メインファイルに残ります。
- `--merge` を付けると従来どおり 1 ファイルに出力します。どちらでも、できるストーリーファイルはバイト単位で同じです。
- `zilpych.build` は `.inf` のあるフォルダを Inform の `+include_path` に加え、`zapf` を `.zap` のあるフォルダで実行します
  (zapf は `.INSERT` のパスを作業フォルダから探します)。メインファイルと `<出力名>\` フォルダは同じ場所に置いてください。
- V4 以上の ZAP では、各モジュールファイルの先頭にメインと同じ `.NEW` 行を入れます。zapf は `.INSERT` で読み込むファイルを V3 の命令表で解析するためです。
- `<出力名>\` フォルダにある前回の実行のモジュールファイルのうち、今回出力しなかったものは削除します。

```powershell
python -m zilpych zilpy\zork1 -o inform6\build\zap\zork1.zap --zap --merge   # 1 ファイルで出力
```

### 5. `--lint` オプション

`zilpych`・`zilpych.build` で利用できます。
- 変換フェーズ進捗・所要時間
- オブジェクト数 / 属性数 / プロパティ数 / グローバル変数数の規格上限チェック
- Glulx の `zr_mem` セクション別サイズ内訳・辞書値 255 超の一覧・未定義名フォールバック検出
- Inform 6 の警告カテゴリ集計（定型外の要注意警告は原文表示）と統計情報、および最終ストーリーファイルの使用率・空き容量

---

## 対応タイトル（Zork シリーズ）

本リポジトリには MIT ライセンスの Zork シリーズ 3 作品（`zork1`, `zork2`, `zork3`）のみを同梱しています。いずれも ZAP（`.z3`）、Glulx（`.ulx`）、Inform 6 V3（`.z3`）の 3 バックエンドすべてでビルド・実行できます。

詳細設計の補足は [zilpych/README.md](zilpych/README.md) も参照してください。
