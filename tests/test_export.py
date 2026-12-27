import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from setlog_join.export import export_panel_clip
from setlog_join.ffmpeg import gray_frames
from setlog_join.join import Segment, join_segments
from setlog_join.panels import Panel
from setlog_join.probe import probe
from setlog_join.segments import Clip, split_video

PANEL = Panel(position=0, x=0, y=0, width=64, height=64)
# 輝度で塗り分けた 3 つのクリップ
LEVELS = (40, 120, 200)


@unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg が必要")
class ClipBoundaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_keeps_exactly_the_frames_of_the_clip(self):
        # 30fps の 61・62 枚は、境目の時刻がミリ秒で割り切れない。丸めると先頭が 1 枚欠けるか、次のクリップが 1〜2 枚混ざっていた
        for frames in (60, 61, 62):
            info = self._video(frames)
            for i, level in enumerate(LEVELS):
                with self.subTest(frames=frames, clip=i + 1):
                    out = self.tmp / "clip.mp4"
                    export_panel_clip(info, self._clip(i, frames), PANEL, out)
                    self.assertEqual(self._levels(out), [level] * frames)

    def test_clips_do_not_drift_when_the_video_has_dropped_frames(self):
        # 15 枚に 1 枚が落ちた 30fps の動画。平均のフレームレート (28) で時刻を数えると、後ろのクリップほど境目がずれる
        path = self.tmp / "dropped.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(self._video(60).path), "-vf", "select='not(eq(mod(n,15),7))'",
             "-fps_mode", "passthrough", "-enc_time_base", "1:600", str(path)],
            check=True,
        )
        info = probe(path)
        clips = split_video(info)
        self.assertEqual(len(clips), len(LEVELS))
        for clip, level in zip(clips, LEVELS):
            with self.subTest(clip=clip.index):
                out = self.tmp / "clip.mp4"
                export_panel_clip(info, clip, PANEL, out)
                self.assertEqual(set(self._levels(out)), {level})

    def test_no_frame_leaks_from_the_next_clip_when_the_timing_is_uneven(self):
        for name, options in {
            # フレームの間隔が、最大 10 ミリ秒揺れる
            "jitter": ["-vf", "settb=1/90000,setpts='PTS+0.01*random(1)/TB'"],
            # 映像が、音声より 50 ミリ秒・0.3 秒遅れて始まる
            "late-50ms": ["-f", "lavfi", "-t", "6", "-i", "sine", "-vf", "settb=1/90000,setpts='PTS+0.05/TB'"],
            "late-300ms": ["-f", "lavfi", "-t", "6", "-i", "sine", "-vf", "settb=1/90000,setpts='PTS+0.3/TB'"],
        }.items():
            path = self.tmp / f"{name}.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(self._video(60).path), *options,
                 "-fps_mode", "passthrough", "-enc_time_base:v", "1:90000", "-video_track_timescale", "90000", str(path)],
                check=True,
            )
            info = probe(path)
            clips = split_video(info)
            self.assertEqual(len(clips), len(LEVELS))
            for clip, level in zip(clips, LEVELS):
                with self.subTest(video=name, clip=clip.index):
                    out = self.tmp / "clip.mp4"
                    export_panel_clip(info, clip, PANEL, out)
                    levels = self._levels(out)
                    self.assertEqual(set(levels), {level})
                    self.assertAlmostEqual(len(levels), 60, delta=1)

    def test_joined_video_has_no_frame_from_unselected_clips(self):
        info = self._video(62)
        out = self.tmp / "joined.mp4"
        # 2 番目のクリップを除外してつなぐ
        join_segments([Segment(info, self._clip(i, 62), PANEL) for i in (0, 2)], 1.0, out)
        self.assertEqual(self._levels(out), [LEVELS[0]] * 62 + [LEVELS[2]] * 62)

    def _clip(self, index: int, frames: int) -> Clip:
        return Clip(index + 1, index * frames / 30, (index + 1) * frames / 30)

    def _video(self, frames: int):
        path = self.tmp / f"{frames}.mp4"
        a, b, c = LEVELS
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=30",
             "-frames:v", str(frames * 3),
             "-vf", f"format=gray,geq=lum='if(lt(N,{frames}),{a},if(lt(N,{frames * 2}),{b},{c}))',format=yuv420p", str(path)],
            check=True,
        )
        return probe(path)

    def _levels(self, path: Path) -> list[int]:
        """フレームごとに、いちばん近い塗り分けの輝度。"""
        frames = gray_frames("-i", str(path), width=64, height=64)
        return [min(LEVELS, key=lambda level: abs(level - np.median(frame))) for frame in frames]


if __name__ == "__main__":
    unittest.main()
