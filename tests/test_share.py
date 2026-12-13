import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
