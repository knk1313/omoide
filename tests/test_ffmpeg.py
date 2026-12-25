import contextlib
import io
import shutil
import subprocess
import traceback
import unittest

from setlog_join import ffmpeg


@unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg が必要")
class RunTest(unittest.TestCase):
    def test_the_reason_given_by_ffmpeg_reaches_the_log(self):
        # 失敗の詳細はトレースバックとしてログに残す。終了コードだけでは、原因が分からない
        with contextlib.redirect_stderr(io.StringIO()) as log:
            try:
                ffmpeg.run("-i", "/no/such/video.mp4", "-f", "null", "-")
            # 呼び出し側は CalledProcessError として受け止めている
            except subprocess.CalledProcessError:
                traceback.print_exc()
        self.assertIn("returned non-zero exit status", log.getvalue())
        self.assertIn("No such file or directory", log.getvalue())


if __name__ == "__main__":
    unittest.main()
