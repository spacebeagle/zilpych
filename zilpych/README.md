# zilpych

`zilpy` が ZIL から生成した Python ゲーム (例: `zilpy/zork1`) を **Z-machine / Glulx のストーリーファイル**へ変換する
トランスコンパイラです。元の ZIL と同じ構造 (ZIL のパーサー、オブジェクト、テーブル、辞書) をそのまま持ちます。
Inform ライブラリは使いません。バックエンドは 3 つあります。

| バックエンド | 指定 | 出力 |
|---|---|---|
| ZAP | `--zap` | ZAP アセンブリ → `zapf.exe` → `.z3` / `.z4` |
| Glulx | `--glulx` | Inform 6 ソース → `.ulx` |
| Inform 6 V3 | (既定) | Inform 6 ソース → `.z3` |

Inform 6 V3 の使い方は次のとおりです。

```
python -m zilpych zilpy\zork1 -o inform6\src\zork1.inf          # Inform 6 ソースと辞書メタデータ (.inf.json) を出力
python -m zilpych.build inform6\src\zork1.inf inform6\build\zork1.z3   # abbreviation 計算 → V3 コンパイル → 辞書パッチ
inform6\bin\dfrotz.exe -p inform6\build\zork1.z3                # 実行
```

### 出力ファイルの分割

既定では、元の Python ファイルごとにルーチンを別ファイルに出力します。`-o inform6\src\zork1.inf` なら、`gverbs.py` のルーチンは
`inform6\src\zork1\gverbs.inf` に入り、メインの `zork1.inf` が `Include "zork1/gverbs.inf";` で読み込みます (ZAP は `zork1\gverbs.zap` を
`.INSERT`)。属性・オブジェクト・テーブル・辞書と `zr_*` ヘルパーはゲーム全体から作るので、メインファイルに残ります。
`--merge` を付けると、従来どおり 1 ファイルに出力します。どちらでも、できるストーリーファイルは同じです。

* `zilpych.build` は `.inf` のあるフォルダを Inform の `+include_path` に加え、zapf を `.zap` のあるフォルダで実行します
  (zapf は `.INSERT` のファイルを作業フォルダから探します)。
* zapf は `.INSERT` で読み込むファイルを V3 の命令表で解析します。そのため V4 以上では、各モジュールファイルの先頭にメインと同じ `.NEW` 行を入れます。
* 前回の実行で作られ、今回は出力されなかったモジュールファイルは削除します。

`tests\build_all.ps1 [-Lint] [ゲーム名 …]` は通常版とテスト用 (`--det-random`) の 2 本をまとめてビルドします (既定は zork1 zork2 zork3)。`--lint` (PowerShell スクリプトでは `-Lint`) を付けると、各フェーズの進捗、上限チェック・メモリ内訳・未定義名・辞書値 255 超などのリント診断、および Inform 6 の警告サマリーと統計情報を出力します。

## 対応状況

開発では zilpy の全 27 タイトルで検証しています。配布版に同梱しているのは、MIT ライセンスの Zork シリーズ 3 作品
(`zork1`, `zork2`, `zork3`) だけです。27 タイトルでの状況は次のとおりです。

* **Glulx**: サイズの上限がなく、全 27 タイトルをビルドできます。
* **ZAP**: `.z3` / `.z4` に収まり、変換できるタイトルが対象です。上限超過でビルドできないもの (lurkinghorror, moonmist, trinity)、
  変換・アセンブルが未対応のもの (suspect, bureaucracy, hollywoodhijinx, cutthroats, infidel, starcross, nordandbert) があります。
  amfv はビルドできますが、 V4 の上限 (256 KB) まで約 300 バイトです。
* **Inform 6 V3**: 128K / 251 オブジェクトの制限に収まる zork1 / zork2 / zork3 だけです。

```
python -m zilpych zilpy\zork1 -o inform6\build\zap\zork1.zap --zap
python -m zilpych.build --zap inform6\build\zap\zork1.zap inform6\build\zap\zork1.z3

python -m zilpych zilpy\zork1 -o inform6\build\gx\zork1.inf --glulx
python -m zilpych.build --glulx inform6\build\gx\zork1.inf inform6\build\gx\zork1.ulx
inform6\bin\glulxe.exe inform6\build\gx\zork1.ulx
```

`tests\build_zap.ps1` と `tests\build_glulx.ps1` は、通常版とテスト用 (`--det-random`) を `inform6\build\zap\` と
`inform6\build\gx\` に作ります。

## 構成

| ファイル | 役割 |
|---|---|
| `game.py` | ゲームの Python ソースを `ast` で読み (ルーチン・オブジェクト・グローバル宣言)、`zilrt` ランタイムを import して語彙 (動詞・前置詞・アクション・辞書の品詞) を取得 |
| `gen.py` | 全体の生成: 属性/プロパティ/定数/グローバル/オブジェクト/テーブル/辞書/ルーチン、`ZR_*` 定数と `Include "ZilInform"` |
| `emit_code.py` | ルーチン本体 (文・式) の変換。評価順の保存と `and`/`or` の持ち上げを含む |
| `builtins.py` | ZIL 組み込み (TELL, GET/PUT, GETP/GETPT, FSET, MOVE …) から Inform への写像 |
| `ZilInform.h` | Python 版 `ZilRuntime` に相当する Inform 側の実行時ヘルパー (`zr_*`: オブジェクト 0 の保護、GETPT、乱数、トレースなど)。生成ソースが `Include "ZilInform";` で読み込む |
| `patch.py` | コンパイル済みストーリーの辞書エントリ (4〜6 バイト目) を ZIL の品詞データに書き換え、チェックサムを再計算 |
| `build.py` | ビルド手順 (abbreviation → V3 → patch)。`+include_path` で `ZilInform.h` のあるこのフォルダを渡す |
| `genx.py` | **Glulx バックエンド** (`GlulxGenerator`): ZIL のデータを 1 つのバイト列 `zr_mem` に並べ、ルーチンだけを Inform 6 にする |
| `ZilGlulx.h` | Glulx 側の実行時ヘルパー (`zr_*`: 16 ビットメモリ、オブジェクト木、プロパティ、READ/辞書検索、Glk 入出力、DIROUT など) |
| `gen_zap.py` | **ZAP バックエンド** (`ZapGenerator`): Inform 6 を経由せず ZAP アセンブリ (`.zap`, V3/V4 自動判定) を生成し `zapf.exe` で `.z3`/`.z4` 化 |
| `emit_zap.py` | Python ルーチン AST → ZAP 命令列コンパイラ (`ZapRoutineCompiler`)。ネイティブ命令発行・`PRINTR`・`/TRUE`/`/FALSE` 分岐・`HERE__<N>` インライン展開 |
| `split.py` | モジュール単位の出力: ジェネレーターが付けた区切り行でルーチンを `<出力名>/<モジュール>.inf`/`.zap` に分け、`Include`/`.INSERT` に置き換える (`--merge` は区切り行を消すだけ) |
| `names.py` | 識別子の割り当て (大文字小文字を区別しない衝突回避、32 文字制限、予約語) |

## 設計上のポイント

* **忠実な 1:1 変換**: ZIL の READ/LEXV (V3 形式)、辞書の品詞バイト、VERBS/PREPOSITIONS/ACTIONS テーブルをそのまま作ります。
* **V3 の制限への対処**
  * V3 は共通プロパティが 28 個までなので、`ADVFCN`/`CONTFCN` は個別プロパティにしています。方向プロパティは ZIL と同じく
    NORTH が最大番号になるよう逆順に宣言します (`LOW_DIRECTION` = LAND)。
  * 出口・`GLOBAL`・`ADJECTIVE` は「間接プロパティ」: プロパティ値がバイト列レコードのアドレスで、`[0][見出し][データ…]` の
    見出しに `(サイズ-1)*32 + プロパティ番号` を持たせることで、ZIL と同じ `PTSIZE`/`GETB`/`GET` の読み方ができます
    (`zr_GetPT` が `+2` を返す)。
  * 128K 制限は Inform の `-u` で abbreviation (V3 の上限 96 個、`$MAX_ABBREVS=96`) を計算し、`-e` と
    `$OMIT_UNUSED_ROUTINES=1` で圧縮して収めます。
  * 共通プロパティは Inform の V3 では 28 個までです。足りないときは使用頻度の低いものを個別プロパティにします。
    **`ADVFCN`/`CONTFCN` のような個別プロパティは、オブジェクト番号で引くワード配列 (`zr_ip_n`) です**。
    V3 の `get_prop` はプロパティ番号を 5 ビットに丸めるので、Inform の個別プロパティを直接読むと別のプロパティの値を
    返します (Zork I は偶然 0 が返って動いていました)。読み書きは `zr_GetP`/`zr_PutP` が `zr_IGet`/`zr_IPut` に振り分けます。
* **辞書**: Inform は辞書エントリの 4 バイト目に 128 を OR してしまうため (ZIL の `PS_OBJECT` と衝突)、コンパイル後に
  `patch.py` が全エントリのデータ 3 バイトを書き換えます。V3 の辞書解像度は 6 *Z 文字* なので、`-` や `#` を含む単語は
  Python の 6 文字切り詰めと切れ方が異なります (`patch.zkey`)。
* **評価順**: Inform は関数引数と二項演算子のオペランドを**右から左**に評価します。Python は左から右なので、副作用があり得る
  式は一時変数に退避して順序を保ちます (`RoutineCompiler.spill`)。`and`/`or` は短絡と値の意味 (最初の偽/真) を保つため
  文に持ち上げます (`lift_boolop`)。`~~` は `&&` より優先順位が低いので必ず括弧で囲みます。
* **オブジェクト木**: Python ランタイムはオブジェクトを遅延生成し、プロパティ式が触れたオブジェクトを先に作ってから `MOVE`
  します。子の並び順を再現するため、起動時の `move` はその生成完了順 (`creation_order`) で並べます。
* **オプション引数の既定値**: 既定値が 0/False/None 以外の 12 ルーチンは、本体 (`zf_NAME`) と、既定値を補う入口ルーチン
  (`NAME`、`APPLY`・テーブル用) に分け、直接呼び出しは欠けた引数を呼び出し側で補います。
* **文字列で表された方向**: `V_CLIMB_UP('UP', …)` のように方向を文字列で渡す箇所や、`DIRS`・`EIGHT_DIRECTIONS` のような
  テーブルのキー (`'NORTH'` など) は、プロパティ番号に変換します。
* **zilpy の元ソース補正**: zilpy は元の ZIL のバグを GLOBAL の初期化時に補正します (`zilrt/source_fixes.py`。例: Zork III の
  `YUKS` の先頭の 0)。生成物も同じ値から始めないと元のバグを再現してしまうので、`Game._apply_source_fixes` が実行時の値を取り込みます。
* **局所変数が 15 個を超えるルーチン**: 再帰しない場合に限り、引数以外を専用グローバルへ退避します (入口で 0 に戻します)。

## Glulx バックエンドの設計

* Inform のオブジェクト・プロパティ・配列を使わず、**Z-machine のメモリを模したバイト列 `zr_mem`** を Python 側で作ります
  (テーブル、プロパティブロック、出口、辞書エントリ)。ワードは 16 ビット (符号付き、ビッグエンディアン)、アドレスは `& $FFFF`。
  これにより `GET/PUT/GETB/PUTB/GETPT/PTSIZE` が元の ZIL と同じ意味になります。
* ルーチン・文字列・辞書の単語は **16 ビットのハンドル**: ルーチンは `zr_rt` の添字、文字列は `zr_ss` の添字、
  辞書の単語は `zr_mem` 中の辞書エントリのアドレス (コード中は `@W<番号>@` を最後に符号付き 16 ビットへ置換)。
* オブジェクト木は `zr_par/zr_chi/zr_sib`、属性は `zr_att`。プロパティ番号は一般が 1.. 、方向が 255 から下がる順。
  オブジェクト番号はルーチン中の参照頻度順 (方向番号との衝突を避ける)。
* 辞書は V3 (6 文字、品詞バイトが 4) と V4 以降 (9 文字、`P-PSOFF`/`P-P1OFF`)、出口は narrow (部屋 1 バイト) と
  wide (部屋 1 ワード。GLOBAL / ADJECTIVE もワード) の両方に対応します。
* READ は Glk で 1 行読み、小文字化・切り詰めして ZIL の LEXV を作ります。`DIROUT` のテーブル出力は Glk のメモリストリームです。
  `SCREEN 1` (上ウィンドウ) への出力は本文に出さず、画面の写し (`zr_us`) に書いて、`INPUT` で 1 キーを待つときに表示します
  (Python 版と同じ。Bureaucracy の申込書など)。`RESTART` の後は既存のウィンドウを再利用します。
* 辞書の値は 1 バイトです。255 を超えるのは形容詞番号だけで、真偽としてしか読まれないので下位バイトを書きます
  (下位バイトが 0 になる値は 1)。
* 実行時に使われない ZIL (コンパイル時だけの MDL 関数など) は変換できなくても `note:` として報告するだけです。

## ZAP バックエンドの要点

* **属性番号 0 は空けておきます** (空きがあるとき)。構文の FIND ビット 0 (指定なし) がフラグと一致してしまうためです
  (suspended の `GWIM` の `GBIT == RMUNGBIT`)。
* **オブジェクト番号**: 参照の少ないものを小さい番号に置きます。方向 (プロパティ番号) が `PRSO` に残ると同じ番号のオブジェクトを
  指すので、その番号に `ACTION` を持つものがあれば、参照の無い `ACTION` なしのものと入れ替えます。
* `GET(GETP(...), …)` は、プロパティが無ければ 0 を返します (ヘッダーを読みません)。
* V3 では、`SCREEN 1` の間は画面出力を止めます (`DIROUT -1`)。V3 にはカーソル移動が無いので、上ウィンドウは描けません。
* V4 (amfv) では `SPLIT`・`SCREEN`・`CURSET`・`CLEAR`・`ERASE`・`HLIGHT`・`BUFOUT` をそのまま出力し、本物の上ウィンドウを使います。
  Glulx 版のような画面の写しは、ファイルの上限に入らないため持ちません。
* `DIROUT` は Python 版と同じ解釈です (テーブルを渡せばストリーム 3、番号 0 は終了、±1 の画面オン・オフは無視)。
* `ITABLE('BYTE', n)` の入力バッファは最低 80 バイト確保します。dfrotz は容量より長い行もそのまま書き込みます。
* `NTH(表, n)` はバイト位置 `n-1` のワードです (奇数・負の位置は 0)。これは 3 つのバックエンドに共通です。

## テスト (`tests/`)

環境変数 `ZILPYCH_GAME` (既定 `zork1`) で対象のゲームを、`ZILPYCH_BACKEND` でバックエンド (`glulx`、`zap`、指定なしは Inform 6 V3) を
選びます。CheapGlk の見出し、`<end of input>`、dfrotz のステータス行・オブジェクト 0 の属性操作の警告・ファイル名の問い合わせは比較から
除きます。dfrotz に渡す台本では、`restore` の行の後に存在しないファイル名を足して失敗させます。`ZILPYCH_RNDLOG` / `ZR_RNDLOG` は
乱数の呼び出しを記録します。対応するビルドスクリプトで先にビルドしてください。

* `tests/oracle.py` — Python 版を決定的な乱数 (LCG) で実行。`zilpych --det-random` が同じ LCG を Inform 側に生成します。
* `tests/compare.py script.txt …` — 同じコマンド列を両方に流し、ステータス行・折り返しを正規化して出力を比較します。
* `tests/fuzz.py [本数] [長さ] [seed]` — 語彙からランダムなコマンド列を作って比較します (Python 版が例外で落ちる場合は SKIP)。
* `tests/shrink.py script.txt` — 差分が出た台本の、最初に食い違うコマンドを二分探索で見つけます。
* `tests/walk*.txt` — 手書きのシナリオ。
* dfrotz は入力待ちのときしか画面を書き出さず、異常終了すると最後の出力を失います。落ちる箇所を探すときは
  `Constant ZR_TRSTEP;` を加えた `--trace` 版にし、台本の先頭に空行を入れると、トレースのたびに 1 行読むので出力が残ります。
* ルーチン呼び出し順の比較 (`--trace`) で最初の食い違いを探せます。`--trace` は各ルーチンの入口に `<<番号>>` を出力し、
  `.inf.json` の `trace` に番号と名前の対応が入ります。

## 既知の差

* `$verify` (`#random` など `$`/`#` で始まる隠しコマンドの一部) は辞書の Z 文字エンコードの違いで合致しないことがあります。
* `TELL` の `A` トークン (不定冠詞) と `PRINTA` は `zr_PrintA` に変換しますが、検証していません (Zork I〜III では未使用)。
* `save` は比較していません。`restore` は、両方とも失敗する場合だけを比較しています。
* Python 版の `Word` 比較は 6 文字、Z-machine は 6 Z 文字で単語を区別します。そのため V3 では `snub-nosed` が `snub-` までになります
  (Python 版は `snub-n`)。

