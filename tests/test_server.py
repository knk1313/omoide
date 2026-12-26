from datetime import date, timedelta
import io
import tempfile
import time
import unittest
from urllib.parse import quote
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from setlog_join.auth import ShareAuth
from setlog_join import runtime
from setlog_join.jobs import JobManager, JobsBusy
from setlog_join.panels import Panel
from setlog_join.probe import VideoInfo
from setlog_join.scan import ScannedClip, VideoScan
from setlog_join.segments import Clip
from setlog_join.server import GATE_COOKIE, SESSION_COOKIE, create_app
from setlog_join.cache import video_key
from setlog_join.storage import Storage, default_storage
from setlog_join.workspace import Workspace

PASSWORD = "correct horse"


def _scan(video: Path) -> VideoScan:
    panels = [Panel(position=i, x=0, y=i * 360, width=640, height=360) for i in range(3)]
    info = VideoInfo(video, 4.0, 30.0, 640, 1080, None)
    clips = [
        ScannedClip(Clip(1, 0.0, 2.0), [panels[0], panels[2]]),
        ScannedClip(Clip(2, 2.0, 4.0), [panels[1]]),
    ]
    return VideoScan(info=info, panels=panels, clips=clips)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.web_dir = Path(tmp.name)
        (self.web_dir / "assets").mkdir()
        (self.web_dir / "index.html").write_text("<!doctype html><title>omoide</title>")
        (self.web_dir / "assets" / "app.js").write_text("console.log('app')")
        self.data_dir = Path(tmp.name) / "data"
        self.data_dir.mkdir()
        video = self.data_dir / "setlog.mov"
        video.write_bytes(b"video")
        self.workspace = Workspace(
            [_scan(video)], self.data_dir / "project.json", self.data_dir / "thumbnails", self.data_dir / "clips",
        )
        self.clock = FakeClock()
        self.auth = ShareAuth(PASSWORD, 3600, clock=self.clock)
        self.client = TestClient(create_app(self.workspace, self.auth, self.web_dir), follow_redirects=False)

    def open_share(self) -> None:
        self.client.get(f"/p/{self.auth.token}")

    def login(self) -> None:
        self.open_share()
        self.assertEqual(self.client.post("/api/session/login", json={"password": PASSWORD}).status_code, 200)


class GateTest(ServerTestCase):
    def test_hides_everything_without_the_share_url(self):
        for path in ("/", "/clips", "/assets/app.js", "/api/health"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_wrong_token_is_404(self):
        self.assertEqual(self.client.get("/p/wrong").status_code, 404)
        self.assertNotIn(GATE_COOKIE, self.client.cookies)

    def test_non_ascii_token_and_cookies_are_treated_as_wrong(self):
        self.assertEqual(self.client.get("/p/共有").status_code, 404)
        cookie = {"cookie": f"{GATE_COOKIE}=é".encode("latin-1")}
        self.assertEqual(self.client.get("/", headers=cookie).status_code, 404)
        self.login()
        cookie = {"cookie": f"{GATE_COOKIE}={self.auth.token}; {SESSION_COOKIE}=é".encode("latin-1")}
        self.assertEqual(TestClient(self.client.app).get("/api/health", headers=cookie).status_code, 401)

    def test_share_url_sets_a_strict_http_only_cookie_and_redirects(self):
        response = self.client.get(f"/p/{self.auth.token}")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")
        cookie = response.headers["set-cookie"].lower()
        for attribute in ("httponly", "samesite=strict", "path=/", "max-age="):
            self.assertIn(attribute, cookie)

    def test_screen_is_visible_after_opening_the_share_url(self):
        self.open_share()
        self.assertIn("<title>omoide</title>", self.client.get("/").text)
        self.assertIn("<title>omoide</title>", self.client.get("/clips").text)
        self.assertEqual(self.client.get("/assets/app.js").status_code, 200)


    def test_browser_checks_for_a_new_screen_every_time(self):
        self.open_share()
        for path in ("/", "/clips", "/assets/app.js"):
            with self.subTest(path=path):
                first = self.client.get(path)
                self.assertEqual(first.headers["cache-control"], "no-cache")
                # 画面が変わっていなければ、中身は送り直さない
                again = self.client.get(path, headers={"if-none-match": first.headers["etag"]})
                self.assertEqual((again.status_code, again.headers["cache-control"]), (304, "no-cache"))
        old = self.client.get("/").headers["etag"]
        (self.web_dir / "index.html").write_text("<!doctype html><title>omoide 2</title>")
        updated = self.client.get("/", headers={"if-none-match": old})
        self.assertIn("omoide 2", updated.text)


class LoginTest(ServerTestCase):
    def test_api_requires_login(self):
        self.open_share()
        self.assertEqual(self.client.get("/api/health").status_code, 401)

    def test_login_with_the_right_password(self):
        self.login()
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_wrong_password_gives_the_same_generic_error(self):
        self.open_share()
        response = self.client.post("/api/session/login", json={"password": "wrong"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "パスワードが違います"})
        self.assertNotIn(SESSION_COOKIE, self.client.cookies)

    def test_rejects_overlong_passwords_without_hashing(self):
        self.open_share()
        response = self.client.post("/api/session/login", json={"password": "x" * 10_000})
        self.assertEqual(response.status_code, 422)

    def test_login_is_throttled(self):
        self.open_share()
        for _ in range(5):
            self.client.post("/api/session/login", json={"password": "wrong"})
        response = self.client.post("/api/session/login", json={"password": PASSWORD})
        self.assertEqual(response.status_code, 429)
        self.assertIn("retry-after", response.headers)

    def test_login_needs_the_share_url_first(self):
        response = self.client.post("/api/session/login", json={"password": PASSWORD})
        self.assertEqual(response.status_code, 404)

    def test_logout_ends_the_session(self):
        self.login()
        self.assertEqual(self.client.post("/api/session/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/health").status_code, 401)

    def test_forged_session_cookie_is_rejected(self):
        self.open_share()
        self.client.cookies.set(SESSION_COOKIE, "forged")
        self.assertEqual(self.client.get("/api/health").status_code, 401)

    def test_everything_is_gone_after_expiry(self):
        self.login()
        self.clock.now += 3600
        for path in ("/", "/api/health", f"/p/{self.auth.token}"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 410)


class ScreenTest(ServerTestCase):
    def test_unknown_api_is_404_not_index(self):
        self.login()
        response = self.client.get("/api/unknown")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.headers["content-type"], "application/json")

    def test_does_not_expose_api_docs(self):
        self.login()
        for path in ("/docs", "/openapi.json"):
            with self.subTest(path=path):
                self.assertNotIn("openapi", self.client.get(path).text.lower())

    def test_explains_when_screen_is_not_built(self):
        with tempfile.TemporaryDirectory() as empty:
            client = TestClient(create_app(self.workspace, self.auth, Path(empty)))
            client.get(f"/p/{self.auth.token}")
            self.assertIn("npm run build", client.get("/").text)


class ClipsApiTest(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.login()

    def test_project_summary(self):
        body = self.client.get("/api/project").json()
        self.assertEqual(body["speed"], 1.0)
        self.assertEqual((body["total_count"], body["selected_count"]), (3, 3))
        self.assertAlmostEqual(body["estimated_seconds"], 6.0)
        self.assertEqual(body["videos"], [{"name": "setlog", "created_at": None, "metadata_date": None, "date": None, "panel_count": 3}])
        self.assertEqual(body["frame"], {"width": 640, "height": 360})
        self.client.post("/api/clips/select-all", json={"selected": False})
        self.assertIsNone(self.client.get("/api/project").json()["frame"])

    def test_lists_clips_with_media_urls(self):
        clips = self.client.get("/api/clips").json()
        self.assertEqual([c["id"] for c in clips], ["setlog/001-1", "setlog/001-3", "setlog/002-2"])
        thumbnail_url, video_url = clips[1].pop("thumbnail_url"), clips[1].pop("video_url")
        self.assertRegex(thumbnail_url, r"^/media/thumbnails/setlog/001-3\?v=[0-9a-f]{8}$")
        self.assertEqual(video_url, thumbnail_url.replace("/thumbnails/", "/clips/"))
        self.assertEqual(clips[1], {
            "id": "setlog/001-3", "video": "setlog", "clip": 1, "panel": 3, "label": "ユーザー3", "width": 640, "height": 360,
            "start": 0.0, "duration": 2.0, "selected": True,
        })

    def test_media_urls_change_when_another_video_takes_the_same_name(self):
        # URL が同じだと、ブラウザーに残った前の動画のサムネイルとクリップが出る
        def urls() -> set[str]:
            return {clip[key] for clip in self.client.get("/api/clips").json() for key in ("thumbnail_url", "video_url")}

        before = urls()
        self.assertEqual(urls(), before)
        self.assertEqual(self.client.delete("/api/videos/setlog").status_code, 200)
        video = self.data_dir / "setlog.mov"
        video.write_bytes(b"another video")
        self.workspace.add_scan(_scan(video))
        after = urls()
        self.assertEqual(len(after), len(before))
        self.assertFalse(after & before)

    def test_lists_clips_even_if_the_video_file_is_gone(self):
        (self.data_dir / "setlog.mov").unlink()
        self.assertEqual(len(self.client.get("/api/clips").json()), 3)

    def test_media_urls_work_for_names_with_url_symbols(self):
        video = self.data_dir / "旅行 #1 100%?.mov"
        video.write_bytes(b"video")
        scan = _scan(video)
        self.workspace.add_scan(scan)
        folder = self.data_dir / "thumbnails" / video_key(scan.info)
        folder.mkdir(parents=True)
        (folder / "001-1.jpg").write_bytes(b"jpeg")
        clip = next(c for c in self.client.get("/api/clips").json() if c["id"] == "旅行 #1 100%?/001-1")
        self.assertEqual(self.client.get(clip["thumbnail_url"]).content, b"jpeg")
        self.assertEqual(clip["video_url"], clip["thumbnail_url"].replace("/thumbnails/", "/clips/"))

    def test_toggles_a_clip_and_persists_it(self):
        response = self.client.patch("/api/clips/setlog/001-3", json={"selected": False})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["selected"])
        self.assertEqual(self.client.get("/api/project").json()["selected_count"], 2)
        self.assertIn("setlog/001-3", (self.data_dir / "project.json").read_text())

    def test_select_all(self):
        self.assertEqual(self.client.post("/api/clips/select-all", json={"selected": False}).json()["selected_count"], 0)
        self.assertEqual(self.client.post("/api/clips/select-all", json={"selected": True}).json()["selected_count"], 3)

    def test_select_all_for_one_user(self):
        body = self.client.post("/api/clips/select-all", json={"selected": True, "panel": 2, "only": True}).json()
        self.assertEqual(body["selected_count"], 1)
        clips = {c["id"]: c["selected"] for c in self.client.get("/api/clips").json()}
        self.assertEqual(clips, {"setlog/001-1": False, "setlog/001-3": False, "setlog/002-2": True})
        self.assertEqual(self.client.post("/api/clips/select-all", json={"selected": True, "panel": 4}).status_code, 422)

    def test_updates_speed(self):
        body = self.client.patch("/api/settings", json={"speed": 2}).json()
        self.assertEqual(body["speed"], 2.0)
        self.assertAlmostEqual(body["estimated_seconds"], 3.0)
        self.assertEqual(self.client.patch("/api/settings", json={"speed": 3}).status_code, 422)

    def test_unknown_or_malicious_ids_are_404(self):
        # "../" はクライアントが送る前に正規化して API に届かないので、エンコードした形で確かめる
        for path in ("/api/clips/setlog/009-1", "/api/clips/setlog%2F..%2F..%2Fetc%2Fpasswd", "/api/clips/%2Fetc%2Fpasswd"):
            with self.subTest(path=path):
                self.assertEqual(self.client.patch(path, json={"selected": True}).status_code, 404)
        for path in ("/media/clips/setlog/009-1", "/media/thumbnails/..%2F..%2Fetc%2Fpasswd"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_serves_thumbnail(self):
        path = self.workspace.thumbnail_path(self.workspace.get("setlog/001-1"))
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xff\xd8jpeg")
        response = self.client.get("/media/thumbnails/setlog/001-1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/jpeg")
        self.assertEqual(self.client.get("/media/thumbnails/setlog/001-3").status_code, 404)

    def test_serves_clip_with_range_requests(self):
        data = bytes(range(256)) * 8
        path = self.data_dir / "clip.mp4"
        path.write_bytes(data)
        with mock.patch.object(Workspace, "clip_path", return_value=path):
            full = self.client.get("/media/clips/setlog/001-1")
            partial = self.client.get("/media/clips/setlog/001-1", headers={"Range": "bytes=0-99"})
            outside = self.client.get("/media/clips/setlog/001-1", headers={"Range": "bytes=99999-"})
        self.assertEqual((full.status_code, full.headers["content-type"]), (200, "video/mp4"))
        self.assertEqual(full.headers["accept-ranges"], "bytes")
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(partial.headers["content-range"], f"bytes 0-99/{len(data)}")
        self.assertEqual(partial.content, data[:100])
        self.assertEqual(outside.status_code, 416)


class JobsApiTest(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.free = 10**12

        def runner(segments, speed, out, quality, progress):
            # 選んだパネルの数で、中身が変わる
            out.write_bytes(b"0123456789" * 100 + bytes([len(segments)]))
            progress(1.0)

        self.jobs = JobManager(self.workspace, self.data_dir / "previews", self.data_dir / "output", runner,
                               free_bytes=lambda path: self.free)
        self.addCleanup(self.jobs.shutdown)
        self.client = TestClient(create_app(self.workspace, self.auth, self.web_dir, self.jobs), follow_redirects=False)
        self.login()

    def wait(self, job: dict) -> dict:
        for _ in range(500):
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.01)
            job = self.client.get(f"/api/jobs/{job['id']}").json()
        self.fail("job did not finish")

    def test_preview_then_play_it(self):
        self.assertEqual(self.client.get("/media/preview").status_code, 404)
        response = self.client.post("/api/preview")
        self.assertEqual(response.status_code, 202)
        job = self.wait(response.json())
        self.assertEqual((job["status"], job["progress"]), ("done", 1.0))
        preview = self.client.get(job["url"], headers={"Range": "bytes=0-9"})
        self.assertEqual(preview.status_code, 206)
        self.assertEqual(preview.content, b"0123456789")

    def test_export_then_download_it_as_an_attachment(self):
        self.assertEqual(self.client.get("/download/output/nope").status_code, 404)
        job = self.wait(self.client.post("/api/export").json())
        response = self.client.get(job["url"])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-disposition"].startswith("attachment;"))
        self.assertIn("omoide-", response.headers["content-disposition"])

    def test_download_returns_the_video_made_from_the_current_selection(self):
        everything = self.wait(self.client.post("/api/export").json())
        self.client.patch("/api/clips/setlog/001-3", json={"selected": False})
        fewer = self.wait(self.client.post("/api/export").json())
        # 選択を元に戻すと、前に作った完成版を使い回す。最後に作ったものではなく、その完成版を返す
        self.client.patch("/api/clips/setlog/001-3", json={"selected": True})
        again = self.wait(self.client.post("/api/export").json())
        self.assertEqual(self.client.get(again["url"]).content[-1], 3)
        self.assertEqual(self.client.get(fewer["url"]).content[-1], 2)
        self.assertEqual(everything["id"], again["id"])

    def test_download_uses_the_chosen_name(self):
        job = self.wait(self.client.post("/api/export").json())
        response = self.client.get(job["url"], params={"name": "9月の旅行"})
        self.assertEqual(response.status_code, 200)
        # 日本語の名前は RFC 5987 の形 (filename*) で送る
        self.assertIn("filename*=utf-8''9%E6%9C%88%E3%81%AE%E6%97%85%E8%A1%8C.mp4", response.headers["content-disposition"])

    def test_errors_tell_the_user_what_to_do(self):
        self.client.post("/api/clips/select-all", json={"selected": False})
        response = self.client.post("/api/preview")
        self.assertEqual(response.status_code, 422)
        self.assertIn("クリップを選んでください", response.json()["detail"])

        self.client.post("/api/clips/select-all", json={"selected": True})
        self.free = 0
        response = self.client.post("/api/export")
        self.assertEqual(response.status_code, 507)
        self.assertIn("空き容量", response.json()["detail"])

    def test_unknown_job_is_404(self):
        self.assertEqual(self.client.get("/api/jobs/nope").status_code, 404)

    def test_clear_temporary(self):
        self.wait(self.client.post("/api/preview").json())
        self.assertEqual(self.client.delete("/api/temporary").status_code, 200)
        self.assertEqual(self.client.get("/media/preview").status_code, 404)


class VideosApiTest(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.upload_dir = self.data_dir / "input"
        self.analyzed = []

        def analyze(path):
            if path.read_bytes() == b"broken":
                from setlog_join.jobs import AnalysisError
                raise AnalysisError("Setlogの書き出し動画として読み取れませんでした")
            self.analyzed.append(path)
            scan = _scan(path)
            return scan

        # 偽の動画なので、サムネイルは作らない
        patcher = mock.patch.object(Workspace, "ensure_thumbnails")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.jobs = JobManager(self.workspace, self.data_dir / "previews", self.data_dir / "output",
                               free_bytes=lambda path: 10**12)
        self.addCleanup(self.jobs.shutdown)
        self.client = TestClient(
            create_app(self.workspace, self.auth, self.web_dir, self.jobs, upload_dir=self.upload_dir, analyze=analyze),
            follow_redirects=False,
        )
        self.login()

    def upload(self, name: str, data: bytes):
        return self.client.post("/api/videos", content=data, headers={"X-File-Name": quote(name)})

    def wait(self, job: dict) -> dict:
        for _ in range(500):
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.01)
            job = self.client.get(f"/api/jobs/{job['id']}").json()
        self.fail("job did not finish")

    def test_upload_adds_the_video_after_analysis(self):
        response = self.upload("9月の旅行.mov", b"video bytes")
        self.assertEqual(response.status_code, 202)
        job = self.wait(response.json())
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["result"]["name"], "9月の旅行")
        self.assertEqual((self.upload_dir / "9月の旅行.mov").read_bytes(), b"video bytes")
        names = [v["name"] for v in self.client.get("/api/project").json()["videos"]]
        self.assertIn("9月の旅行", names)
        self.assertEqual(len(self.client.get("/api/clips").json()), 6)

    def test_failed_analysis_removes_the_file_and_explains(self):
        job = self.wait(self.upload("broken.mp4", b"broken").json())
        self.assertEqual(job["status"], "failed")
        self.assertIn("Setlogの書き出し動画", job["error"])
        self.assertFalse((self.upload_dir / "broken.mp4").exists())

    def test_thumbnail_failure_does_not_leave_the_job_running(self):
        with mock.patch.object(Workspace, "ensure_thumbnails", side_effect=RuntimeError("ffmpeg failed")):
            job = self.wait(self.upload("trip.mp4", b"trip video").json())
        self.assertEqual(job["status"], "failed")
        self.assertIn("もう一度", job["error"])
        self.assertFalse((self.upload_dir / "trip.mp4").exists())

    def test_rejects_other_files(self):
        response = self.upload("photo.jpg", b"x")
        self.assertEqual(response.status_code, 415)
        self.assertIn("MP4かMOV", response.json()["detail"])

    def test_upload_requires_login(self):
        self.client.post("/api/session/logout")
        self.assertEqual(self.upload("a.mp4", b"x").status_code, 401)

    def test_sets_and_clears_the_video_date(self):
        response = self.client.patch("/api/videos/setlog", json={"date": "2026-09-19"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["date"], "2026-09-19")
        self.assertEqual(self.client.get("/api/project").json()["videos"][0]["date"], "2026-09-19")
        self.assertEqual(self.client.patch("/api/videos/setlog", json={"date": None}).json()["date"], None)

    def test_rejects_bad_dates_and_unknown_videos(self):
        self.assertEqual(self.client.patch("/api/videos/setlog", json={"date": "2026-02-30"}).status_code, 422)
        self.assertEqual(self.client.patch("/api/videos/nope", json={"date": "2026-09-19"}).status_code, 404)

    def test_rejects_dates_after_today(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        response = self.client.patch("/api/videos/setlog", json={"date": tomorrow})
        self.assertEqual(response.status_code, 422)
        self.assertIn("明日以降の日付は入力できません", response.json()["detail"])
        self.assertEqual(self.client.patch("/api/videos/setlog", json={"date": date.today().isoformat()}).status_code, 200)

    def test_rejects_a_date_another_video_already_has(self):
        self.wait(self.upload("later.mp4", b"another video").json())
        self.assertEqual(self.client.patch("/api/videos/setlog", json={"date": "2026-09-19"}).status_code, 200)
        response = self.client.patch("/api/videos/later", json={"date": "2026-09-19"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("「setlog」の撮影日", response.json()["detail"])
        # 同じ動画に同じ日付を入れ直すのは受け付ける
        self.assertEqual(self.client.patch("/api/videos/setlog", json={"date": "2026-09-19"}).status_code, 200)

    def test_rejects_the_same_video_uploaded_twice(self):
        job = self.wait(self.upload("copy.mov", b"video").json())
        self.assertEqual(job["status"], "failed")
        self.assertIn("「setlog」として取り込み済み", job["error"])
        self.assertFalse((self.upload_dir / "copy.mov").exists())
        self.assertEqual([v["name"] for v in self.client.get("/api/project").json()["videos"]], ["setlog"])

    def test_deletes_a_video_with_its_file_panels_and_records(self):
        self.wait(self.upload("later.mp4", b"another video").json())
        self.client.patch("/api/videos/setlog", json={"date": "2026-09-19"})
        self.client.patch("/api/clips/setlog/001-3", json={"selected": False})
        thumbnails = self.data_dir / "thumbnails" / video_key(self.workspace.find_video("setlog").info)
        thumbnails.mkdir(parents=True)

        response = self.client.delete("/api/videos/setlog")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([v["name"] for v in response.json()["videos"]], ["later"])
        self.assertFalse((self.data_dir / "setlog.mov").exists())
        self.assertFalse(thumbnails.exists())
        self.assertTrue(all(c["video"] == "later" for c in self.client.get("/api/clips").json()))
        # 消した動画の除外と撮影日の記録は残さない
        saved = (self.data_dir / "project.json").read_text()
        self.assertNotIn("setlog", saved)
        self.assertEqual(self.client.delete("/api/videos/setlog").status_code, 404)

    def test_cannot_delete_while_generating(self):
        with mock.patch.object(JobManager, "generating", return_value=True):
            response = self.client.delete("/api/videos/setlog")
        self.assertEqual(response.status_code, 409)
        self.assertIn("作り終えてから", response.json()["detail"])
        self.assertTrue((self.data_dir / "setlog.mov").exists())

    def test_delete_requires_login(self):
        self.client.cookies.clear()
        self.open_share()
        self.assertEqual(self.client.delete("/api/videos/setlog").status_code, 401)
        self.assertTrue((self.data_dir / "setlog.mov").exists())

    def test_videos_are_ordered_by_the_entered_date(self):
        self.wait(self.upload("later.mp4", b"v").json())
        self.client.patch("/api/videos/later", json={"date": "2026-01-01"})
        self.client.patch("/api/videos/setlog", json={"date": "2026-02-01"})
        names = [v["name"] for v in self.client.get("/api/project").json()["videos"]]
        self.assertEqual(names, ["later", "setlog"])
        self.assertEqual(self.client.get("/api/clips").json()[0]["video"], "later")


class StorageApiTest(ServerTestCase):
    """保存先の設定（GET/PUT /api/storage）と、データを消す（DELETE /api/data）。"""

    def setUp(self):
        super().setUp()
        self.app_dir = self.data_dir / "app"
        self.app_dir.mkdir()
        self.store = Storage(input=self.data_dir / "input", output=self.data_dir / "output", work=self.data_dir / "work")
        self.store.input.mkdir()
        (self.store.input / ".gitkeep").touch()
        (self.store.input / "setlog.mov").write_bytes(b"video")
        self.store.output.mkdir()
        (self.store.output / "omoide-1.mp4").write_bytes(b"done")
        self.store.cache.mkdir(parents=True)
        (self.store.cache / "scan.json").write_text("{}")
        self.jobs = JobManager(self.workspace, self.store.previews, self.store.output, free_bytes=lambda path: 10**12)
        self.addCleanup(self.jobs.shutdown)
        self.client = TestClient(
            create_app(self.workspace, self.auth, self.web_dir, self.jobs, upload_dir=self.store.input, storage=self.store),
            follow_redirects=False,
        )
        self.login()

    def app_mode(self):
        """単体アプリとして動いている状態にする。"""
        for patcher in (
            mock.patch.object(runtime, "FROZEN", True),
            mock.patch.object(runtime, "app_dir", return_value=self.app_dir),
            mock.patch.object(runtime, "bundle_dir", return_value=self.app_dir / "_internal"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_development_shows_the_folders_but_cannot_change_them(self):
        body = self.client.get("/api/storage").json()
        self.assertFalse(body["editable"])
        self.assertEqual(body["current"]["input"], str(self.store.input))
        self.assertEqual(body["usage"]["input"], {"count": 1, "bytes": 5})
        self.assertEqual(body["presets"], [])
        response = self.client.put("/api/storage", json=default_storage(self.data_dir / "other").to_json())
        self.assertEqual(response.status_code, 409)
        self.assertIn("開発環境", response.json()["detail"])

    def test_app_saves_a_new_place_for_the_next_start(self):
        self.app_mode()
        target = default_storage(self.data_dir / "Movies" / "omoide")
        response = self.client.put("/api/storage", json=target.to_json())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["pending"], target.to_json())
        # 使っている保存先は、次に起動するまで変えない
        self.assertEqual(response.json()["current"], self.store.to_json())
        self.assertTrue((self.store.input / "setlog.mov").exists())
        self.assertEqual(self.client.delete("/api/storage/pending").json()["pending"], None)

    def test_app_rejects_an_unusable_place(self):
        self.app_mode()
        response = self.client.put("/api/storage", json={**self.store.to_json(), "output": "relative/out"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("フルパス", response.json()["detail"])

    def test_clear_data_removes_everything_and_starts_empty(self):
        response = self.client.delete("/api/data")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["videos"], [])
        self.assertEqual(self.client.get("/api/clips").json(), [])
        self.assertEqual(sorted(p.name for p in self.store.input.iterdir()), [".gitkeep"])
        self.assertEqual(list(self.store.output.iterdir()), [])
        self.assertFalse(self.store.work.exists())

    def test_cannot_clear_while_making_a_video(self):
        with mock.patch.object(JobManager, "clear_data", side_effect=JobsBusy("作成が終わってから")):
            response = self.client.delete("/api/data")
        self.assertEqual(response.status_code, 409)
        self.assertTrue((self.store.input / "setlog.mov").exists())


class ErrorResponseTest(ServerTestCase):
    def test_validation_errors_are_explained_in_plain_words(self):
        self.login()
        response = self.client.patch("/api/settings", json={"speed": "fast"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"detail": "送られた内容が正しくありません。画面を再読み込みしてから、もう一度お試しください"})

    def test_unexpected_errors_return_a_next_step_and_log_the_cause(self):
        self.login()
        client = TestClient(create_app(self.workspace, self.auth, self.web_dir), raise_server_exceptions=False)
        client.cookies = self.client.cookies
        with mock.patch.object(Workspace, "summary", side_effect=RuntimeError("disk exploded")), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            response = client.get("/api/project")
        self.assertEqual(response.status_code, 500)
        self.assertIn("Mac側で問題が起きました", response.json()["detail"])
        self.assertNotIn("disk exploded", response.text)
        self.assertIn("disk exploded", stderr.getvalue())


class MediaAuthTest(ServerTestCase):
    def test_media_requires_login(self):
        self.open_share()
        for path in ("/media/thumbnails/setlog/001-1", "/media/clips/setlog/001-1", "/media/preview",
                     "/download/output", "/api/clips", "/api/project", "/api/jobs/x"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)


if __name__ == "__main__":
    unittest.main()
