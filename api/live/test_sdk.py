"""Drive separate SDK/CLI invocations without touching the user's pairing or API key."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
import unittest

from farnaut_live import Live


class Commands:
    def profile(self, base, key, cert=None):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        root = self.home / ".config/farnaut"
        root.mkdir(parents=True)
        if cert:
            (root / "fixture.pem").write_bytes(cert.read_bytes())
        (root / "connection.json").write_text(json.dumps({
            "url": base, "key": key, "fingerprint": "fixture" if cert else ""}))
        self.env = dict(os.environ, USERPROFILE=home.name, HOME=home.name, FARNAUT_SESSION="fixture")
        self.env.pop("OPENAI_API_KEY", None)
        self.addCleanup(self.cmd, "stop")

    def cmd(self, *args, ok=True, mode="live"):
        cli = Path(__file__).resolve().parents[2] / "skills/farnaut/scripts/farnaut.py"
        call = subprocess.run([sys.executable, "-X", "utf8", "-B", str(cli), mode, *args], env=self.env,
                              capture_output=True, encoding="utf8", timeout=30)
        self.assertEqual(call.returncode, 0 if ok else 1, (call.stdout, call.stderr))
        return json.loads(call.stdout or call.stderr)


class ConcurrentHandoff(unittest.TestCase):
    def test_prepare_before_collecting_result(self):
        """Keep the Live reply pending until the caller completes independent preparation."""
        import secrets
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        from farnaut_live.__main__ import Capture, Control

        started, prepared = Event(), Event()

        def decide(capture, instruction):
            started.set()
            if not prepared.wait(5):
                raise TimeoutError()
            return {"ok": True, "reply": "Second item", "batches": []}

        capture = Capture({"shareable": True})
        capture.deadline = time.monotonic() + 30
        with tempfile.TemporaryDirectory() as home, ThreadingHTTPServer(("127.0.0.1", 0), Control) as app:
            app.capture = capture
            app.token = secrets.token_urlsafe()
            live = Live(session="handoff-test")
            live.path = Path(home) / "endpoint.json"
            live.path.write_text(json.dumps({"port": app.server_port, "token": app.token}))
            server = Thread(target=app.serve_forever, args=(.05,), daemon=True)
            server.start()
            try:
                with patch("farnaut_live.delegate.delegate", side_effect=decide) as delegate, \
                        ThreadPoolExecutor(max_workers=1) as worker:
                    capture.last = time.monotonic()
                    decision = worker.submit(live.do, "Choose one")
                    try:
                        self.assertTrue(started.wait(3))
                        self.assertEqual(live.status()["state"], "busy")
                        self.assertFalse(live.do("Another task")["ok"])
                        draft = Path(home) / "draft"
                        draft.mkdir()
                        self.assertFalse(decision.done())
                    finally:
                        prepared.set()
                    result = decision.result(timeout=5)
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["reply"], "Second item")
                    self.assertEqual(live.status()["state"], "running")
                    delegate.assert_called_once_with(capture, "Choose one")
            finally:
                app.shutdown()
                server.join()


class LocalSDK(Commands, unittest.TestCase):
    def setUp(self):
        self.change = Event()
        self.animate = Event()
        self.requests = []
        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *unused):
                pass

            def do_GET(handler):
                self.requests.append((handler.path, handler.headers.get("X-Farnaut-Task")))
                if handler.path.startswith("/v1/window/list"):
                    return handler.send_error(404)
                handler.send_response(200)
                handler.send_header("Content-Type", "multipart/x-mixed-replace; boundary=farnaut-frame")
                for k, v in zip(["Desktop-X", "Desktop-Y", "Desktop-Width", "Desktop-Height",
                                 "Image-Width", "Image-Height"], [-20, 0, 160, 90, 160, 90]):
                    handler.send_header("X-" + k, str(v))
                handler.end_headers()
                for i in range(750):
                    value = 1 + i % 2 if self.animate.is_set() else int(self.change.is_set())
                    data = b"\xff\xd8" + bytes([value]) + b"\xff\xd9"
                    try:
                        handler.wfile.write(f"--farnaut-frame\r\nContent-Type: image/jpeg\r\nContent-Length: 5\r\nX-Frame-Index: {i}\r\n\r\n".encode() + data + b"\r\n")
                    except OSError:
                        return
                    time.sleep(.08)
        http = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        self.profile(f"http://127.0.0.1:{http.server_port}", "fixture")

    def test_lifecycle(self):
        self.assertEqual(self.cmd("status")["state"], "stopped")
        start = self.cmd("start", "--region", "-20", "0", "160", "90", "--fps", "3", "--quality", "50")
        self.assertEqual(start["region"], [-20,0,160,90])
        self.assertTrue(start["canDelegate"])
        self.assertFalse(self.cmd("start", ok=False)["ok"])
        self.assertGreater(self.cmd("status")["frames"], start["frames"])
        out = self.home / "frame.jpg"
        self.assertFalse(self.cmd("frame", str(out), "--wait-change", "1")["changed"])
        self.assertFalse(out.exists())
        # Keep frames changing while the separate CLI process starts. A single
        # timed change can happen before it requests its baseline on a busy PC.
        self.animate.set()
        self.assertTrue(self.cmd("frame", str(out), "--wait-change", "4")["changed"])
        self.assertIn(out.read_bytes(), (b"\xff\xd8\x01\xff\xd9", b"\xff\xd8\x02\xff\xd9"))
        self.assertEqual(len(self.requests), 1)
        self.assertIsNone(self.requests[0][1])
        self.assertIn("quality=50", self.requests[0][0])
        self.assertIn("fps=3", self.requests[0][0])
        self.assertEqual(self.cmd("stop")["state"], "stopped")
        self.assertFalse(list((self.home / ".config/farnaut/live").glob("*.json")))

    def test_local_watch_pre_action_cursor_and_replay(self):
        from functools import partial
        watch = partial(self.cmd, mode="watch")
        self.addCleanup(watch, "stop")
        start = watch("start", "--region", "-20", "0", "160", "90")
        self.assertFalse(start["canDelegate"])
        self.assertEqual(self.cmd("status")["state"], "stopped")
        first = watch("frame", str(self.home / "before.jpg"))
        self.change.set()
        time.sleep(.3)
        second = watch("frame", str(self.home / "after.jpg"), "--since", first["cursor"], "--wait-change", "2")
        self.assertTrue(second["changed"])
        self.assertNotEqual(first["cursor"], second["cursor"])
        self.assertFalse(watch("frame", str(self.home / "none.jpg"), "--since", second["cursor"])["changed"])
        self.assertFalse((self.home / "none.jpg").exists())
        frames = watch("replay", str(self.home / "frames"))["frames"]
        self.assertTrue(1 <= len(frames) <= 3)
        self.assertGreater(frames[0]["agoMs"], frames[-1]["agoMs"])
        self.assertEqual(Path(frames[-1]["saved_to"]).read_bytes(), b"\xff\xd8\x01\xff\xd9")
        self.assertNotIn("jpeg", frames[-1])
        self.assertFalse(watch("frame", str(self.home / "bad.jpg"), "--since", "other.1", ok=False)["ok"])
        self.assertEqual(len(self.requests), 1)

    def test_scope_expiry(self):
        self.assertFalse(self.cmd("start", "--seconds", "3")["canDelegate"])
        self.assertIn("explicit", self.cmd("do", "read", ok=False)["error"])
        time.sleep(3.1)
        self.assertEqual(self.cmd("status")["state"], "stopped")
        self.assertFalse(self.cmd("start", "--region", "0", "0", "160", "90", ok=False)["ok"])

    def test_scoped_do_is_exclusive_and_cleans_up_even_on_failure(self):
        # A fake feed with no window endpoint must fail before any model access.
        opts = ("do","Read","--region","-20","0","160","90","--hwnd","0x11",
                "--allow","keyboard","--budget","120")
        self.assertFalse(self.cmd(*opts,ok=False)["ok"])
        self.assertEqual(self.cmd("status")["state"],"stopped")
        self.cmd("start","--region","-20","0","160","90")
        self.assertFalse(self.cmd(*opts,ok=False)["ok"])
        self.assertEqual(self.cmd("status")["state"],"running")
        self.assertEqual(self.cmd("stop")["state"],"stopped")

    def test_local_only_never_loads_model(self):
        from unittest.mock import patch
        from farnaut_live.__main__ import Capture
        capture = Capture({"shareable": False})
        with patch("farnaut_live.probe.api_key") as key:
            self.assertFalse(capture.execute("read")["ok"])
            key.assert_not_called()

    def test_live_extra_is_optional_and_checked_before_capture(self):
        from unittest.mock import patch
        from farnaut import Watch
        with patch("farnaut_live.find_spec",return_value=None), patch.object(Live, "start") as start:
            with self.assertRaisesRegex(ValueError, "pipx inject"):
                Live().do("Look",monitor=0)
            with self.assertRaisesRegex(ValueError, "pipx inject"):
                Live.setup()
            start.assert_not_called()
            with patch.object(Watch, "_start", return_value={"ok":True}):
                self.assertTrue(Watch().start(monitor=0)["ok"])

    def test_setup_does_not_echo_env(self):
        self.env["OPENAI_API_KEY"] = "test-env-only"
        result = self.cmd("setup")
        self.assertEqual(result, {"ok": True, "source": "OPENAI_API_KEY"})

    def test_limits(self):
        for options in (dict(seconds=301), dict(region=[0,0,0,3]), dict(quality=120), dict(fps=0)):
            with self.assertRaises(ValueError):
                Live().start(**options)


@unittest.skipUnless(os.name == "nt" and os.getenv("FARNAUT_TEST_EXE") and os.getenv("FARNAUT_TEST_SCREEN") == "1",
                     "requires a tray build and explicit local screen test")
class TraySDK(Commands, unittest.TestCase):
    def test_tray_watch(self):
        from api.test_host import HostTests
        from functools import partial
        self.addCleanup(HostTests.doClassCleanups)
        HostTests.setUpClass()
        self.profile(HostTests.base.removesuffix("/v1/"), HostTests.client.headers["X-Api-Key"], HostTests.ca)
        watch = partial(self.cmd, mode="watch")
        self.addCleanup(watch, "stop")
        watch("start", "--region", "20", "20", "400", "300", "--max-side", "200")
        frame = watch("frame", str(self.home / "a.jpg"))
        self.assertEqual(frame["size"], [200,150])
        view = watch("detail", str(self.home / "detail.png"), "199", "149")
        self.assertEqual([view[k] for k in ("x","y","width","height")], [196,96,224,224])
        self.assertTrue(view["frame"])
        self.assertTrue((self.home / "detail.png").read_bytes().startswith(b"\x89PNG"))
        self.assertTrue(watch("replay", str(self.home / "recent"))["frames"])
        self.assertEqual(watch("stop")["state"], "stopped")

    def test_tray_feed(self):
        from api.test_host import HostTests
        self.addCleanup(HostTests.doClassCleanups)
        HostTests.setUpClass()
        self.profile(HostTests.base.removesuffix("/v1/"), HostTests.client.headers["X-Api-Key"], HostTests.ca)
        start = self.cmd("start", "--region", "20", "20", "200", "100")
        self.assertEqual(start["region"], [20,20,200,100])
        self.assertTrue(start["adaptive"])
        time.sleep(1.1)
        out = self.home / "demo.jpg"
        self.assertIn("saved_to", self.cmd("frame", str(out)))
        self.assertTrue(out.read_bytes().startswith(b"\xff\xd8"))
        self.assertGreater(self.cmd("status")["frames"], start["frames"])
        self.assertEqual(self.cmd("stop")["state"], "stopped")
