"""スマホ向けの共有（serve）を始める・止める。ターミナルの serve と、Mac のブラウザーの「始める」画面（launcher.py）の両方から使う。"""

import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from .auth import MAX_PASSWORD_LENGTH, ShareAuth
from .cache import load_or_scan
from .inputs import find_videos
from .network import port_available, resolve_host
from .storage import Storage
from .thumbnails import ensure_thumbnails

MIN_PASSWORD_LENGTH = 4

Report = Callable[[str], None]


class ShareError(ValueError):
    """共有を始められない。メッセージは利用者向け（次に取る操作を書く）。"""


def check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ShareError(f"パスワードは{MIN_PASSWORD_LENGTH}文字以上にしてください")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ShareError(f"パスワードは{MAX_PASSWORD_LENGTH}文字以内にしてください")


@dataclass
class Share:
    """始めた共有。server.run() を呼ぶと、止めるか期限が来るまで動く。"""

    server: object  # uvicorn.Server
    auth: ShareAuth
    url: str
    ends_at: datetime
    videos: int
    panels: int
    _expiry: threading.Timer

    def run(self) -> None:
        self._expiry.start()
        try:
            self.server.run()
        finally:
            self._expiry.cancel()
            self.auth.end()

    def stop(self) -> None:
        self.server.should_exit = True


def _skip(path: Path, reason: Exception) -> None:
    """1 本読めなくても、ほかの動画で使えるように読み飛ばし、理由をターミナル（.app ではログのファイル）に残す。"""
    print(f"{path.name} は読み飛ばします: {reason}", file=sys.stderr)


def _open_folder(label: str, folder: Path) -> None:
    """フォルダを使えるようにする。外付けのディスクを外しているときなど、使えなければ ShareError。"""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        next(folder.iterdir(), None)
    except OSError as e:
        print(f"{folder} を使えません: {e}", file=sys.stderr)
        raise ShareError(
            f"{label}の保存先「{folder}」を使えません。外付けのディスクに置いているときは、つないでから、もう一度始めてください"
        ) from e


def prepare(
    password: str, lifetime: float, store: Storage, folder: Path, host: str | None = None, port: int = 8080,
    report: Report = print,
) -> Share:
    """共有の準備をする（動画を読み込み、サーバーを用意する）。始めるには返り値の run() を呼ぶ。"""
    # サーバーの依存は scan / join では使わないので、ここで読み込む
    import uvicorn

    from .jobs import JobManager, analyze_video
    from .server import create_app
    from .workspace import Workspace

    check_password(password)
    try:
        host = resolve_host(host)
    except ValueError as e:
        raise ShareError(str(e)) from e
    if not port_available(host, port):
        raise ShareError(f"ポート{port}は使用中です。ほかでomoideが動いていないか確かめてください")

    # スマホから動画を取り込めるので、入力フォルダが空でも始める
    _open_folder("動画", folder)
    _open_folder("作業用ファイル", store.work)
    scans = []
    for info in find_videos(folder, on_unreadable=_skip):
        try:
            scan = load_or_scan(info, store.cache)
            ensure_thumbnails(scan, store.thumbnails)
        except (ValueError, subprocess.CalledProcessError) as e:
            _skip(info.path, e)
            continue
        scans.append(scan)
    panels = sum(s.candidate_count for s in scans)
    if not scans:
        report("動画はまだありません。スマホの画面からアップロードできます。")
    report(f"動画 {len(scans)} 本 / 中身のあるパネル {panels} 件を読み込みました。")

    auth = ShareAuth(password, lifetime)
    # スマホから取り込んだ動画も、入力フォルダに置く（次に起動したときも読み込まれる）
    workspace = Workspace(scans, store.project, store.thumbnails, store.clips)
    jobs = JobManager(workspace, store.previews, store.output)
    # 「すべてのデータを消す」と使用量の表示が、--input で指定した、実際に配信している入力フォルダを見るようにする
    app = create_app(
        workspace, auth, jobs=jobs, upload_dir=folder, analyze=partial(analyze_video, cache_dir=store.cache),
        storage=replace(store, input=folder),
    )
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
    expiry = threading.Timer(lifetime, lambda: setattr(server, "should_exit", True))
    expiry.daemon = True
    return Share(
        server=server,
        auth=auth,
        url=f"http://{host}:{port}/p/{auth.token}",
        ends_at=datetime.now() + timedelta(seconds=lifetime),
        videos=len(scans),
        panels=panels,
        _expiry=expiry,
    )
