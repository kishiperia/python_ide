# 概要

Linux専用のPython向けTUIエディタです。Textualで画面を構成し、Blackで保存時に整形します。

```text
AI SlopでもいいのでどんどんPR送ってくれ！（OH YEAH）
恥ずかしいコードどんどんコミットされていくんだ（WOW WOW）
俺はPython専用TUIエディタ開発者（開発者）
さあみんな見てくれ俺の書いたソースコードを（YEAH YEAH）

他の言語を書きたい、か。
興味があるのは結構だが、それだけだ。
インム他言語対応は君の想像を超える。

エラー エラー エラー 例外が出るぜ（例外）
スタック トレース ずらずら吐き出すぜ（トレース）
恥ずかしいけど動けば問題ない！（問題ない）
俺のバグをどんどん修正してくれ！（修正）

インムエディタ開発隊
誰も知らない仕様を求め
インムエディタ開発隊
今日もGitHubにコミットする
```

# インストール
```shell
git clone https://github.com/kishiperia/python_ide.git
bash setup.sh
```
# 起動
```shell
pe
```
```shell
pe ディレクトリ名
```
```shell
pe ファイル名
```

### 下のは全部嘘っぱちよ
<del>
# PythonIDE

Linux専用のPython向けTUIエディタです。Textualで画面を構成し、Blackで保存時に整形します。

## インストールと起動

Python 3.11以上を使います。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
pyeditor .
```

`pyeditor .`は現在のディレクトリをプロジェクトとして開きます。ファイルを直接開くには`pyeditor path/to/file.py`を使います。

## 操作

- `Ctrl+S`: Blackで整形して保存
- `F5`: Pythonを実行。実行中に押すと停止
- `F6`: ErrorViewタブを表示。構文エラー、未定義名、明らかな定数式の型エラーは編集中に波線で表示されます。F5実行時の例外も該当行と一緒に表示します
- `Console/ErrorView`: 下部ペインの表示切り替え。ペイン内のTerminal / ErrorViewタブで内容を切り替えます
- `Ctrl+Q`: 終了。未保存の変更がある場合は確認。`Ctrl+X`: エディタ内の切り取り
- `Ctrl+O`, `Ctrl+N`, `Ctrl+W`: 開く、新規タブ、タブを閉じる。タブ列の`×`でも閉じられます
- 補完候補はカーソルの真下に表示。`Tab`を2回押すと候補1、`Tab`の後に数字を押すと該当候補を選択。候補がない場合の`Tab`は通常のインデント
- エクスプローラーの「上へ」「ホーム」「プロジェクト」で移動
- Explorerで右クリックして「作成」を選び、`xxx`でファイル、`/xxx`でフォルダを作成
- `Ctrl+``（バッククォート）でターミナル表示切り替え
- ターミナルをクリックしてコマンドを入力し、Enterで実行。上下キーでコマンド履歴、`Ctrl+C`で割り込み、`Ctrl+L`で表示消去
- Git操作ボタンは現在のファイルを保存・構文確認してからコミット理由を尋ねます。「コミットして送信」はpushも実行します

## 設定

ユーザー設定`~/.config/pyeditor/config.toml`を読み込み、プロジェクトの`.pyeditor.toml`で上書きします。詳細は`pyeditor-spec-v1.1.md`を参照してください。

`pyeditor path/to/file.py`を起動時に指定すると、そのファイルの親ディレクトリがプロジェクトになります。ファイルがまだ存在しなくても空のタブで開き、保存時に作成します。親ディレクトリが存在しない場合は起動しません。ツールバーの **Format all** はプロジェクトルートで`black .`を実行します
<del>
