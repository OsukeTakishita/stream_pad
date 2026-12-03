# StreamPad 引き継ぎメモ

## 目的
既存設定との互換性を保ちながら、StreamPadの通信・マウス入力経路を改善する。

## 仕様と決定事項
- 現行の `stream_pad.py` と既存の `config.json`、`icon/` を維持する。
- Gitで管理する。公開GitHubリポジトリは `https://github.com/OsukeTakishita/stream_pad`。
- マウスワーカーは、移動中に最大10msのキュー待機を行い、静止中はイベント到着まで待つ。
- マウスワーカーの専用テストはASTで関数を読み込み、キューと入力APIを置き換えて画面なしで検証する。

## ファイル構成
- `stream_pad.py`: 現行の起動対象。Flaskサーバー、API、画面、入力処理を含む。
- `config.json`: ボタン・レイアウト設定。
- `icon/`: ボタン用アイコン。
- `RUN_STREAM_PAD.bat`: Windows起動用バッチ。
- `stream_pad_v1.py`〜`stream_pad_v31.py`: 過去版。変更しない。
- `tests/test_stream_pad.py`: 設定ヘルパーのテスト。
- `tests/test_mouse_worker.py`: マウスワーカーのイベント処理テスト。
- `_tools/`: 検査・補助ツール。変更しない。

## 実行方法
- `RUN_STREAM_PAD.bat` を起動する。
- 開発時は `python stream_pad.py`。
- 検査は `python _tools/run_checks.py`。

## 現在の状況
- Gitのブランチは `main`。追跡済みのソース・テスト・メモを含む `main` を、依頼に基づき `https://github.com/OsukeTakishita/stream_pad` へpush済み。
- push後も作業ツリーは追跡済みファイルに変更なし。`RUN_STREAM_PAD.bat`、`_tmp/`、`_tools/`、`icon/`、`screenshots/` は未追跡のままで、push対象外。
- `python _tools/run_checks.py` は構文チェックとテストに成功。5件 PASS。
- リモート追加コマンドは制限で利用できなかったため、push時はリポジトリURLを直接指定した。

## 次にやること
- 依頼された `main` のpushは完了。公開リポジトリで反映を確認する。
- `RUN_STREAM_PAD.bat`、`_tmp/`、`_tools/`、`icon/`、`screenshots/` は未追跡でpush対象外。必要なものがあれば、内容と公開可否を確認してから個別に追加する。
- 追加の変更がなければ作業完了。

## 既知の問題
- 主要コードが単一ファイルに集中している。
- 実機で遅延・滑らかさ・CPU負荷を確認していない。
- 一部のAPIの入力検証とエラー応答、ネットワーク公開範囲やアクセス制御に確認の余地がある。

## 引き継ぎ時の注意
- `config.json` とアイコンの既存内容を壊さない。
- 過去版を上書きせず、現行起動対象を明確に保つ。
- マクロや `open` 操作は利用者のPC上で動作するため、互換性と入力検証を両立する。
- 秘密情報は設定・コード・このメモに記録しない。
