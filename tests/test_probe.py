import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from setlog_join.probe import probe
from setlog_join.scan import scan_video


@unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg が必要")
class ProbeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_uses_the_size_after_applying_the_rotation(self):
        # 縦の動画を横に寝かせて保存し、「90 度回して見せる」と記録したファイル
        upright, sideways, rotated = (self.tmp / f"{name}.mp4" for name in ("upright", "sideways", "rotated"))
        card = "testsrc=size=280x120:rate=30:duration=2,pad=320:160:20:20"
        self._ffmpeg("-f", "lavfi", "-i", card, "-vf", "split=3[a][b][c];[a][b][c]vstack=3", "-pix_fmt", "yuv420p", str(upright))
        self._ffmpeg("-i", str(upright), "-vf", "transpose=1", "-pix_fmt", "yuv420p", str(sideways))
        self._ffmpeg("-display_rotation", "90", "-i", str(sideways), "-c", "copy", str(rotated))

        info = probe(rotated)

        self.assertEqual((info.width, info.height), (320, 480))
        # カードの位置も、寝かせずに保存した動画と同じになる
        self.assertEqual(scan_video(info).panels, scan_video(probe(upright)).panels)

    def test_dropped_frames_do_not_lower_the_frame_rate(self):
        path = self.tmp / "dropped.mp4"
        self._ffmpeg(
            "-f", "lavfi", "-i", "testsrc=size=64x64:rate=30:duration=4", "-vf", "select='not(eq(mod(n,15),7))'",
            "-fps_mode", "passthrough", "-enc_time_base", "1:600", "-pix_fmt", "yuv420p", str(path),
        )
        self.assertEqual(probe(path).fps, 30.0)

    def test_uses_the_average_when_frames_are_irregular(self):
        # 間隔がばらばらだと、r_frame_rate は 240 のように実際よりずっと大きくなる
        path = self.tmp / "irregular.mp4"
        self._ffmpeg(
            "-f", "lavfi", "-i", "testsrc=size=64x64:rate=30:duration=4", "-vf", "setpts='PTS+if(mod(N,7),0,0.004/TB)'",
            "-fps_mode", "passthrough", "-enc_time_base", "1:90000", "-pix_fmt", "yuv420p", str(path),
        )
        self.assertAlmostEqual(probe(path).fps, 30.0, places=1)

    def _ffmpeg(self, *args: str) -> None:
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


if __name__ == "__main__":
    unittest.main()
