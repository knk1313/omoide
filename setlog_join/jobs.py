"""プレビューと完成版の生成を、裏で 1 本ずつ順に行う。

生成中も API は普通に使え、画面は進み具合を GET /api/jobs/<ID> で取りに来る。
"""

import errno
import hashlib
import json
import math
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .cache import CACHE_DIR, file_stamp, load_or_scan
from .join import FULL_QUALITY, PREVIEW_QUALITY, Segment, SelectionError, join_segments
from .probe import VideoInfo, probe
from .scan import VideoScan
from .workspace import Workspace

PREVIEW_DIR = Path(".setlog-join/previews")
OUTPUT_DIR = Path("output")

# 空き容量の見積もりに使う 1 秒あたりのバイト数。実測 (1156x632 で約 160KB/秒) より多めに見る
_BYTES_PER_SECOND = {"preview": 100_000, "export": 500_000}
# 見積もりに足す余裕
_SPACE_MARGIN = 200_000_000

_FAILED_MESSAGE = "動画の生成に失敗しました。もう一度お試しください"
_DISK_FULL_MESSAGE = "Macの空き容量が足りず、動画を作れませんでした。不要なファイルを削除してから、もう一度お試しください"


class JobError(Exception):
    """生成を始められない。メッセージは利用者向け。"""


class NothingSelected(JobError):
    pass


class InsufficientSpace(JobError):
    pass


class JobsBusy(JobError):
    pass


class AnalysisError(Exception):
    """取り込んだ動画を読み取れない。メッセージは利用者向け。"""


Analyzer = Callable[[Path], VideoScan]


def analyze_video(path: Path, cache_dir: Path = CACHE_DIR) -> VideoScan:
    """取り込んだ動画を解析する。Setlog の書き出し動画でなければ AnalysisError。"""
    try:
        info = probe(path)
    except Exception as e:
        raise AnalysisError("動画として読み取れませんでした。MP4かMOVの動画を選んでください") from e
    try:
        scan = load_or_scan(info, cache_dir)
    except ValueError as e:
        # 3 段のカードが見つからない
        raise AnalysisError(
            "Setlogの書き出し動画として読み取れませんでした。Setlogから書き出した動画を選んでください"
        ) from e
    return scan


@dataclass
class Job:
    id: str
    kind: str  # "preview"・"export"・"analyze"（取り込んだ動画の解析）
    signature: str
    path: Path
    status: str = "queued"  # queued / running / done / failed
    progress: float = 0.0
    error: str | None = None
    # 解析を終えた動画の情報（動画名・メタデータの撮影日など）。画面で日付の入力の初期値に使う
    result: dict | None = None

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")

    def to_json(self) -> dict:
        url = None
        if self.status == "done":
            url = f"/media/preview?v={self.id}" if self.kind == "preview" else f"/download/output/{self.id}"
        return {
            "id": self.id, "kind": self.kind, "status": self.status,
            "progress": round(self.progress, 3), "error": self.error, "url": url, "result": self.result,
        }


Runner = Callable[..., None]


class JobManager:
    def __init__(
        self,
        workspace: Workspace,
        preview_dir: Path = PREVIEW_DIR,
        output_dir: Path = OUTPUT_DIR,
        runner: Runner = join_segments,
        free_bytes: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free,
    ):
        self._workspace = workspace
        self._preview_dir = preview_dir
        self._output_dir = output_dir
        self._runner = runner
        self._free_bytes = free_bytes
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        # 動画の生成は重いので、同時には 1 本だけ作る
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="omoide-job")

    def start(self, kind: str) -> Job:
        """生成を始める。選択と速度が同じ生成が進行中か作り終えていれば、それを返す。"""
        try:
            segments = self._workspace.selected_segments()
        except SelectionError as e:
            raise NothingSelected("採用しているパネルがありません。クリップを選んでください") from e
        speed = self._workspace.project.speed
        signature = _signature(kind, segments, speed)

        with self._lock:
            for job in reversed(self._jobs.values()):
                if job.kind == kind and job.signature == signature and (
                    job.active or (job.status == "done" and job.path.exists())
                ):
                    return job

            directory = self._preview_dir if kind == "preview" else self._output_dir
            directory.mkdir(parents=True, exist_ok=True)
            seconds = sum(s.clip.duration for s in segments) / speed
            self._check_space(directory, int(seconds * _BYTES_PER_SECOND[kind]))

            if kind == "preview":
                path = directory / f"preview-{signature[:16]}.mp4"
            else:
                path = self._export_path(directory)
            job = Job(id=secrets.token_urlsafe(8), kind=kind, signature=signature, path=path)
            self._jobs[job.id] = job
        self._executor.submit(self._run, job, segments, speed)
        return job

    def _check_space(self, directory: Path, size: int) -> None:
        """大きさ size の動画を directory に作れるだけの空きがなければ、InsufficientSpace。

        途中のファイルは OS の一時フォルダに、同じくらいの大きさで置く (join.py)。保存先が外付けのディスクだと、
        一時フォルダは別のディスク (Mac 本体) になるので、ディスクごとに確かめる。
        """
        needed: dict[int, int] = {}
        folders: dict[int, Path] = {}
        for folder in (directory, Path(tempfile.gettempdir())):
            disk = folder.stat().st_dev
            needed[disk] = needed.get(disk, _SPACE_MARGIN) + size
            folders.setdefault(disk, folder)
        for disk, folder in folders.items():
            lacking = needed[disk] - self._free_bytes(folder)
            if lacking > 0:
                place = "Mac" if len(folders) == 1 else "保存先のディスク" if folder == directory else "Mac本体のディスク"
                raise InsufficientSpace(
                    f"{place}の空き容量が足りません（あと{math.ceil(lacking / 1e8) / 10:.1f}GB必要）。"
                    "不要なファイルを削除してから、もう一度お試しください"
                )

    def _export_path(self, directory: Path) -> Path:
        """完成版のファイル名。同じ秒に別の完成版を作り始めたら番号を付け、上書きしない。"""
        stem = f"omoide-{datetime.now():%Y%m%d-%H%M%S}"
        taken = {job.path for job in self._jobs.values()}
        path, n = directory / f"{stem}.mp4", 2
        while path in taken:
            path, n = directory / f"{stem}-{n}.mp4", n + 1
        return path

    def start_analysis(self, path: Path, analyze: "Analyzer") -> Job:
        """取り込んだ動画を解析し、終わったら選べるパネルに加える。読み取れなければ動画を消して理由を返す。"""
        job = Job(id=secrets.token_urlsafe(8), kind="analyze", signature=str(path), path=path)
        with self._lock:
            self._jobs[job.id] = job
        self._executor.submit(self._analyze, job, analyze)
        return job

    def _analyze(self, job: Job, analyze: "Analyzer") -> None:
        job.status = "running"
        # 同じ動画をもう一度送ったときは、別の動画として増やさない
        same = self._workspace.find_same_file(job.path)
        if same is not None:
            job.path.unlink(missing_ok=True)
            job.status, job.error = "failed", f"この動画は「{same}」として取り込み済みです。別の動画を選んでください"
            return
        try:
            scan = analyze(job.path)
            # サムネイルは、配信する Workspace と同じ場所に作る。失敗しても進行中のまま残らないよう、ここで受け止める
            self._workspace.ensure_thumbnails(scan)
        except AnalysisError as e:
            job.path.unlink(missing_ok=True)
            job.status, job.error = "failed", str(e)
            return
        except Exception:
            traceback.print_exc(file=sys.stderr)
            job.path.unlink(missing_ok=True)
            job.status, job.error = "failed", "動画を読み取れませんでした。もう一度お試しください"
            return
        self._workspace.add_scan(scan)
        job.result = self._workspace.video_json(scan)
        job.progress, job.status = 1.0, "done"

    def generating(self) -> bool:
        """プレビューか完成版を作っている途中か。"""
        with self._lock:
            return any(job.kind in ("preview", "export") and job.active for job in self._jobs.values())

    def clear_data(self, paths: Sequence[Path]) -> None:
        """取り込んだ動画・完成版・作業用ファイルを消し、動画のない状態に戻す（設定画面の「データを消す」）。

        生成や解析の途中なら JobsBusy（作っている動画が、消したファイルを読みに行かないように）。
        """
        with self._lock:
            if any(job.active for job in self._jobs.values()):
                raise JobsBusy("プレビュー・完成版の作成や、動画の読み取りが終わってから、もう一度お試しください")
            for path in paths:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            self._jobs.clear()
            self._workspace.reset()

    def get(self, job_id: str) -> Job:
        """存在しない ID なら KeyError。"""
        return self._jobs[job_id]

    def latest_done(self, kind: str) -> Job | None:
        for job in reversed(self._jobs.values()):
            if job.kind == kind and job.status == "done" and job.path.exists():
                return job
        return None

    def finished_export(self, job_id: str) -> Job:
        """作り終えた完成版。無い・作っている途中・ファイルが消えているなら KeyError。"""
        job = self._jobs[job_id]
        if job.kind != "export" or job.status != "done" or not job.path.exists():
            raise KeyError(job_id)
        return job

    def clear_temporary(self) -> None:
        """プレビューとパネル単体の動画を消す。完成版 (output/) は消さない。"""
        with self._lock:
            if any(job.active for job in self._jobs.values()):
                raise JobsBusy("生成が終わってから、もう一度お試しください")
            shutil.rmtree(self._preview_dir, ignore_errors=True)
            self._workspace.clear_clips()

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _run(self, job: Job, segments: list[Segment], speed: float) -> None:
        job.status = "running"
        quality = PREVIEW_QUALITY if job.kind == "preview" else FULL_QUALITY
        # 作り途中のファイルを配信しないよう、書き終えてから置き換える
        tmp = job.path.with_suffix(".tmp.mp4")
        try:
            self._runner(segments, speed, tmp, quality=quality, progress=lambda done: setattr(job, "progress", done))
            tmp.replace(job.path)
        except Exception as e:
            # 原因は Mac のターミナルに残し、画面には次に取る操作だけを返す
            traceback.print_exc(file=sys.stderr)
            tmp.unlink(missing_ok=True)
            job.status, job.error = "failed", _DISK_FULL_MESSAGE if _is_disk_full(e) else _FAILED_MESSAGE
            return
        job.progress, job.status = 1.0, "done"
        if job.kind == "preview":
            self._remove_old_previews(job)

    def _remove_old_previews(self, keep: Job) -> None:
        with self._lock:
            for job in self._jobs.values():
                if job.kind == "preview" and job is not keep and not job.active and job.path != keep.path:
                    job.path.unlink(missing_ok=True)


def _is_disk_full(error: Exception) -> bool:
    if isinstance(error, subprocess.CalledProcessError):
        return b"No space left on device" in (error.stderr or b"")
    return isinstance(error, OSError) and error.errno == errno.ENOSPC


def _signature(kind: str, segments: list[Segment], speed: float) -> str:
    # 動画を消して同じ名前の別の動画を取り込んだとき、前の動画で作ったものを使い回さないよう、ファイルの違いも含める
    infos = {s.info.path: s.info for s in segments}
    stamps = {path: _stamp(info) for path, info in infos.items()}
    parts = [
        [str(s.info.path), stamps[s.info.path], s.clip.index, s.panel.position, round(s.clip.start, 3), round(s.clip.end, 3)]
        for s in segments
    ]
    payload = json.dumps({"kind": kind, "speed": speed, "parts": parts})
    return hashlib.sha256(payload.encode()).hexdigest()


def _stamp(info: VideoInfo) -> dict[str, int] | None:
    try:
        return file_stamp(info)
    except OSError:
        # 動画が手元で消されている。生成を始めてから、失敗として知らせる
        return None
