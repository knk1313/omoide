"""中身のあるパネルごとに、スマホの一覧で使うサムネイルを作る。

動画が変わっていなければ作り直さない。
"""

import json
import shutil
from pathlib import Path

from . import ffmpeg
from .cache import file_stamp, video_key
from .panels import Panel
from .scan import VideoScan

THUMBNAIL_DIR = Path(".setlog-join/thumbnails")
# 2 列のタイル (幅約 175pt) を 3 倍の画素密度で表示しても粗く見えない大きさ
THUMBNAIL_WIDTH = 640
# 切り出し方や画質を変えたら上げる。古いサムネイルは作り直す
THUMBNAIL_VERSION = 2
_STAMP_FILE = "stamp.json"


def ensure_thumbnails(scan: VideoScan, thumbnail_dir: Path = THUMBNAIL_DIR) -> Path:
    """サムネイルをそろえ、置いたフォルダを返す。ファイル名は `<クリップ番号>-<パネル番号>.jpg`。"""
    video_dir = thumbnail_dir / video_key(scan.info)
    stamp = {"version": THUMBNAIL_VERSION, **file_stamp(scan.info)}
    stamp_path = video_dir / _STAMP_FILE
    if _read_stamp(stamp_path) != stamp and video_dir.exists():
        # 動画が変わったら、今は空になったパネルの画像も残さないよう丸ごと作り直す
        shutil.rmtree(video_dir)
    video_dir.mkdir(parents=True, exist_ok=True)

    for scanned in scan.clips:
        middle = (scanned.clip.start + scanned.clip.end) / 2
        missing = [
            (panel, out) for panel in scanned.filled
            if not (out := video_dir / f"{scanned.clip.index:03d}-{panel.position + 1}.jpg").exists()
        ]
        if missing:
            _write_images(scan.info.path, middle, missing)
    stamp_path.write_text(json.dumps(stamp))
    return video_dir


def _write_images(video: Path, seconds: float, targets: list[tuple[Panel, Path]]) -> None:
    """動画の 1 フレームから、パネルごとの画像をまとめて作る。

    目的のフレームまで動画を読み進める時間が大半なので、パネルごとに読み直さず、1 回で済ませる。
    """
    split = f"[0:v]split={len(targets)}" + "".join(f"[in{i}]" for i in range(len(targets)))
    crops = [
        f"[in{i}]{panel.crop_filter},scale={THUMBNAIL_WIDTH}:-2[out{i}]" for i, (panel, _) in enumerate(targets)
    ]
    outputs = []
    for i, (_, out) in enumerate(targets):
        outputs += ["-map", f"[out{i}]", "-frames:v", "1", "-q:v", "4", str(out)]
    ffmpeg.run("-y", "-ss", f"{seconds:.3f}", "-i", str(video), "-filter_complex", ";".join([split, *crops]), *outputs)


def _read_stamp(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None
