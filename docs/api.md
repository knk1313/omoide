# サーバーのAPI

`serve`が提供するAPIの一覧。画面（`web/`）はこのAPIだけを使って動く。

## 認証

認証の流れは[security.md](security.md)に書いてある。要点は次のとおり。

- 共有URL（`/p/<トークン>`）を開いていない端末には、どのパスにも404を返す
- `/api/session/login`以外の`/api/`と、`/media/`、`/download/`は、ログインしていないと401を返す
- 共有の期限が切れたら、すべてに410を返す

## パネルのID

パネルは`<動画名>/<クリップ番号>-<パネル番号>`のIDで指定する（例：`20260919/003-2`）。パネル番号は上から1、2、3で、画面では「ユーザー1」「ユーザー2」「ユーザー3」と呼ぶ。`scan --export`のファイル名、`join --select`の指定と同じ形である。

サーバーはIDを解析結果の一覧で引き、ファイルのパスはサーバー側で組み立てる。存在しないIDには404を返す。

## 一覧

| メソッドとパス | 内容 | 本文 |
| --- | --- | --- |
| `POST /api/session/login` | ログインする | `{"password": "..."}` |
| `POST /api/session/logout` | ログアウトする | なし |
| `GET /api/health` | ログインしているかを確かめる。ログインしていれば`{"status": "ok"}`を返す。画面は起動時にこれを呼び、401ならログインの画面へ移る | なし |
| `GET /api/project` | 速度、パネルの総数と採用数、推定時間（秒）、出力の大きさ（`frame`）、動画の一覧 | なし |
| `POST /api/videos` | 動画を取り込み、解析のジョブを始める（202）。本文は動画そのもの、名前はURLエンコードして`X-File-Name`で送る。取り込み済みの動画と中身が同じなら、ジョブを失敗にしてファイルを消す | 動画 |
| `PATCH /api/videos/<動画名>` | 撮影日を入力する。`null`なら入力を消す。形が正しくない・明日以降（Macの日付で数える）なら422、ほかの動画の撮影日と同じなら409 | `{"date": "2026-09-19"}` |
| `DELETE /api/videos/<動画名>` | 取り込んだ動画を消す。元の動画ファイル・サムネイル・パネル単体の動画と、その動画の除外と撮影日の記録も消し、要約（`GET /api/project`と同じ形）を返す。プレビューか完成版を作っている間は409 | なし |
| `GET /api/clips` | 中身のあるパネルの一覧（動画、クリップ、パネルの順） | なし |
| `PATCH /api/clips/<ID>` | パネルを採用・除外する | `{"selected": true}` |
| `POST /api/clips/select-all` | まとめて採用・除外する。`panel`（1〜3）でユーザーを絞り、`only`なら対象以外を除外する | `{"selected": true, "panel": 2, "only": true}` |
| `PATCH /api/settings` | 速度を変える（0.5、1、1.5、2） | `{"speed": 1.5}` |
| `GET /media/thumbnails/<ID>` | サムネイル（JPEG、幅640px） | なし |
| `GET /media/clips/<ID>` | パネル単体の動画（MP4） | なし |
| `POST /api/preview` | プレビューの生成を始める（202） | なし |
| `POST /api/export` | 完成版の生成を始める（202） | なし |
| `GET /api/jobs/<ジョブID>` | 生成の状態と進み具合 | なし |
| `GET /media/preview` | 最新のプレビュー（MP4） | なし |
| `GET /download/output?name=<名前>` | 最新の完成版（添付ファイルとして返す）。`name`は保存する名前で、パスの区切りや制御文字を除き、80文字までにして`.mp4`を付ける | なし |
| `DELETE /api/temporary` | プレビューとパネル単体の動画を消す | なし |
| `GET /api/storage` | 保存先（動画・完成版・作業用ファイル）と、それぞれのファイルの数と大きさ。`editable`は単体アプリだけ`true`。`pending`は次の起動で移す予定の保存先 | なし |
| `PUT /api/storage` | 保存先を変える。すぐには移さず、次に起動したときに今のファイルを移す。単体アプリだけで、開発環境では409。フルパスでない、ほかの保存先と重なる、空でないフォルダ、書き込めないなどは422 | `{"input": "/Users/me/Movies/omoide/input", "output": "…", "work": "…"}` |
| `DELETE /api/storage/pending` | 保存先の変更の予定を取りやめる | なし |
| `DELETE /api/data` | 保存先の動画・完成版・作業用ファイルをすべて消し、動画のない状態に戻す（`main.py clean`と同じ対象）。要約を返す。作成や読み取りの途中は409 | なし |

採用・除外と速度を変えると、その都度`.setlog-join/projects/project.json`へ保存する。

## `GET /api/clips`の要素

```json
{
  "id": "20260919/001-2",
  "video": "20260919",
  "clip": 1,
  "panel": 2,
  "label": "ユーザー2",
  "start": 0.0,
  "duration": 2.0,
  "selected": true,
  "thumbnail_url": "/media/thumbnails/20260919/001-2",
  "video_url": "/media/clips/20260919/001-2"
}
```

`start`と`duration`は、パネルの先頭と末尾の黒いフレームを除いた区間（秒）である。

## 動画の配信

- パネル単体の動画は、最初の要求で作って`.setlog-join/clips/`へ保存し、以降は使い回す。最初の1回は作るのを待つ
- Rangeリクエストに対応する。範囲を指定すると206、範囲外なら416を返す
- 動画の目次（moov）を先頭に置いているので、全体を読み込む前に再生を始められる

## 生成ジョブ

プレビューと完成版は、裏で1本ずつ順に作る。生成中もほかのAPIは使える。画面は`GET /api/jobs/<ジョブID>`を繰り返し呼び、進み具合を表示する。

```json
{"id": "iedFTKX6EUs", "kind": "preview", "status": "running", "progress": 0.42, "error": null, "url": null}
```

- `status`は`queued`、`running`、`done`、`failed`のどれか。`done`になると`url`に再生先かダウンロード先が入る
- 採用したパネルと速度が前回と同じなら、作り直さずに同じジョブを返す。プレビューは最新の1本だけを残す
- `failed`の`error`には、利用者が次に取る操作だけを書く。原因はMacのターミナルに出す。もう一度`POST`すれば作り直す

生成を始められないときは、次のコードと理由を返す。

| コード | 場面 |
| --- | --- |
| 422 | 採用しているパネルが無い |
| 507 | Macの空き容量が足りない |
| 409 | 生成中に一時ファイルを消そうとした（`DELETE /api/temporary`） |

プレビューは幅960pxに縮小し、画質を落として速く作る。完成版は元の大きさで`output/`へ書き出す。

## 動画の取り込み

- 取り込んだ動画は入力フォルダ（既定は`input/`）に保存する。次に`serve`を起動したときも読み込まれる
- 名前は、パスの区切りや記号を除き、入力フォルダの動画と重ならないようにする（例：`trip.mp4`があれば`trip-2.mov`）
- 2GBまで。空き容量が足りなければ507を返す。送っている途中で切れたら、作りかけのファイルは残さない
- 解析のジョブ（`kind`が`analyze`）が終わると、`result`に動画の情報が入る。Setlogの書き出し動画として読めなければ、動画を消して`failed`にする

`GET /api/project`の`videos`の要素は次の形である。動画は撮影日（入力した日付、無ければメタデータの日付）の順に並ぶ。

```json
{"name": "20260919", "created_at": "2026-11-03T05:21:54+00:00", "metadata_date": "2026-11-03", "date": "2026-09-19", "panel_count": 23}
```

`metadata_date`は動画のメタデータから読んだ日付で、撮影日を入力するときの初期値に使う。`date`は利用者が入力した撮影日である。

## Macの「始める」画面のAPI

単体アプリをダブルクリックしたとき（`main.py launch`）に、Macの中だけで開く「始める」画面が使う。`127.0.0.1`だけで待ち受け、起動のたびに決める合言葉のCookie（`omoide_launcher`）が無いと403を返す。詳しくは[security.md](security.md)を参照。

| エンドポイント | 内容 | 本文 |
| --- | --- | --- |
| `GET /launcher/t/<合言葉>` | 起動したときにブラウザーで開くURL。合言葉が合えばCookieを付けて`/launcher`へ移す | なし |
| `GET /launcher/api/status` | 共有の様子（`idle`か`running`）、共有のURL、期限、動画の数、お知らせ、保存先 | なし |
| `POST /launcher/api/start` | パスワードと期限（`1h`・`2h`・`4h`）で、スマホ向けの共有を始める。始められないときは409と理由 | `{"password": "…", "expires": "2h"}` |
| `POST /launcher/api/stop` | 共有を止める | なし |
| `GET /launcher/api/qr.svg` | 共有のURLのQRコード（SVG）。共有していなければ404 | なし |
| `POST /launcher/api/quit` | 共有を止めて、omoideを終了する | なし |
