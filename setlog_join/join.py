"""採用したパネルを人ごとにつなぎ、速度を変えて 1 本の動画にする。"""

import os
import re
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from . import ffmpeg
from .export import export_panel_clip
from .panels import Panel
from .probe import VideoInfo
from .scan import VideoScan
from .segments import Clip

SPEEDS = (0.5, 1.0, 1.5, 2.0)

# 同時に変換するパネルの数。1 本が 2 秒ほどと短く、ffmpeg 1 つでは CPU を使い切れないので、並べて変換する。
# ffmpeg は 1 つでも複数のコアを使うので、コアの数の半分までにし、多いコアでもメモリを使いすぎない数で止める
_WORKERS = max(1, min(4, (os.cpu_count() or 1) // 2))

_REF_PATTERN = re.compile(r"^(?P<video>.+)/(?P<clip>\d+)-(?P<panel>\d+)$")


class SelectionError(ValueError):
    """指定されたパネルを使えない。problems に理由を 1 件ずつ持つ。"""

    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class PanelRef:
    """`<動画名>/<クリップ番号>-<パネル番号>` で指定するパネル。scan --export のファイル名と同じ形。"""

    video: str
    clip: int
    panel: int

    @classmethod
    def parse(cls, text: str) -> "PanelRef":
        match = _REF_PATTERN.match(text.strip())
        if match is None:
            raise SelectionError([f"{text}: `<動画名>/<クリップ番号>-<パネル番号>` の形で指定してください"])
        return cls(match["video"], int(match["clip"]), int(match["panel"]))

    def __str__(self) -> str:
        return f"{self.video}/{self.clip:03d}-{self.panel}"


@dataclass(frozen=True)
class Quality:
    # 幅の上限。None なら最初のパネルの大きさのまま
    max_width: int | None
    encoder_args: tuple[str, ...]


FULL_QUALITY = Quality(max_width=None, encoder_args=())
# 選択を確かめるためのプレビュー。スマホの画面幅いっぱいでも粗く見えない大きさにし、速さを優先した設定で作る。
# 幅 960 でも幅 480 と生成時間はほとんど変わらない (23 パネルで 2.3 秒 → 2.7 秒)
PREVIEW_QUALITY = Quality(max_width=960, encoder_args=("-preset", "veryfast", "-crf", "24"))


@dataclass(frozen=True)
class Segment:
    info: VideoInfo
    clip: Clip
    panel: Panel


def resolve_segments(scans: list[VideoScan], refs: list[PanelRef] | None) -> list[Segment]:
    """つなぐパネルを人ごと (上 → 中 → 下)、各人の中では時系列に並べて返す。

    refs が None なら、中身のあるパネルをすべて使う。使えない指定があれば、まとめて SelectionError にする。
    """
    if refs is None:
        segments = [
            Segment(scan.info, scan.panel_clip(scanned, panel), panel)
            for scan in scans
            for scanned in scan.clips
            for panel in scanned.filled
        ]
    else:
        segments = _lookup(scans, refs)
    if not segments:
        raise SelectionError(["つなげるパネルがありません。中身のあるパネルを指定してください"])

    order = {scan.info.path: i for i, scan in enumerate(scans)}
    return sorted(segments, key=lambda s: (s.panel.position, order[s.info.path], s.clip.index))


def join_segments(
    segments: list[Segment], speed: float, out_path: Path,
    quality: Quality = FULL_QUALITY, progress: Callable[[float], None] | None = None,
) -> None:
    """パネルをそれぞれ同じ形式に変換してから、再エンコードせずにつなぐ。

    progress には、終わった割合 (0〜1) をパネルを 1 本変換するたびに渡す。
    """
    if speed not in SPEEDS:
        raise ValueError(f"速度は {', '.join(f'{s:g}' for s in SPEEDS)} のどれかにしてください: {speed:g}")
    # 動画ごとにパネルの解像度が違っても、最初のパネルの大きさに縦横比を保って収め、余白は黒で埋める
    width, height = segments[0].panel.width, segments[0].panel.height
    if quality.max_width is not None and width > quality.max_width:
        height = round(height * quality.max_width / width / 2) * 2
        width = quality.max_width
    fps = segments[0].info.fps
    first = segments[0].panel
    tail = [
        "setsar=1",
        f"setpts=PTS/{speed:g}",
        # 速度を変えてもフレームレートをそろえ、つなぎ目で再生がずれないようにする
        f"fps={fps:g}",
    ]

    def filters_for(panel) -> list[str]:
        if (panel.width, panel.height) == (first.width, first.height):
            # 最初のパネルと同じ大きさなら、余白を足さずにぴったり縮める。
            # 縦横比を保つ縮め方では丸めで 1px 足りず、端に黒い線が入るため
            return [f"scale={width}:{height}", *tail]
        return [
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
            *tail,
        ]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        parts = [Path(tmp) / f"{i:05d}.mp4" for i in range(len(segments))]
        with ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="omoide-panel") as executor:
            tasks = [
                executor.submit(export_panel_clip, segment.info, segment.clip, segment.panel, part,
                                filters_for(segment.panel), quality.encoder_args)
                for segment, part in zip(segments, parts)
            ]
            try:
                for done, task in enumerate(as_completed(tasks), start=1):
                    task.result()
                    if progress is not None:
                        # 最後のつなぐ処理の分を残しておく
                        progress(done / (len(segments) + 1))
            except BaseException:
                # 1 本でも失敗したら動画は作れないので、まだ始めていない変換はしない
                executor.shutdown(wait=False, cancel_futures=True)
                raise
        concat_list = Path(tmp) / "concat.txt"
        concat_list.write_text("".join(f"file '{p.name}'\n" for p in parts))
        ffmpeg.run(
            "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list), "-c", "copy",
            # つないだ後の動画も、全体を読み込む前に再生を始められるようにする
            "-movflags", "+faststart", str(out_path),
        )
    if progress is not None:
        progress(1.0)


def _lookup(scans: list[VideoScan], refs: list[PanelRef]) -> list[Segment]:
    by_video = {scan.info.path.stem: scan for scan in scans}
    segments = []
    problems = []
    for ref in refs:
        scan = by_video.get(ref.video)
        if scan is None:
            problems.append(f"{ref}: 動画 {ref.video} が入力フォルダにありません")
            continue
        scanned = next((c for c in scan.clips if c.clip.index == ref.clip), None)
        if scanned is None:
            problems.append(f"{ref}: クリップ {ref.clip} がありません (1〜{len(scan.clips)})")
            continue
        panel = next((p for p in scan.panels if p.position == ref.panel - 1), None)
        if panel is None:
            problems.append(f"{ref}: パネル番号は 1〜{len(scan.panels)} で指定してください")
        elif panel not in scanned.filled:
            problems.append(f"{ref}: 中身のないパネルです")
        else:
            segments.append(Segment(scan.info, scan.panel_clip(scanned, panel), panel))
    if problems:
        raise SelectionError(problems)
    # 同じパネルを 2 回指定しても 1 回だけ使う
    return list(dict.fromkeys(segments))
