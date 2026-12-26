import contextlib
import io
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from setlog_join import share
from setlog_join.storage import default_storage


class PrepareTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for patcher in (
            mock.patch.object(share, "port_available", return_value=True),
            mock.patch("uvicorn.Server"),
            mock.patch("uvicorn.Config"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_app_uses_the_folder_it_serves_as_the_input(self):
        store = default_storage(self.root)
        folder = self.root / "elsewhere"
        with mock.patch("setlog_join.server.create_app") as create_app:
            share.prepare("password", 60, store, folder, host="127.0.0.1", report=lambda message: None)
        kwargs = create_app.call_args.kwargs
        self.assertEqual(kwargs["upload_dir"], folder)
        # 「すべてのデータを消す」が、配信していない既定の input/ の動画を消さないようにする
        self.assertEqual(kwargs["storage"].input, folder)
        self.assertEqual(kwargs["storage"].output, store.output)
        self.assertEqual(kwargs["storage"].work, store.work)

    def test_tells_which_folder_is_missing_when_its_disk_is_not_connected(self):
        # 外したディスクの場所（/Volumes/SSD など）は作れない。親がファイルの場所で、同じ失敗を起こす
        (self.root / "Volumes").touch()
        missing = default_storage(self.root / "Volumes" / "SSD" / "omoide")
        here = default_storage(self.root)
        for label, store in (("動画", missing), ("作業用ファイル", replace(here, work=missing.work))):
            with self.subTest(label=label), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(share.ShareError) as ctx:
                    share.prepare("password", 60, store, store.input, host="127.0.0.1", report=lambda message: None)
                self.assertIn(f"{label}の保存先「{self.root / 'Volumes' / 'SSD'}", str(ctx.exception))
                self.assertIn("つないでから", str(ctx.exception))

    @unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg が必要")
    def test_skips_unreadable_videos_and_shares_the_rest(self):
        store = default_storage(self.root)
        store.input.mkdir()
        good = store.input / "good.mp4"
        # Setlog の書き出しのように、黒い背景に 3 段のカードを並べる
        cards = ",".join(f"drawbox=x=8:y={y}:w=224:h=96:color=gray:t=fill,drawbox=x=40:y={y + 20}:w=90:h=60:color=white:t=fill"
                         for y in (8, 112, 216))
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=240x320:r=30:d=2", "-vf", cards,
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(good)], check=True)
        # コピーの途中で切れた動画（目次だけ届いたもの、先頭だけのもの）
        data = good.read_bytes()
        (store.input / "header-only.mp4").write_bytes(data[:data.find(b"mdat") + 8])
        (store.input / "broken.mp4").write_bytes(b"not a video")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            shared = share.prepare("password", 60, store, store.input, host="127.0.0.1", report=lambda message: None)
        self.assertEqual((shared.videos, shared.panels), (1, 3))
        self.assertIn("broken.mp4 は読み飛ばします", err.getvalue())
        self.assertIn("header-only.mp4 は読み飛ばします", err.getvalue())


if __name__ == "__main__":
    unittest.main()
