"""Controller tests that never touch a real desktop."""
import base64
import contextlib
import io
import json
import re
import shlex
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "farnaut" / "scripts"))
import farnaut


class CliTests(unittest.TestCase):
    def setUp(self):
        self.parser = farnaut.parser_for()
        self.client = farnaut.Client({"url": "https://test", "key": "test", "fingerprint": "abc"})

    def test_shell_partial_output_and_timeout(self):
        self.client.request = Mock(return_value=dict(stdout="one\r\ntwo\r\n", stderr="warning\r\n",
                                                     exitCode=-1, timedOut=True, truncated=True))
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "stdin", io.StringIO()), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = self.client.shell(self.parser.parse_args(["shell", "Write-Output one"]))
        self.assertEqual(code, 124)
        self.assertEqual(stdout.getvalue(), "one\ntwo\n")
        self.assertTrue(stderr.getvalue().startswith("warning\n"))
        self.assertIn("truncated", stderr.getvalue())
        self.assertIn("before retrying", stderr.getvalue())

    def test_arrange_exact_handle_and_check_effect(self):
        row = dict(hwnd="0x0012", pid=100, isActive=False, rect=dict(x=0, y=0, w=350, h=300))
        self.client.request = Mock(return_value={"windows":[row]})
        self.client.powershell = Mock(return_value=dict(exitCode=0, timedOut=False))
        args = self.parser.parse_args("arrange 0x12 right --region -350 0 700 300".split())
        self.assertTrue(self.client.perform(args)["ok"])
        self.assertIn("$owner -ne 100", self.client.powershell.call_args.args[0])
        with self.assertRaises(ValueError):
            self.client.arrange("title", "left", [0,0,700,300])
        self.client.request.side_effect = [{"windows":[row]}, {"windows":[dict(row,pid=101)]}]
        self.assertEqual(self.client.perform(args)["outcome"],"unknown")

    def test_commands(self):
        cases = [
            (["keys", "ctrl+shift+s", "--count", "2"], {"combo": ["ctrl", "shift", "s"], "count": 2}),
            (["click", "-4", "123", "--modifiers", "shift", "--hwnd", "0x1234"],
             {"x": -4, "y": 123, "modifiers": ["shift"], "expectedHwnd": "0x1234"}),
            (["drag", "1", "2", "3", "4", "--duration", "300"], {"fromX": 1, "fromY": 2, "toX": 3, "toY": 4, "durationMs": 300}),
            (["scroll", "-3"], {"amount": -3}),
            (["click", "@775", "--wait-close"], {"target": "@775", "waitClose": True}),
            (["type", "@333", "hello"], {"target": "@333", "text": "hello", "useClipboard": False}),
            (["batch", "click 5 9", "pause 80", "keys ctrl+a", 'type "你好 world"'],
             {"actions": [{"type": "click", "x": 5, "y": 9}, {"type": "wait", "ms": 80},
                          {"type": "keys", "combo": ["ctrl", "a"]}, {"type": "type", "text": "你好 world", "useClipboard": False}]}),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(farnaut.input_data(self.parser.parse_args(args)), expected)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.parser.parse_args(["click", "--args", "{}"])

    def test_public_note_is_sent_once_outside_the_input(self):
        opts = self.parser.parse_args(["--note", "检查窗口", "click", "3", "4"])
        self.assertEqual(farnaut.input_data(opts), {"x": 3, "y": 4})
        settings = {"url": "https://test", "key": "test", "fingerprint": ""}
        client = farnaut.Client(settings, note=opts.note)
        client.http.request = Mock(return_value=Mock(status_code=200, content=b"", headers={}))
        client.request("window/list", image=True)
        headers = client.http.request.call_args.kwargs["headers"]
        self.assertEqual(base64.b64decode(headers["X-Farnaut-Note"]).decode(), opts.note)
        client.request("window/list", image=True)
        self.assertNotIn("X-Farnaut-Note", client.http.request.call_args.kwargs["headers"])
        for value in (" ", "x" * 97, "a\nb"):
            with self.assertRaises(ValueError):
                farnaut.Client(settings, note=value)

    def test_after_capture(self):
        self.client.request = Mock(return_value={"ok": True, "afterCapture": {"format": "jpg",
                                   "data": base64.b64encode(b"jpeg").decode()}})
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "after.jpg"
            result = self.client.perform(self.parser.parse_args(["move", "0", "8", "--out", str(out), "--after", "0"]))
            self.client.request.assert_called_once_with("input/pointer", {"actions": [
                {"type": "move", "x": 0, "y": 8}], "captureAfterMs": 0, "monitor": 0})
            self.assertEqual(out.read_bytes(), b"jpeg")
            self.assertNotIn("data", result["afterCapture"])

    def test_task_identity_is_independent_of_observation_session(self):
        with patch.dict(farnaut.os.environ, FARNAUT_SESSION="项目 42"):
            client = farnaut.Client({"url": "https://test", "key": "test", "fingerprint": "abc"})
        key = client.headers["X-Farnaut-Task"]
        self.assertRegex(key, "^[a-f0-9]{64}$")
        client.request = Mock(return_value={"ok": True})
        self.assertFalse(client.perform(self.parser.parse_args(["task", "start"]))["checkedInput"])
        client.request.assert_called_with("agent/task", {"action": "start", "session": key})
        client.request.return_value = {"ok": True, "checkedInput": True}
        self.assertTrue(client.task("status")["checkedInput"])
        client.session = "different observation baseline"
        client.task("done")
        client.request.assert_called_with("agent/task", {"action": "done", "session": key})
        with self.assertRaises(ValueError):
            client.task("start", " ")

    def test_upgrade_reads_existing_pairing_in_place(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(farnaut.os.environ, {
                "CLAWDOS_SESSION": "legacy", "CLAWDOS_CONTEXT": "0"}, clear=True):
            profile = Path(directory) / "farnaut"
            previous = profile.with_name("clawdos")
            previous.mkdir()
            settings = {"url": "https://old", "key": "dummy", "fingerprint": "abc"}
            old = previous / "connection.json"
            old.write_text(json.dumps(settings))
            with patch.object(farnaut, "CONFIG", profile):
                client = farnaut.Client()
                self.assertEqual(client.ca, str(previous / "abc.pem"))
                self.assertEqual(client.session, "legacy")
                self.assertFalse(client.context_enabled)
                self.assertEqual(client.headers["X-Clawdos-Task"], client.headers["X-Farnaut-Task"])
                self.assertFalse(profile.exists())
                profile.mkdir()
                new = profile / "connection.json"
                new.write_text(json.dumps(dict(settings, url="https://new")))
                with patch.dict(farnaut.os.environ, FARNAUT_SESSION="current", FARNAUT_CONTEXT="1"):
                    current = farnaut.Client()
                    self.assertEqual(current.session, "current")
                    self.assertTrue(current.context_enabled)
                    self.assertEqual(current.base, "https://new")
                    self.assertEqual(current.ca, str(profile / "abc.pem"))
                    self.assertNotIn("X-Clawdos-Task", current.headers)
                new.write_text("{")
                with self.assertRaises(ValueError):
                    farnaut.Client()
                self.assertEqual(json.loads(old.read_text()), settings)

    def test_context_is_compact_and_per_conversation(self):
        response = Mock(status_code=200)
        self.client.http.get = Mock(return_value=response)
        state = "app=demo hwnd=0x12345678 focus=edit"
        response.json.return_value = {"ctx": state}
        self.client.context_enabled = True
        with tempfile.TemporaryDirectory() as directory, patch.object(farnaut, "CONFIG", Path(directory)):
            self.assertEqual(self.client.before_turn("one"), state)
            self.assertIsNone(self.client.before_turn("one"))
            self.assertEqual(self.client.before_turn("two"), state)
            self.client.session = "one"
            response.headers = {"X-Farnaut-Context": state}
            self.assertEqual(self.client._with_context({}, response), {})
            response.headers["X-Farnaut-Context"] = state + " dialog"
            self.assertEqual(self.client._with_context({}, response), {"ctx": state + " dialog"})
            for path in (Path(directory) / "context").iterdir():
                self.assertRegex(path.read_text(), "^[a-f0-9]{64}$")
            self.client.http.get.side_effect = farnaut.requests.Timeout()
            self.assertIsNone(self.client.before_turn("three"))
            self.client.context_enabled = False
            self.client.http.get.reset_mock()
            self.assertIsNone(self.client.before_turn("one"))
            self.client.http.get.assert_not_called()

    def test_frame_routes_and_image_options(self):
        self.client.request = Mock(return_value={"ok": True})
        self.client.perform(self.parser.parse_args(["click", "5", "13", "--from", "abcd"]))
        self.client.request.assert_called_once_with("input/pointer", {"actions": [
            {"type": "click", "x": 5, "y": 13, "frame": "abcd"}]})
        opts = self.parser.parse_args(["screenshot", "--region", "-1900", "40", "300", "200",
                                       "--quality", "50", "--max-side", "150"])
        self.assertEqual(farnaut.screen_request(opts, "capture"), ("screen/region/capture",
            {"x": -1900, "y": 40, "width": 300, "height": 200, "format": "jpg", "quality": 50, "maxSide": 150}))
        self.client.request.reset_mock()
        for cmd in ["click @12 --from abc", "click @12 --count 2", "click @bad", "type @34", "scroll 1 --from abc",
                    "keys ctrl+a --quality 42", "type @12 example --clipboard", "screenshot bad.png --quality 50",
                    "wait --timeout 4", "wait app --stable", "screenshot --max-side 0"]:
            with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                self.client.perform(self.parser.parse_args(cmd.split()))
        self.client.request.assert_not_called()

    def test_skill_examples(self):
        root = Path(farnaut.__file__).parents[1]
        text = (root / "SKILL.md").read_text(encoding="utf-8")
        commands = re.findall(r"(?:^|\x60)farnaut ([^\x60\n]+)", text, re.MULTILINE)
        self.assertGreater(len(commands), 20)
        for command in commands:
            with self.subTest(command=command):
                opts = self.parser.parse_args(shlex.split(command))
                if opts.action in (*farnaut.INPUTS, "batch"):
                    farnaut.input_data(opts)
                if opts.action in ("record", "stream", "screenshot"):
                    farnaut.screen_request(opts, "capture" if opts.action == "screenshot" else "stream")

    def test_unknown_input_outcome_and_missing_capture(self):
        self.client.request = Mock(side_effect=farnaut.requests.Timeout())
        result = self.client.perform(self.parser.parse_args(["click", "@400", "--verify", "saved"]))
        self.assertEqual(result["outcome"], "unknown")
        self.client.request.assert_called_once_with("input/checked",
            {"actions": [{"type": "click", "target": "@400"}], "verify": "saved"}, timeout=45)
        self.client.request = Mock(return_value={"ok": True})
        result = self.client.perform(self.parser.parse_args(["keys", "ctrl+s", "--out", "missing.jpg"]))
        self.assertEqual(result["outcome"], "executed")

    def test_checked_receipts(self):
        self.client.request = Mock(return_value={"ok":True})
        def run(text):
            return self.client.perform(self.parser.parse_args(shlex.split(text)))
        run("keys ctrl+s --hwnd 0x0011 --dialog --timeout 1.25")
        self.client.request.assert_called_once_with("input/checked", dict(
            actions=[dict(type="keys",combo=["ctrl","s"])], expectedHwnd="0x0011",dialog=True,timeoutMs=1250), timeout=45)
        self.client.request.reset_mock()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"check.png"
            self.client.request.return_value = dict(ok=False,executedCount=2,verified=False,outcome="executed",
                afterCapture=dict(data=base64.b64encode(b"crop").decode(),format="png"))
            result = run(f'batch "keys ctrl+a" "type value" --verify Saved --out \'{path}\' --region -80 24 60 35')
            self.assertEqual(path.read_bytes(), b"crop")
            self.assertEqual(result["executedCount"],2)
            self.assertNotIn("data",result["afterCapture"])
            self.assertFalse(result["verified"])
            self.assertEqual(self.client.request.call_args.args[1]["region"],dict(x=-80,y=24,width=60,height=35))
        self.client.request.reset_mock()
        for args in ("--timeout 2","--verify Saved --timeout 16","--region 0 0 20 20",
                     "--out file.png","--out file.png --region 0 0 20 20 --max-side 64",
                     "--out bad.jpg --region 0 0 0 30","--out bad.jpg --dialog"):
            with self.subTest(args=args), self.assertRaises(ValueError):
                run("click @123 "+args)
        self.client.request.assert_not_called()

    def test_old_tray_never_replays_checked_input(self):
        response = Mock(status_code=404, content=b"", headers={})
        response.json.return_value = {}
        self.client.http.request = Mock(return_value=response)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            self.client.perform(self.parser.parse_args(["keys", "ctrl+s", "--dialog"]))
        self.assertEqual(json.loads(err.getvalue())["outcome"], "notExecuted")
        self.client.http.request.assert_called_once()

    def test_private_view_options(self):
        self.client.request = Mock()
        for command in ("observe --ocr", "observe --layout --region 0 0 2 3", "observe --visual xyz",
                        "observe --web --monitor 0", "wait --stable --gone", "observe --quality 50"):
            with self.assertRaises(ValueError):
                self.client.perform(self.parser.parse_args(command.split()))
        self.client.request.assert_not_called()

    def test_empty_ui_suggests_capture_without_taking_one(self):
        self.client.session = None
        self.client.request = Mock(return_value={"controls": [], "more": False})
        result = self.client.perform(self.parser.parse_args(["observe"]))
        self.assertEqual(result["next"], "screenshot")
        self.client.request.assert_called_once_with("agent/observe", params={"find": None, "limit": 16}, timeout=6)

    def test_observe_specific_window(self):
        self.client.session = None
        self.client.request = Mock(return_value={"hwnd": "0xABCDEF01", "windowBound": True, "controls": []})
        args = self.parser.parse_args("observe --web --hwnd 0xabcdef01 --find Attach".split())
        result = self.client.perform(args)
        self.assertNotIn("next", result)
        path, data = self.client.request.call_args.args
        self.assertEqual((path, data["hwnd"], data["web"]), ("agent/observe/window", "0xabcdef01", True))
        self.client.request.return_value = {"hwnd": "0x12345678", "windowBound": True}
        with self.assertRaisesRegex(ValueError, "Window identity"):
            self.client.perform(args)
        for flags in ("--hwnd invalid", "--hwnd 0xABCDEF01 --visual", "--hwnd 0xABCDEF01 --layout"):
            with self.assertRaisesRegex(ValueError, "--hwnd"):
                self.client.perform(self.parser.parse_args(["observe", *flags.split()]))

    def test_ambiguous_window(self):
        window = {"processName": "notepad", "title": "Untitled"}
        self.client.request = Mock(return_value={"windows": [window, window]})
        with self.assertRaisesRegex(ValueError, "Several"):
            self.client.perform(self.parser.parse_args(["focus", "notepad"]))
        self.client.request.assert_called_once_with("window/list")

    def test_pair_checks_certificate_first(self):
        code = json.dumps({"url": "https://127.0.0.1:17171", "key": "unused", "fingerprint": "BAD"})
        with tempfile.TemporaryDirectory() as directory, patch.object(farnaut, "CONFIG", Path(directory)), \
            patch.object(farnaut.ssl, "get_server_certificate", return_value="-----BEGIN CERTIFICATE-----\neA==\n-----END CERTIFICATE-----"), \
            patch.object(farnaut.Client, "request") as request:
            with self.assertRaisesRegex(ValueError, "mismatch"):
                farnaut.pair(code)
            request.assert_not_called()
            self.assertEqual(list(Path(directory).iterdir()), [])
