"""ffprobe で動画のメタデータを取得する。"""

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from .runtime import tool

# これより大きい r_frame_rate は、間隔がばらばらな動画に付いた値とみなす
_MAX_BASE_RATE = 60


@dataclass(frozen=True)
class VideoInfo:
    path: Path
    duration: float
    fps: float
    width: int
    height: int
    created_at: datetime | None
    # フレームが一定の間隔で並んでいるか。コマ落ちなどがあると False
    even_frames: bool = True


def probe(path: Path) -> VideoInfo:
    """動画として読み取れなければ ValueError。"""
    try:
        return _probe(path)
    # ffprobe が開けないファイルのほか、長さやフレームレートの情報がないファイルもある
    except (subprocess.CalledProcessError, KeyError, ValueError, ZeroDivisionError) as e:
        raise ValueError("動画として読み取れませんでした。壊れていないか、コピーの途中でないかを確かめてください") from e


def _probe(path: Path) -> VideoInfo:
    result = subprocess.run(
        [
            tool("ffprobe"), "-v", "error",
            "-select_streams", "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate,r_frame_rate:stream_side_data=rotation"
            ":format=duration:format_tags=creation_time",
            "-of", "json",
            str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(result.stdout)
    if not data.get("streams"):
        raise ValueError(f"映像ストリームがありません: {path}")
    stream = data["streams"][0]
    width, height = int(stream["width"]), int(stream["height"])
    if _is_sideways(stream):
        # ffmpeg は回転の情報どおりに起こしてから絵を渡すので、縦横もそろえる。
        # 縦の動画を横に寝かせて保存し、「90 度回して見せる」と記録する書き出し方がある (Android に多い)
        width, height = height, width
    fps, even_frames = _frame_rate(stream)
    fmt = data.get("format", {})
    return VideoInfo(
        path=path,
        duration=float(fmt["duration"]),
        fps=fps,
        width=width,
        height=height,
        created_at=_parse_time(fmt.get("tags", {}).get("creation_time")),
        even_frames=even_frames,
    )


def _is_sideways(stream: dict) -> bool:
    rotations = [side["rotation"] for side in stream.get("side_data_list", []) if "rotation" in side]
    return bool(rotations) and round(float(rotations[0]) / 90) % 2 == 1


def _frame_rate(stream: dict) -> tuple[float, bool]:
    """フレームレートと、フレームが一定の間隔で並んでいるか。

    コマ落ちがあると、平均 (avg_frame_rate) は実際の間隔より小さくなる。平均で時刻を数えると、
    クリップの境目が動画の後ろほどずれていくので、間隔のもとになっている値 (r_frame_rate) を使う。
    間隔がばらばらな動画では、この値が 240 のように大きくなるので、そのときは平均を使う。
    """
    average = Fraction(stream["avg_frame_rate"])
    try:
        base = Fraction(stream["r_frame_rate"])
    except (KeyError, ValueError, ZeroDivisionError):
        return float(average), True
    uses_base = average <= base * Fraction(101, 100) and base <= _MAX_BASE_RATE
    return float(base if uses_base else average), base == average


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
