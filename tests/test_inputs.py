import shutil
import tempfile
import unittest
from pathlib import Path

from setlog_join.inputs import find_videos


@unittest.skipIf(shutil.which("ffprobe") is None, "ffprobe が必要")
class FindVideosTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder / "broken.mp4").write_bytes(b"not a video")

    def test_names_the_unreadable_video(self):
        with self.assertRaises(ValueError) as ctx:
            find_videos(self.folder)
        self.assertIn("broken.mp4: 動画として読み取れませんでした", str(ctx.exception))

    def test_passes_unreadable_videos_to_the_callback_and_goes_on(self):
        skipped = []
        self.assertEqual(find_videos(self.folder, on_unreadable=lambda path, reason: skipped.append(path.name)), [])
        self.assertEqual(skipped, ["broken.mp4"])


if __name__ == "__main__":
    unittest.main()
