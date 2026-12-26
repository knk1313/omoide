import argparse
import getpass
import os
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path

from . import runtime
from .auth import parse_duration
from .cache import load_or_scan
from .clean import clean_targets, format_size, remove
from .export import export_video
from .inputs import find_videos
from .join import SPEEDS, PanelRef, SelectionError, join_segments, resolve_segments
from .network import port_available, resolve_host
from .share import ShareError, check_password, prepare
from .probe import VideoInfo
from .project import load_project
from .scan import VideoScan
from .storage import Storage, apply_pending
from .thumbnails import ensure_thumbnails


# scan --export を値なしで付けたとき（保存先の output に書き出す）
EXPORT_DEFAULT = Path("<output>")


def _use_utf8_output() -> None:
    """Windows で出力をパイプにつなぐと cp1252 になり、日本語を出すと落ちるため、UTF-8 で出す。"""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding != "utf8" and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _log_to_file(path: Path) -> None:
    """出力（案内やエラーの詳細）を、ログのファイルに足していく。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    log = path.open("a", encoding="utf-8", buffering=1)
    log.write(f"\n--- {datetime.now():%Y-%m-%d %H:%M:%S} 起動 ---\n")
    sys.stdout = sys.stderr = log


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    _use_utf8_output()
    if not runtime.FROZEN:
        return _run(argv)
    # 単体アプリ: 相対のパスはアプリを置いたフォルダから数え、中の ffmpeg を使えるようにする
    os.chdir(runtime.app_dir())
    runtime.allow_bundled_tools()
    # 古い macOS は、Finder から開くと -psn_ で始まる引数を付ける
    argv = [a for a in argv if not a.startswith("-psn_")]
    if argv:
        return _run(argv)
    # ダブルクリックで起動したときは、Mac のブラウザーで「始める」画面を開く。
    if runtime.app_bundle():
        # .app にはターミナルの窓がないので、出力はログのファイルに書き、起動できなかった理由はダイアログで知らせる
        _log_to_file(runtime.log_path())
        try:
            return _run(["launch"])
        except Exception as e:
            from . import macapp

            traceback.print_exc()
            macapp.alert("omoideを起動できませんでした", f"{e}\n\n詳しくは、ログのファイル（{runtime.log_path()}）に書きました。")
            return 1
    # うまく起動できなかったときは、すぐに窓を閉じない（理由を読めるように）
    try:
        code = _run(["launch"])
    except Exception as e:
        traceback.print_exc()
        code = _fail(f"\nomoideを起動できませんでした: {e}")
    if code != 0:
        try:
            input("\nEnter キーを押すと閉じます。")
        except (EOFError, KeyboardInterrupt):
            pass
    return code


def _run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="omoide")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="入力動画をクリップと 3 人分のパネルに分割して一覧を表示する")
    scan.add_argument("--input", type=Path, default=None, help="入力フォルダ (既定: 保存先の input)")
    scan.add_argument(
        "--export", type=Path, nargs="?", const=EXPORT_DEFAULT, default=None,
        help="切り出したパネル動画を書き出す (既定: 保存先の output)",
    )

    join = sub.add_parser("join", help="選んだパネルを人ごとにつなぎ、1 本の動画として書き出す")
    join.add_argument("--input", type=Path, default=None, help="入力フォルダ (既定: 保存先の input)")
    join.add_argument(
        "--select", default=None,
        help="使うパネルを `<動画名>/<クリップ番号>-<パネル番号>` のカンマ区切りで指定する "
             "(例: collection_export/001-1,collection_export/002-3)。"
             "省略すると project.json で除外していない、中身のあるパネルをすべて使う",
    )
    join.add_argument(
        "--speed", type=float, default=None, choices=SPEEDS,
        help="全体の再生速度。省略すると project.json に保存した速度 (無ければ 1) を使う",
    )
    join.add_argument("--output", type=Path, default=None, help="書き出し先のフォルダ (既定: 保存先の output)")

    serve = sub.add_parser("serve", help="同じ Wi-Fi のスマホから操作するためのサーバーを起動する")
    serve.add_argument("--input", type=Path, default=None, help="入力フォルダ (既定: 保存先の input)")
    serve.add_argument(
        "--host", default=None,
        help="待ち受けるアドレス。省略すると、この Mac の LAN のプライベートアドレスを使う",
    )
    serve.add_argument("--port", type=int, default=8080, help="待ち受けるポート (既定: 8080)")
    serve.add_argument(
        "--expires", default="2h", help="共有を終えるまでの時間。2h・30m・90s のように指定する (既定: 2h)",
    )

    launch_parser = sub.add_parser("launch", help="Mac のブラウザーで「始める」画面を開き、そこから共有を始める（単体アプリの既定）")
    launch_parser.add_argument("--no-browser", action="store_true", help="ブラウザーを開かない（表示した URL を自分で開く）")

    clean = sub.add_parser(
        "clean", help="入力動画と、そこから作った生成物をまとめて消す（serve を止めてから実行する）",
    )
    clean.add_argument("--input", type=Path, default=None, help="入力フォルダ (既定: 保存先の input)")
    clean.add_argument("--output", type=Path, default=None, help="書き出し先のフォルダ (既定: 保存先の output)")
    clean.add_argument("--yes", action="store_true", help="確認せずに消す")

    args = parser.parse_args(argv)
    # 保存先（開発環境では今のフォルダ、単体アプリでは設定した場所）。次の起動で移す予定があれば、ここで移す
    store = apply_pending()
    input_dir = getattr(args, "input", None) or store.input
    if args.command == "scan":
        export = store.output if args.export == EXPORT_DEFAULT else args.export
        return scan_command(input_dir, export, store)
    if args.command == "join":
        return join_command(input_dir, args.select, args.speed, args.output or store.output, store)
    if args.command == "serve":
        return serve_command(input_dir, args.host, args.port, args.expires, store)
    if args.command == "launch":
        from .launcher import launch

        if not _tools_available():
            return 1
        return launch(store, _tools_available, open_browser=not args.no_browser)
    if args.command == "clean":
        return clean_command(input_dir, args.output or store.output, args.yes, store.work)
    return 1


def scan_command(folder: Path, export_dir: Path | None, store: Storage) -> int:
    videos = _load_videos(folder)
    if videos is None:
        return 1

    scans = []
    for info in videos:
        try:
            scan = load_or_scan(info, store.cache)
        except ValueError as e:
            return _fail(f"{info.path.name}: {e}")
        ensure_thumbnails(scan, store.thumbnails)
        _print_scan(scan)
        if export_dir is not None:
            export_video(scan, export_dir)
        scans.append(scan)

    total_clips = sum(len(s.clips) for s in scans)
    total_candidates = sum(s.candidate_count for s in scans)
    total_seconds = sum(s.info.duration for s in scans)
    print(f"\n合計: 動画 {len(scans)} 本 / {total_clips} クリップ / 中身のあるパネル {total_candidates} 件 / {total_seconds:.1f}s")
    print(f"サムネイル: {store.thumbnails}/")
    if export_dir is not None:
        print(f"切り出したパネル動画: {export_dir}/")
    return 0


def join_command(folder: Path, select: str | None, speed: float | None, output_dir: Path, store: Storage) -> int:
    try:
        refs = [PanelRef.parse(text) for text in select.split(",")] if select is not None else None
    except SelectionError as e:
        return _fail(str(e))

    videos = _load_videos(folder)
    if videos is None:
        return 1

    scans = []
    for info in videos:
        try:
            scans.append(load_or_scan(info, store.cache))
        except ValueError as e:
            return _fail(f"{info.path.name}: {e}")

    project = load_project(store.project)
    if refs is None:
        refs = project.selected_refs(scans)
    if speed is None:
        speed = project.speed

    try:
        segments = resolve_segments(scans, refs)
    except SelectionError as e:
        return _fail("書き出せませんでした。\n" + "\n".join(f"  {p}" for p in e.problems))

    out_path = output_dir / f"omoide-{datetime.now():%Y%m%d-%H%M%S}.mp4"
    print(f"{len(segments)} 件のパネルを {speed:g}x でつないでいます…")
    join_segments(segments, speed, out_path)
    seconds = sum(s.clip.duration for s in segments) / speed
    print(f"書き出しました: {out_path}  (約 {seconds:.1f}s)")
    return 0


def clean_command(input_dir: Path, output_dir: Path, yes: bool, work_dir: Path) -> int:
    targets = clean_targets(input_dir, output_dir, work_dir)
    if not targets:
        print("消すものはありません。")
        return 0

    print("次を消します。元に戻せません。")
    for target in targets:
        suffix = "/" if target.path.is_dir() else ""
        print(f"  {target.path}{suffix}  ({format_size(target.size)})")
    print(f"合計 {format_size(sum(t.size for t in targets))}。選んだクリップ・速度・撮影日（project.json）も消えます。")
    print("serve を動かしている場合は、先に止めてください。")

    if not yes:
        try:
            answer = input("消しますか？ [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("やめました。何も消していません。")
            return 1

    remove(targets)
    print(f"{len(targets)} 件を消しました。")
    return 0


def serve_command(folder: Path, host: str | None, port: int, expires: str, store: Storage) -> int:
    from .webbuild import build_problem

    try:
        lifetime = parse_duration(expires)
        resolve_host(host)
    except ValueError as e:
        return _fail(str(e))
    if not port_available(resolve_host(host), port):
        return _fail(f"ポート {port} は使用中です。--port で別の番号を指定してください。")

    # 解析を待たずに席を外せるよう、パスワードは先に聞く
    password = _ask_password()
    if password is None:
        return _fail("パスワードが設定されなかったため、終了します。")
    if not _tools_available():
        return 1
    try:
        share = prepare(password, lifetime, store, folder, host, port)
    except ShareError as e:
        return _fail(str(e))

    problem = build_problem()
    if problem:
        print(f"\n注意: {problem}", file=sys.stderr)
    print(f"\nURL: {share.url}")
    print(f"期限: {share.ends_at:%H:%M} まで")
    _print_qr(share.url)
    # uvicorn が動き出すと戻らないので、案内を先に出し切る
    print("同じ Wi-Fi に接続したスマホで QR コードを読み取ってください。終了するには Ctrl+C を押してください。", flush=True)
    try:
        share.run()
    except KeyboardInterrupt:
        # uvicorn は Ctrl+C で止まった後に KeyboardInterrupt を送出し直す。利用者の通常の終了なので、そのまま終える
        pass
    print("共有を終了しました。この URL にはもうアクセスできません。")
    return 0


def _ask_password() -> str | None:
    """パスワードをターミナルで対話入力する。コマンド引数で受け取らず、シェルの履歴に残さない。"""
    for _ in range(3):
        try:
            password = getpass.getpass("スマホで入力するパスワード: ")
            try:
                check_password(password)
            except ShareError as e:
                print(f"{e}。")
                continue
            if getpass.getpass("もう一度入力してください: ") != password:
                print("一致しませんでした。")
                continue
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        return password
    return None


def _print_qr(url: str) -> None:
    import qrcode

    qr = qrcode.QRCode(border=2)
    qr.add_data(url)
    # 端末なら白黒の色を明示して、背景色のテーマによらず読み取れるようにする
    qr.print_ascii(tty=sys.stdout.isatty())


def _tools_available() -> bool:
    for name in ("ffmpeg", "ffprobe"):
        if shutil.which(runtime.tool(name)) is None:
            if runtime.FROZEN:
                _fail(f"アプリの中の {name} が見つかりません。ダウンロードした zip を展開し直してください。")
            else:
                _fail(f"{name} が見つかりません。`brew install ffmpeg` でインストールしてください。")
            return False
    return True


def _load_videos(folder: Path) -> list[VideoInfo] | None:
    """入力を確かめて動画の一覧を返す。使えないときはエラーを表示して None を返す。"""
    if not _tools_available():
        return None
    if not folder.is_dir():
        _fail(f"入力フォルダがありません: {folder}")
        return None
    try:
        videos = find_videos(folder)
    except ValueError as e:
        _fail(str(e))
        return None
    if not videos:
        _fail(f"{folder} に MP4 / MOV の動画がありません。")
        return None
    return videos


def _print_scan(scan: VideoScan) -> None:
    info = scan.info
    created = info.created_at.strftime("%Y-%m-%d %H:%M") if info.created_at else "日時不明"
    print(
        f"\n{info.path.name}  {created}  {info.width}x{info.height}  "
        f"{info.fps:g}fps  {info.duration:.1f}s  {len(scan.clips)} クリップ"
    )
    print("  パネル: " + "  ".join(f"{p.label} {p.width}x{p.height}+{p.x}+{p.y}" for p in scan.panels))
    for scanned in scan.clips:
        clip = scanned.clip
        marks = "  ".join(f"{p.label}{'○' if p in scanned.filled else '－'}" for p in scan.panels)
        print(f"  {clip.index:3d}  {clip.start:7.2f} – {clip.end:7.2f}  ({clip.duration:.2f}s)  {marks}")


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1
