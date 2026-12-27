"""中身のあるパネルを、クリップごとの動画として書き出す。"""

import shutil
from collections.abc import Sequence
from pathlib import Path

from . import ffmpeg
from .panels import Panel
from .probe import VideoInfo
from .scan import VideoScan
from .segments import Clip


def export_video(scan: VideoScan, export_dir: Path) -> None:
    video_dir = export_dir / scan.info.path.stem
    if video_dir.exists():
        # 前回の書き出し結果 (今回は空と判定されたパネルを含む) を残さない
        shutil.rmtree(video_dir)
    for scanned in scan.clips:
        for panel in scanned.filled:
            out = video_dir / f"{scanned.clip.index:03d}-{panel.position + 1}.mp4"
            export_panel_clip(scan.info, scan.panel_clip(scanned, panel), panel, out)


def export_panel_clip(
    info: VideoInfo, clip: Clip, panel: Panel, out_path: Path, filters: Sequence[str] = (),
    encoder_args: Sequence[str] = (),
) -> None:
    """パネルを切り出して書き出す。filters は切り出しの後に続けて掛ける映像フィルタ。

    encoder_args は libx264 に渡す画質や速度の指定 (例: `-crf 30`)。省略すると ffmpeg の既定値を使う。
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # 区間の端はフレームの時刻ちょうどなので、時刻を丸めると先頭が欠けたり、次のクリップの先頭が末尾に混ざったりする。
    # 前後のフレームとの真ん中の時刻で切り、丸めや、間隔の小さな揺れがあっても入るフレームが変わらないようにする
    margin = 0.5 / info.fps
    start = max(0.0, clip.start - margin)
    # 終わりは trim で、切り始めからの時刻で指定する。-t は最初に届いたフレームから数えるので、
    # そのフレームが切り始めより遅れていると、遅れた分だけ次のクリップが末尾に混ざる
    trim = f"trim=end={clip.end - margin - start:.6f}"
    ffmpeg.run(
        "-y",
        "-ss", f"{start:.6f}", "-i", str(info.path),
        # ずらした分だけ最初のフレームが遅れないよう、時刻を 0 から始める
        "-vf", ",".join([trim, panel.crop_filter, "setpts=PTS-STARTPTS", *filters]), "-an",
        "-c:v", "libx264", *encoder_args, "-pix_fmt", "yuv420p",
        # スマホで全体を読み込む前に再生を始められるよう、目次 (moov) を先頭に置く
        "-movflags", "+faststart",
        str(out_path),
    )
