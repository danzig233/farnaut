"""Run against a private, short-lived Windows build. Desktop input requires explicit opt-in."""
import asyncio
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
import uuid

import requests


def last_input_time():
    stamp = (ctypes.c_uint32 * 2)(8, 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(stamp)):
        raise OSError("Cannot check last desktop input")
    return stamp[1]


@unittest.skipUnless(os.name == 'nt' and os.environ.get("FARNAUT_TEST_EXE"), "set FARNAUT_TEST_EXE to a portable Windows build")
class HostTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.home = Path(folder.name)
        exe = Path(os.environ["FARNAUT_TEST_EXE"]).resolve()
        if not os.getenv("FARNAUT_TEST_LOCAL_BUILD"):
            exe = shutil.copyfile(exe, cls.home / "Farnaut.exe")
        cls.config = cls.home / "settings.json"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.base = f"https://127.0.0.1:{port}/v1/"
        env = {key: value for key, value in os.environ.items() if not key.startswith(("FARNAUT_", "CLAWDOS_"))}
        env.update(FARNAUT_CONFIG=str(cls.config), FARNAUT_PORT=str(port), DOTNET_ROOT=str(cls.home),
                   DOTNET_BUNDLE_EXTRACT_BASE_DIR=str(cls.home / "runtime"))
        # Simulate a tray launch from PowerShell 7, including a separate user module path.
        cls.pwsh_modules = cls.home / "PowerShell7" / "Modules"
        cls.custom_modules = cls.home / "Custom" / "Modules"
        cls.pwsh_modules.mkdir(parents=True)
        cls.custom_modules.mkdir(parents=True)
        (cls.pwsh_modules.parent / "pwsh.exe").touch()
        native = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "Modules"
        env["PSMODULEPATH"] = os.pathsep.join([str(cls.pwsh_modules), str(cls.custom_modules),
                                               os.getenv("PSModulePath") or str(native)])
        cls.ca = cls.home / "farnaut-127.0.0.1.pem"
        # Exercise the same tray lifecycle as a normal desktop launch. Only the
        # disposable profile opts in to showing action summaries.
        Path(str(cls.config) + ".show-notes").touch()
        host = subprocess.Popen([exe, "--terminal", "--tls"], cwd=cls.home, env=env)
        cls.tray_pid = host.pid
        cls.addClassCleanup(host.wait, 10)
        cls.addClassCleanup(host.terminate)
        for _ in range(150):
            if host.poll() is not None:
                raise RuntimeError(f"Host failed to start ({host.returncode})")
            try:
                if cls.ca.exists() and requests.get(cls.base + "health", timeout=0.5, verify=str(cls.ca)).ok:
                    break
            except requests.RequestException:
                pass
            time.sleep(.1)
        else:
            raise RuntimeError("Host timed out")
        cls.client = requests.Session()
        cls.client.verify = str(cls.ca)
        cls.context = ssl.create_default_context(cafile=str(cls.ca))
        cls.addClassCleanup(cls.client.close)
        cls.client.headers.update({"X-Api-Key": json.loads(cls.config.read_text())["apiKey"]})

    def post(self, route, **data):
        return self.client.post(self.base + route, json=data, timeout=10)

    def test_auth(self):
        version = self.client.get(self.base + "health", timeout=5).json()["version"]
        self.assertRegex(version, r"^farnaut-\d+\.\d+\.\d+$")
        self.assertEqual(len(self.client.headers['X-Api-Key']), 64)
        self.assertEqual(requests.get(self.base + "env", timeout=2, verify=str(self.ca)).status_code, 401)
        self.assertEqual(self.post("shell/exec", command="not-allowed").status_code, 403)
        self.assertEqual(self.post("shell/exec", command="cmd", workingDir="..").status_code, 403)

    def test_agent_tasks(self):
        first, second = "a" * 64, "b" * 64
        headers = {"X-Farnaut-Task": first}

        def task(action, session=first):
            result = self.post("agent/task", action=action, session=session)
            self.assertEqual(result.status_code, 200, result.text)
            return result.json()

        idle = dict(ok=True, state="idle", activeTasks=0, sessionActive=False, showNotes=True, checkedInput=True)
        active = dict(ok=True, state="active", activeTasks=1, sessionActive=True, showNotes=True, checkedInput=True)
        try:
            for route in ("agent/task", "shell/exec"):
                denied = requests.post(self.base + route, headers=headers, timeout=5, verify=str(self.ca),
                                       json={"session": first, "action": "start"})
                self.assertEqual(denied.status_code, 401)
            for action, session in (("clear", first), ("start", None), ("start", "private name")):
                self.assertEqual(self.post("agent/task", action=action, session=session).status_code, 400)
            for route in ("health", "env", "agent/context", "agent/stats"):
                self.client.get(self.base + route, headers=headers, timeout=5).raise_for_status()
            self.assertEqual(task("status"), idle)
            self.assertEqual(task("start"), active)
            self.assertEqual(task("start"), active)
            self.assertEqual(self.post("shell/exec", command="not-allowed").status_code, 403)
            time.sleep(2.2)  # Outlast the transient desktop action hint.
            self.assertEqual(task("status"), active)
            self.assertEqual(task("start", second)["activeTasks"], 2)
            self.assertEqual(task("done"), dict(active, sessionActive=False))
            self.assertEqual(task("done"), dict(active, sessionActive=False))
            self.assertEqual(task("status", second), active)
            self.assertEqual(task("done", second), idle)
            self.client.get(self.base + "window/list", headers=headers, timeout=5).raise_for_status()
            self.assertEqual(task("status"), active)
            self.assertEqual(task("done"), idle)
            legacy = {"X-Clawdos-Task": first, "X-Clawdos-Context": "1"}
            result = self.client.get(self.base + "agent/observe?limit=41", headers=legacy, timeout=5)
            self.assertIn("X-Clawdos-Context", result.headers)
            self.assertEqual(task("status"), active)
            self.assertEqual(task("done"), idle)
        finally:
            task("done")
            task("done", second)

    @unittest.skipUnless(os.environ.get("FARNAUT_TEST_UI") == "1", "requires a visible desktop")
    def test_tray_overlay(self):
        u = ctypes.windll.user32
        session = uuid.uuid4().hex * 2

        def overlay():
            handle = 0
            while True:
                handle = u.FindWindowExW(None, handle, None, "Farnaut agent notes")
                if not handle:
                    return None
                pid = ctypes.c_ulong()
                u.GetWindowThreadProcessId(handle, ctypes.byref(pid))
                if pid.value == self.tray_pid and u.IsWindowVisible(handle):
                    return handle

        def note(text):
            encoded = base64.b64encode(text.encode()).decode("ascii")
            self.client.get(self.base + "window/list", headers={"X-Farnaut-Note": encoded}, timeout=5).raise_for_status()
            time.sleep(.65)
            hwnd = overlay()
            self.assertTrue(hwnd)
            self.assertNotEqual(hwnd, u.GetForegroundWindow())
            self.assertTrue(u.GetWindowLongW(hwnd, -20) & 0x80000)  # WS_EX_LAYERED
            return hwnd

        self.assertTrue(self.post("agent/task", action="start", session=session).json()["showNotes"])
        try:
            hwnd = note("检查窗口状态")
            self.assertEqual(note("已定位目标窗口，正在核对界面变化"), hwnd)
            time.sleep(4.6)
            self.assertIsNone(overlay())
            note("浮窗测试完成")
            time.sleep(1)
        finally:
            self.post("agent/task", action="done", session=session).raise_for_status()
        time.sleep(.6)
        self.assertIsNone(overlay())

    def test_agent_context(self):
        headers = {"X-Farnaut-Context": "1"}
        for route in ("agent/context", "agent/observe", "agent/wait", "screen/region/capture"):
            denied = requests.get(self.base + route, headers=headers, timeout=5, verify=str(self.ca))
            self.assertEqual(denied.status_code, 401)
            self.assertNotIn("X-Farnaut-Context", denied.headers)
        state = self.client.get(self.base + "agent/context", timeout=5).json()["ctx"]
        self.assertLessEqual(len(state), 84)
        self.assertRegex(state, r"^(app=[\w.-]+ hwnd=0x[A-F0-9]+ focus=\w+( dialog)?( admin)?( paused)?( local=(mouse|keys|both))?|desktop=\w+)$")
        self.assertEqual(self.client.get(self.base + "agent/observe?limit=41", timeout=5).status_code, 400)
        self.assertEqual(self.client.get(self.base + "agent/wait?control=x&stable=true", timeout=5).status_code, 400)
        self.assertEqual(self.post("input/click", target="@0").status_code, 409)
        self.assertEqual(self.post("input/click", target="@1", x=1, y=1).status_code, 400)
        self.assertEqual(self.post("input/agent", actions=[dict(type="move", frame="stale", x=0, y=0)]).status_code, 409)

    @unittest.skipUnless(os.environ.get("FARNAUT_TEST_UI") == "1", "opens and controls a disposable fixture")
    def test_desktop_fixture(self):
        def get(path, **params):
            resp = self.client.get(self.base + path, params=params, timeout=8)
            resp.raise_for_status()
            return resp.json()

        def exercise(title, monitor):
            for _ in range(80):
                env = get("env")
                if env["activeWindowTitle"] == title:
                    break
                time.sleep(.1)
            else:
                self.fail("Test window did not gain focus")
            hwnd = env["activeHwnd"]
            self.assertTrue(get("agent/wait", stable="true", timeoutMs=3000)["stable"])
            observed = get("agent/observe")
            self.assertTrue(observed["hwnd"] == hwnd and observed["title"] == title)
            items = {row["name"]: row for row in observed["controls"]}
            self.assertNotIn("IgnorePassword", items)
            field = items["DemoField"]["type"]
            save = items["DemoSave"]["click"]
            url = self.base + "input/type"
            typed = self.client.post(url, headers={"X-Farnaut-Context": "1"}, timeout=8,
                json=dict(expectedHwnd=hwnd, target=field, text="demo value", captureAfterMs=20,
                          monitor=monitor["index"], maxSide=480, quality=55))
            self.assertEqual(typed.status_code, 200)
            self.assertNotIn(title, typed.headers["X-Farnaut-Context"])
            self.assertNotIn("demo value", typed.headers["X-Farnaut-Context"])
            after = typed.json()["afterCapture"]
            self.assertTrue(after["frame"] and max(after["width"], after["height"]) <= 480)
            self.assertEqual(self.post("input/click", expectedHwnd=hwnd, target=save).status_code, 200)
            self.assertTrue(get("agent/wait", control="DemoSaved", timeoutMs=2000)["controls"])
            self.assertEqual(self.post("input/click", expectedHwnd=hwnd, target=save).status_code, 409)
            rect = next(w["rect"] for w in get("window/list")["windows"] if w["hwnd"] == hwnd)
            x, y = rect["x"] + 30, rect["y"] + 45
            self.assertTrue(monitor["x"] <= x < monitor["x"] + monitor["width"])
            self.assertTrue(monitor["y"] <= y < monitor["y"] + monitor["height"])
            shot = self.client.get(self.base + "screen/region/capture", timeout=5, params=dict(
                x=x, y=y, width=300, height=150, format="jpg", quality=50, maxSide=150))
            self.assertEqual(shot.status_code, 200)
            self.assertTrue(shot.content.startswith(b"\xff\xd8"))
            self.assertEqual((shot.headers["X-Image-Width"], shot.headers["X-Image-Height"]), ("150", "75"))
            frame = shot.headers["X-Frame-Id"]
            def move(u, v):
                return self.post("input/agent", expectedHwnd=hwnd, actions=[dict(type="move", x=u, y=v, frame=frame)])
            self.assertEqual(move(150, 1).status_code, 400)
            activity = last_input_time()
            before = get("env")
            self.assertTrue(move(49, 32).json()["ok"])
            current = get("env")
            self.assertEqual((current["agentPointer"]["x"], current["agentPointer"]["y"]), (x + 99, y + 65))
            if last_input_time() == activity:
                self.assertEqual((current["cursorX"], current["cursorY"]), (before["cursorX"], before["cursorY"]))
            else:
                self.assertNotEqual((current["cursorX"], current["cursorY"]), (x + 99, y + 65))
            close = get("agent/observe", find="DemoClose")["controls"][0]["click"]
            self.assertTrue(self.post("input/click", expectedHwnd=hwnd, target=close, waitClose=True).json()["ok"])
            self.assertEqual(self.post("input/click", target=close).status_code, 409)
            self.assertEqual(move(49, 32).status_code, 409)

        names = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.Screen]::AllScreens | "
            "Sort-Object @{Expression='Primary';Descending=$true},DeviceName | ForEach-Object DeviceName"],
            text=True, timeout=10).splitlines()
        displays = get("env")["monitors"]
        self.assertEqual(len(names), len(displays))
        for monitor, name in zip(displays, names):
            title = uuid.uuid4().hex
            with self.subTest(monitor=monitor["index"], scale=monitor["dpiScale"]), subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-STA", "-File", str(Path(__file__).with_name("fixture.ps1")),
                     title, name], creationflags=subprocess.CREATE_NEW_CONSOLE) as fixture:
                try:
                    exercise(title, monitor)
                finally:
                    if fixture.poll() is None:
                        fixture.terminate()

    def test_stream_auth_and_limits(self):
        url = self.base + "screen/stream"
        with requests.get(url, timeout=5, verify=str(self.ca), stream=True) as response:
            self.assertEqual(response.status_code, 401)
        for params in ({"seconds": 0}, {"seconds": 301}, {"fps": 0}, {"fps": 16}, {"monitor": -1},
                       {"quality": 0}, {"maxSide": 1921}, {"width": 100}):
            with self.subTest(params=params), self.client.get(url, params=params, timeout=5, stream=True) as response:
                self.assertEqual(response.status_code, 400)
        for op in ("stream", "capture"):
            for params in (dict(x=0, y=0, width=2147483647, height=1), dict(x=0, y=0, width=1, height=-1),
                           dict(x=0, y=0, width=3, height=5, monitor=0)):
                with self.client.get(self.base + "screen/region/" + op, params=params, timeout=5, stream=True) as response:
                    self.assertEqual(response.status_code, 400)

    @unittest.skipUnless(os.environ.get("FARNAUT_TEST_SCREEN") == "1", "requires a visible Windows desktop")
    def test_screen_stream(self):
        import sys
        from unittest.mock import patch
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "skills/farnaut/scripts"), *sys.path]):
            from farnaut_video import frames
        url = self.base + "screen/stream"
        # Test only framing, timing and multiplexing. Never store, display or log screen contents.
        with self.client.get(url, params={"fps": 2}, timeout=5, stream=True) as live:
            self.assertEqual(live.status_code, 200)
            self.assertIn("boundary=clawdos-frame", live.headers["Content-Type"])
            self.assertEqual(next(frames(live))[0], 0)
            start = time.monotonic()
            with self.client.get(url, params={"seconds": 1, "fps": 4}, headers={"X-Farnaut-Context": "0"},
                                 timeout=5, stream=True) as recording:
                self.assertEqual(recording.status_code, 200)
                self.assertIn("boundary=farnaut-frame", recording.headers["Content-Type"])
                for axis in ("Width", "Height"):
                    pixels = int(recording.headers["X-Image-" + axis])
                    self.assertTrue(0 < pixels <= 1920 and pixels % 2 == 0)
                with self.client.get(url, timeout=5, stream=True) as third:
                    self.assertEqual(third.status_code, 429)
                indices = [index for index, _ in frames(recording)]
                self.assertEqual(indices[0], 0)
                self.assertLess(indices[-1], 4)
                self.assertGreater(time.monotonic() - start, .85)
        time.sleep(.8)
        with self.client.get(url, timeout=5, stream=True) as again:
            self.assertEqual(again.status_code, 200)

    def test_window_scope_validation(self):
        for data in ({}, {"hwnd": "bad"}, {"hwnd": "0x00000000"}, {"hwnd": "0x00000000", "mode": "visual"}):
            self.assertEqual(self.post("agent/observe/window", **data).status_code, 400)

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_EXPLORER_HWND"), "requires a restored File Explorer test window")
    def test_explorer_observation(self):
        hwnd = os.environ["FARNAUT_TEST_EXPLORER_HWND"]
        windows = self.client.get(self.base + "window/list", timeout=5).json()["windows"]
        self.assertTrue(any(w["hwnd"] == hwnd and w["processName"].lower() == "explorer"
                            and not w["minimized"] for w in windows))
        # A no-match filter walks past the first few controls, including Explorer
        # containers with no UIA ControlType, without returning actual file names.
        response = self.post("agent/observe/window", hwnd=hwnd, find=uuid.uuid4().hex)
        response.raise_for_status()
        view = response.json()
        self.assertTrue(view["windowBound"])
        self.assertEqual(view["hwnd"], hwnd)
        self.assertEqual(view["controls"], [])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_BACKGROUND") == "1", "opens an inactive test form")
    def test_window_bound_references(self):
        title = uuid.uuid4().hex
        primary = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.Screen]::PrimaryScreen.DeviceName"],
            text=True, timeout=10).strip()
        fixture = subprocess.Popen(["powershell.exe", "-NoProfile", "-STA", "-File",
            str(Path(__file__).with_name("fixture.ps1")), title, primary, "-Background"],
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(fixture.wait, 10)
        self.addCleanup(fixture.terminate)
        def windows():
            return self.client.get(self.base + "window/list", timeout=5).json()["windows"]
        for _ in range(100):
            target = next((w for w in windows() if w["title"] == title), None)
            if target:
                break
            time.sleep(.1)
        self.assertIsNotNone(target)
        self.assertFalse(target["isActive"])
        def observe():
            view = self.post("agent/observe/window", hwnd=target["hwnd"]).json()
            self.assertTrue(view["windowBound"])
            self.assertEqual(view["title"], title)
            return {row["name"]: row for row in view["controls"]}
        controls = observe()
        self.assertNotIn("IgnorePassword", controls)
        field = dict(type="type", target=controls["DemoField"]["type"], text="demo value")
        self.assertFalse(self.post("input/agent", actions=[field], expectedHwnd=target["hwnd"]).json()["ok"])
        self.assertTrue(self.post("input/agent", actions=[field]).json()["ok"])
        self.assertFalse(next(w for w in windows() if w["title"] == title)["isActive"], "after field")
        save = dict(type="click", target=observe()["DemoSave"]["click"])
        self.assertEqual(self.post("input/agent", actions=[save], verify="DemoSaved").status_code, 400)
        checked = self.post("input/checked", actions=[save], verify="DemoSaved").json()
        self.assertTrue(checked["ok"],checked)
        self.assertEqual(checked["verification"]["state"],"appeared")
        for _ in range(12):
            if "DemoSaved" in observe():
                break
            time.sleep(.1)
        self.assertIn("DemoSaved", observe())
        self.assertFalse(next(w for w in windows() if w["title"] == title)["isActive"])
        self.assertFalse(self.post("input/agent", actions=[save]).json()["ok"])
        fixture.terminate()
        fixture.wait(5)
        self.assertFalse(self.post("input/agent", actions=[field]).json()["ok"])

    def test_exec(self):
        data = self.post("shell/exec", command="echo", args=["你好"]).json()
        self.assertEqual(data["stdout"].strip(), "你好")
        data = self.post("shell/exec", command="cmd", args=["/d", "/c", "exit 17"]).json()
        self.assertEqual(data["exitCode"], 17)
        self.assertFalse(data["ok"])

    def test_windows_powershell_modules(self):
        script = "(Get-Command Get-FileHash -ErrorAction Stop).Name; $env:PSModulePath"
        for data in (self.post("shell/exec", command="powershell", args=["-NoProfile", "-Command", script]).json(),
                     self.post("shell/session", session="modules", script=script).json()):
            self.assertTrue(data["ok"], data)
            self.assertIn("Get-FileHash", data["stdout"])
            self.assertNotIn(str(self.pwsh_modules), data["stdout"])
            self.assertIn(str(self.custom_modules), data["stdout"])
        self.post("shell/session", session="modules", script="exit")

    def test_persistent_shell(self):
        def run(script, name="test", timeout=6000):
            resp = self.post("shell/session", script=script, session=name, timeoutMs=timeout)
            resp.raise_for_status()
            return resp.json()
        self.assertEqual(self.post("shell/session", session="", script="echo x").status_code, 400)
        first = run('$a = "你好"; Set-Location $env:SystemRoot; [Console]::Write($PID)')
        self.assertTrue(first["ok"], first)
        try:
            second = run('Write-Output "$PID $a $($PWD.Path -eq $env:SystemRoot)"')
            self.assertEqual(second["stdout"].strip(), first["stdout"] + " 你好 True", second)
            self.assertEqual(run('Write-Output ($null -eq $a)', "other")["stdout"].strip(), "True")
            self.assertEqual(run("exit 8", "other")["exitCode"], 8)
            failed = run('throw "oops"')
            self.assertFalse(failed["ok"])
            self.assertIn("oops", failed["stderr"])
            self.assertTrue(run("[Console]::Write(('x'*1150000))")["truncated"])
            self.assertEqual(run('[Console]::Write($a)')["stdout"], "你好")
            self.assertTrue(run('Start-Sleep 15', timeout=1000)["timedOut"])
            self.assertEqual(run('Write-Output ($null -eq $a)')["stdout"].strip(), "True")
        finally:
            run("exit")

    def test_io(self):
        output = self.post("shell/exec", command="powershell", args=["-NoProfile", "-Command",
            "[Console]::Write([Console]::In.ReadToEnd());[Console]::Error.Write('oops')"], stdin="hi\n").json()
        self.assertEqual(output["stdout"], "hi\n")
        self.assertEqual(output["stderr"], "oops")
        data = self.post("shell/exec", command="powershell", args=["-NoProfile", "-Command",
            "[Console]::Write(('a'*1200000))"]).json()
        self.assertTrue(data["truncated"])
        self.assertLess(len(data["stdout"]), 1050000)
        data = self.post("shell/exec", command="powershell", args=["-NoProfile", "-Command",
            "Start-Sleep 20"], timeoutMs=1000).json()
        self.assertTrue(data["timedOut"])

    async def test_terminal(self):
        from websockets.asyncio.client import connect
        url = self.base.replace("https:", "wss:") + "shell/terminal?shell=cmd"
        async with connect(url, ssl=self.context, additional_headers={"X-Api-Key": self.client.headers["X-Api-Key"]}, proxy=None,
                     open_timeout=12, close_timeout=2) as ws:
            self.assertIsInstance(await asyncio.wait_for(ws.recv(), 5), bytes)
            await ws.send(json.dumps({"cols": 91, "rows": 28}))
            await ws.send(b"set TEST_VALUE=retained\r")
            await ws.send(b"echo RESULT_%TEST_VALUE%\r")
            await ws.send(b"exit 7\r")
            output = bytearray()
            while True:
                frame = await asyncio.wait_for(ws.recv(), 7)
                if isinstance(frame, str):
                    self.assertEqual(json.loads(frame), {"exitCode": 7})
                    break
                output.extend(frame)
            self.assertIn(b"RESULT_retained", output)
            await asyncio.wait_for(ws.wait_closed(), 5)
            self.assertEqual(ws.close_code, 1000)

    def test_inputs_are_checked_before_execution(self):
        for path, payload in [
            ("click", {"y": 100}),
            ("click", {"x": 0, "y": 0, "button": "lefft"}),
            ("keys", {"combo": ["ctrl", "unknown"]}),
            ("move", {"x": 0, "y": 0, "captureAfterMs": -1}),
            ("scroll", {"amount": 2, "x": 0}),
            ("batch", {"actions": [{"type": "wait", "ms": -1}]}),
        ]:
            with self.subTest(path=path):
                self.assertEqual(self.post("input/" + path, **payload).status_code, 400)
        data = self.post("input/batch", actions=[{"type": "wait", "ms": 0}, {"type": "click"}]).json()
        self.assertEqual((data["executedCount"], data["failedAtIndex"]), (0, 1))
        guard = self.post("input/keys", combo=["ctrl"], expectedHwnd="not-a-handle")
        self.assertEqual(guard.status_code, 409)
        self.assertEqual(guard.json()["executedCount"], 0)
        self.assertEqual(self.post("window/focus", titleContains=" ").status_code, 400)

    def test_cli(self):
        import sys
        env = dict(os.environ, USERPROFILE=str(self.home))
        env.pop("FARNAUT_SESSION", None)
        env.pop("CLAWDOS_SESSION", None)
        cert = ssl.PEM_cert_to_DER_cert(self.ca.read_text())
        code = json.dumps(dict(url=self.base[:-4], key=self.client.headers["X-Api-Key"],
                               fingerprint=hashlib.sha256(cert).hexdigest().upper()))
        pair = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c",
             'import sys;sys.path.insert(0,"skills/farnaut/scripts");import farnaut;farnaut.pair(sys.stdin.read())'],
             input=code, capture_output=True, text=True, encoding="utf-8", timeout=15, env=env)
        self.assertEqual(pair.returncode, 0, pair.stderr)
        def call(*args):
            return subprocess.run([sys.executable, "-X", "utf8", "-B", "skills/farnaut/scripts/farnaut.py", *args],
                                  input="", capture_output=True, text=True, encoding="utf-8", timeout=12, env=env)
        def task(action, *args):
            result = call("task", action, *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(task("start")["state"], "active")
        result = call("shell", 'Write-Output "你好 world"; exit 23')
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(result.stdout.strip(), "你好 world")
        result = call("shell", "exit 5")
        self.assertEqual(result.returncode, 5, result.stderr)
        result = call("batch", "pause 1", "--hwnd", "none")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["failedAtIndex"], 0)
        result = call("ls")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("entries", json.loads(result.stdout))
        self.assertTrue(task("status")["sessionActive"])
        self.assertEqual(task("done")["state"], "idle")
        env["FARNAUT_SESSION"] = "report-42"
        self.assertEqual(call("context").returncode, 0)
        self.assertEqual(task("status")["state"], "idle")
        self.assertEqual(call("ls").returncode, 0)
        self.assertTrue(task("status")["sessionActive"])
        del env["FARNAUT_SESSION"]
        self.assertFalse(task("status")["sessionActive"])
        self.assertEqual(task("done", "--session", "report-42")["state"], "idle")
        source = self.home / "source"
        source.write_bytes(bytes(range(256)))
        self.assertEqual(call("put", str(source), "test.bin").returncode, 0)
        self.assertEqual(call("get", "test.bin", str(self.home / "copy")).returncode, 0)
        self.assertEqual((self.home / "copy").read_bytes(), source.read_bytes())
        self.assertEqual(self.post("fs/delete", rootId=0, path=".", recursive=True).status_code, 403)

    async def test_disconnect(self):
        from websockets.asyncio.client import connect
        url = self.base.replace("https:", "wss:") + "shell/terminal?shell=cmd"
        # More than the concurrent connection limit. Subsequent shells need the slots released.
        for _ in range(6):
            async with connect(url, ssl=self.context, additional_headers={"X-Api-Key": self.client.headers["X-Api-Key"]}, proxy=None,
                         open_timeout=12, close_timeout=2) as ws:
                self.assertIsInstance(await asyncio.wait_for(ws.recv(), 5), bytes)
            await asyncio.sleep(.1)

    async def test_powershell_terminal(self):
        from websockets.asyncio.client import connect
        url = self.base.replace("https:", "wss:") + "shell/terminal"
        async with connect(url, ssl=self.context, additional_headers={"X-Api-Key": self.client.headers["X-Api-Key"]},
                     proxy=None, open_timeout=12, close_timeout=2) as ws:
            output = bytearray()
            sent = False
            deadline = time.monotonic() + 15
            while True:
                frame = await asyncio.wait_for(ws.recv(), max(.1, deadline - time.monotonic()))
                if isinstance(frame, str):
                    self.assertEqual(json.loads(frame)["exitCode"], 9)
                    break
                output.extend(frame)
                if b"\x1b[6n" in frame:
                    await ws.send(b"\x1b[1;1R")
                if not sent and b"PS " in output:
                    await ws.send(b"Write-Output (7000+421); exit 9\r")
                    sent = True
            self.assertIn(b"7421", output)

    @unittest.skipUnless(os.environ.get("FARNAUT_TEST_UI") == "1", "opens a disposable test form")
    def test_agent_flow(self):
        import sys
        from unittest.mock import patch
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "skills/farnaut/scripts"), *sys.path]):
            import farnaut
            import farnaut_observe
        controller = farnaut.Client(dict(url=self.base[:-4], key=self.client.headers["X-Api-Key"], fingerprint=""))
        self.addCleanup(controller.http.close)
        controller.ca = str(self.ca)
        parser = farnaut.parser_for()
        def run(*args):
            return controller.perform(parser.parse_args(args))
        def get(path, **params):
            response = self.client.get(self.base + path, params=params, timeout=8)
            response.raise_for_status()
            return response.json()
        title = uuid.uuid4().hex
        primary = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.Screen]::PrimaryScreen.DeviceName"],
            text=True, timeout=10).strip()
        with patch.object(farnaut, "CONFIG", self.home / "cache"), subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-STA", "-File", str(Path(__file__).with_name("fixture.ps1")),
                 title, primary, "-Advanced"], creationflags=subprocess.CREATE_NEW_CONSOLE) as fixture:
            try:
                for i in range(100):
                    if get("env")["activeWindowTitle"] == title:
                        break
                    if i == 15 and any(w["title"] == title for w in get("window/list")["windows"]):
                        run("focus", title)
                    time.sleep(.1)
                else:
                    self.fail("Fixture did not receive focus")
                self.assertTrue(run("wait", "--stable")["stable"])
                first = run("observe", "--session", "agent")
                self.assertTrue(first["title"] == title)
                items = {item["name"]: item for item in first["controls"]}
                hwnd = first["hwnd"]
                self.assertNotIn("IgnorePassword", items)
                self.assertFalse(items["DemoSave"]["enabled"])
                self.assertFalse(items["DemoChoice"]["checked"])
                second = run("observe")
                self.assertTrue(second["delta"])
                self.assertFalse(set(second).intersection({"added", "removed", "changed", "controls"}))
                layout = run("observe", "--layout", "--out", str(self.home))
                self.assertNotIn("frame", layout["images"][0])
                self.assertEqual(layout["controls"], first["controls"])
                rect = next(w["rect"] for w in get("window/list")["windows"] if w["hwnd"] == hwnd)
                x, y = rect["x"], rect["y"]
                region = ["--region", str(x+20), str(y+42), str(rect["w"]-40), str(rect["h"]-65)]
                if os.getenv("FARNAUT_MEASURE") == "1":
                    from api.measure_views import measure
                    for mode, args in (
                            ("text", ["observe", "--full"]), ("text-delta", ["observe"]),
                            ("original", ["screenshot", str(self.home/"original.png"), *region]),
                            ("layout", ["observe", "--layout", "--out", str(self.home)]),
                            ("visual", ["observe", "--visual", "--full", *region, "--out", str(self.home)]),
                            ("visual-delta", ["observe", "--visual", *region, "--out", str(self.home)])):
                        self.assertTrue(get("env")["activeWindowTitle"] == title)
                        print(json.dumps(measure(controller, run, "form", mode, args)), flush=True)
                def visual(*args):
                    return run("observe", "--visual", *args, *region, "--out", str(self.home), "--max-side", "512")
                real = visual(items["DemoChoice"]["click"])
                self.assertEqual([im["kind"] for im in real["images"]], ["overview", "detail"])
                for im in real["images"]:
                    self.assertTrue(im["frame"] and Path(im["saved_to"]).exists())
                    self.assertGreaterEqual(im["x"], x+20)
                    self.assertLessEqual(im["x"] + im["desktopWidth"], x+rect["w"]-20)
                self.assertTrue(visual()["delta"])
                Path(real["images"][0]["saved_to"]).unlink()
                self.assertNotIn("delta", visual())
                self.assertTrue(run("click", items["DemoChoice"]["click"], "--hwnd", hwnd)["ok"])
                changed = run("observe")
                self.assertTrue(any(i["after"].get("checked") for i in changed["changed"]))
                updates = visual()
                self.assertTrue(updates["delta"])
                self.assertTrue(any(im["kind"] == "change" for im in updates["images"]))
                self.assertEqual(self.post("input/click", target=items["DemoChoice"]["click"]).status_code, 409)
                ambiguous = run("batch", "pause 1", "--verify", "Demo", "--hwnd", hwnd)
                self.assertEqual(ambiguous["verification"]["state"], "ambiguous", ambiguous)
                self.assertFalse(ambiguous["verified"])
                # A previous label cannot verify new work. Even a failed check keeps its local crop.
                shot = self.home / "receipt.png"
                crop = ["--region", str(x + 30), str(y + 40), "100", "25"]
                run("screenshot", str(shot), *crop)
                before = shot.read_bytes()
                checked = run("type", items["DemoField"]["type"], "temporary", "--hwnd", hwnd,
                              "--verify", "Pending", "--out", str(shot), *crop)
                self.assertEqual(checked["verification"]["state"],"alreadyPresent",checked)
                self.assertFalse(checked["ok"])
                self.assertEqual(checked["outcome"],"executed")
                self.assertEqual(checked["afterCapture"]["width"],100)
                self.assertTrue(checked["afterCapture"]["frame"])
                self.assertTrue(shot.read_bytes().startswith(b"\x89PNG"))
                self.assertNotEqual(before, shot.read_bytes())
                calls = []
                def count(req, *args, **kwargs):
                    calls.append(req.url)
                controller.http.hooks["response"].append(count)
                try:
                    receipt = run("batch", "type "+items["DemoField"]["type"]+" 'demo value'", "pause 1",
                                  "--hwnd", hwnd, "--verify", "DemoSave", "--timeout", "2")
                finally:
                    controller.http.hooks["response"].remove(count)
                self.assertEqual(len(calls),1)
                self.assertEqual(receipt["verification"]["state"],"enabled",receipt)
                self.assertTrue(receipt["verified"])
                self.assertEqual(receipt["executedCount"],2)
                self.assertNotIn("afterCapture",receipt)
                diff = run("observe")
                enabled = next(c["after"] for c in diff["changed"] if c["after"]["name"] == "DemoSave")
                self.assertTrue(enabled["enabled"])
                self.assertEqual(enabled["click"],receipt["verification"]["match"]["click"])
                saved = run("click", enabled["click"], "--hwnd", hwnd, "--verify", "DemoSaved")
                self.assertTrue(saved["verified"])
                self.assertTrue(run("wait", "--control", "Pending", "--gone")["gone"])
                self.assertIn("controls", run("observe", "--find", "Demo"))
                partial = run("observe", "--limit", "1")
                self.assertTrue(partial["more"])
                self.assertIn("controls", run("observe", "--limit", "1"))
                self.assertEqual(run("observe", "--web")["controls"], [])
                full = run("observe", "--full")
                self.assertIn("controls", full)
                delayed = run("click", items["DemoLater"]["click"], "--verify", "DelayedReceipt",
                              "--timeout", "0.15", "--hwnd",hwnd)
                self.assertEqual(delayed["outcome"],"executed",delayed)
                self.assertEqual(delayed["verification"]["state"],"timeout")
                self.assertTrue(run("wait","--control","DelayedReceipt","--timeout","3")["controls"])
                notice = run("click",items["DemoConfirm"]["click"],"--dialog","--timeout","3","--hwnd",hwnd)
                self.assertTrue(notice["verified"],notice)
                change = notice["windowChange"]
                self.assertEqual(change["from"],hwnd)
                self.assertEqual(change["relation"],"owned")
                self.assertFalse(change["targetEnabled"])
                popup = notice["verification"]["match"]
                self.assertEqual(popup["hwnd"],change["hwnd"])
                self.assertLessEqual(len(popup["controls"]),4)
                dismiss = next(b["click"] for b in popup["controls"] if b["name"]=="DemoDismiss")
                back = run("click",dismiss,"--hwnd",popup["hwnd"],"--wait-close")
                self.assertTrue(back["ok"],back)
                self.assertEqual(back["windowChange"]["hwnd"],hwnd)
                self.assertEqual(back["windowChange"]["relation"],"returnedToOwner")
                guarded = run("batch","keys tab","pause 200","type SHOULD_NOT_BE_SENT","--hwnd",hwnd)
                self.assertFalse(guarded["ok"],guarded)
                self.assertEqual(guarded["failedAtIndex"],2)
                self.assertEqual(guarded["executedCount"],2)
                self.assertTrue(guarded["windowChange"]["focusChanged"])
                self.assertEqual(guarded["windowChange"]["relation"],"same")
                result = self.post("input/agent", actions=[
                    dict(type="click", target=items["DemoConfirm"]["click"]), dict(type="wait", ms=350),
                    dict(type="click", target=items["DemoClose"]["click"])], expectedHwnd=hwnd).json()
                self.assertFalse(result["ok"])
                self.assertGreaterEqual(result["executedCount"], 1)
                self.assertEqual(result["failedAtIndex"], result["executedCount"])
                dialog = run("wait", title+"-confirm")
                self.assertNotEqual(dialog["hwnd"], hwnd)
                self.assertEqual(self.post("input/agent", actions=[dict(type="move", frame=real["images"][0]["frame"],
                    x=10, y=10)]).json()["outcome"], "notExecuted")
                self.assertEqual(self.post("input/click", target=items["DemoClose"]["click"]).status_code, 409)
                new = run("observe")
                self.assertTrue(new.get("title") == title+"-confirm")
                dismiss = next(c["click"] for c in new["controls"] if c["name"] == "DemoDismiss")
                self.assertTrue(run("click", dismiss, "--wait-close")["ok"])
                self.assertTrue(run("wait", dialog["hwnd"], "--gone")["gone"])
                # Target the custom panel at the bottom of our own form, never another app.
                x0 = str(x + rect["w"]//2)
                y0 = str(y + rect["h"]*3//4)
                panel = run("screenshot", str(self.home / "panel.jpg"), "--region",
                            str(int(x0)-100), str(int(y0)-40), "200", "80", "--max-side", "100")
                for event, args in [
                    ("UpLeft", ["click", "50", "20", "--from", panel["frame"]]),
                    ("Wheel-240", ["scroll", "-2", x0, y0]),
                    ("UpRight", ["drag", x0, y0, str(int(x0) + 30), y0, "--button", "right"]),
                ]:
                    result = run(*args, "--hwnd", hwnd, "--verify", event)
                    self.assertTrue(result["ok"], (event, result))
                self.assertGreater(run("stats")["action"]["count"], 0)
                # Explicit opt-in for optional Windows OCR language packs.
                if os.getenv("FARNAUT_TEST_OCR") == "1":
                    self.assertTrue(get("env")["activeWindowTitle"] == title)
                    ocr = run("observe", "--ocr", *region)
                    self.assertEqual(ocr["source"], "ocr")
                    self.assertTrue(any("2026" in line["text"] for line in ocr["lines"]))
                if os.getenv("FARNAUT_TEST_STALL") == "1":
                    self.assertTrue(run("click", items["DemoPauseApp"]["click"], "--hwnd", hwnd)["ok"])
                    for _ in range(40):
                        if get("env")["activeWindowTitle"] == title+"-stalled":
                            break
                        time.sleep(.05)
                    else:
                        self.fail("The test form did not enter its blocked state")
                    start = time.monotonic()
                    stalled = self.client.get(self.base+"agent/observe", timeout=4)
                    if stalled.status_code == 200:
                        self.assertTrue(stalled.json()["more"], "A provider timeout must not be treated as a complete scan")
                    else:
                        self.assertIn(stalled.status_code, (409, 504))
                    self.assertLess(time.monotonic()-start, 3.8)
                    self.assertEqual(self.post("shell/exec", command="echo", args=["awake"]).json()["stdout"].strip(), "awake")
                    image = self.client.get(self.base+"screen/region/capture",
                        params=dict(x=x+40, y=y+50, width=80, height=40), timeout=2)
                    self.assertEqual(image.status_code, 200)
            finally:
                if fixture.poll() is None:
                    fixture.terminate()

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_UI") == "1", "opens a disposable WPF window")
    def test_wpf_verification(self):
        title = uuid.uuid4().hex
        proc = subprocess.Popen(["powershell.exe", "-NoProfile", "-STA", "-File",
            str(Path(__file__).with_name("wpf_fixture.ps1")), title], creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        for i in range(120):
            row = next((w for w in self.client.get(self.base + "window/list", timeout=5).json()["windows"]
                        if w["pid"] == proc.pid and w["title"] == title), None)
            if row and row["isActive"]:
                break
            if row and i % 15 == 14:
                self.post("window/focus", hwnd=row["hwnd"])
            time.sleep(.1)
        else:
            self.fail("WPF test window did not gain focus")
        hwnd = row["hwnd"]
        view = self.client.get(self.base + "agent/observe", timeout=6).json()
        self.assertEqual(view["hwnd"], hwnd)
        field = next(c["type"] for c in view["controls"] if c["name"] == "Forecast")
        self.assertTrue(any(c["role"] == "Button" and c["name"] == "Preview" and not c["enabled"]
                            for c in view["controls"]))
        duplicates = self.post("input/checked", expectedHwnd=hwnd, verify="Repeated",
                               actions=[dict(type="wait", ms=1)]).json()
        self.assertEqual(duplicates["verification"]["state"], "ambiguous", duplicates)
        enabled = self.post("input/checked", expectedHwnd=hwnd, verify="Preview",
                            actions=[dict(type="type", target=field, text="Aurora")]).json()
        self.assertEqual(enabled["verification"]["state"], "enabled", enabled)
        preview = enabled["verification"]["match"]["click"]
        response = self.post("input/checked", expectedHwnd=hwnd, dialog=True,
                             actions=[dict(type="click", target=preview)]).json()
        self.assertTrue(response["verified"], response)
        self.assertEqual(response["windowChange"]["relation"], "owned")
        self.assertTrue(response["verification"]["match"]["controls"])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_UI") == "1", "opens two disposable windows")
    def test_window_workflow(self):
        title = uuid.uuid4().hex
        log = self.home / (title + ".txt")
        proc = subprocess.Popen(["powershell.exe", "-NoProfile", "-STA", "-File",
            str(Path(__file__).with_name("window_fixture.ps1")), title, str(log)],
            creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)

        def windows():
            rows = self.client.get(self.base + "window/list", timeout=5).json()["windows"]
            return {w["title"]: w for w in rows if w["pid"] == proc.pid}

        def window(name, **expected):
            for _ in range(50):
                row = windows().get(title + "-" + name)
                if row and all(row[k] == v for k, v in expected.items()):
                    return row
                time.sleep(.1)
            self.fail(f"{name} did not reach {expected}")

        def focus(name):
            handle = window(name)["hwnd"]
            result = self.post("window/focus", hwnd=handle).json()
            self.assertTrue(result.get("ok"), result)
            return window(name, isActive=True, minimized=False)

        def controls(handle):
            view = self.post("agent/observe/window", hwnd=handle).json()
            self.assertTrue(view["windowBound"])
            return {row["name"]: row for row in view["controls"]}

        def click(handle, name):
            ref = controls(handle)[name]["click"]
            result = self.post("input/agent", actions=[dict(type="click", target=ref)]).json()
            self.assertTrue(result["ok"], result)

        board = focus("Board")
        editor = window("Editor", isActive=False)
        h = editor["hwnd"]
        refs = controls(h)
        saved = self.post("input/agent", actions=[
            dict(type="type", target=refs["Title"]["type"], text="Orbit"),
            dict(type="click", target=refs["Save"]["click"])]).json()
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(log.read_text().splitlines(), ["Saved Orbit True"])
        window("Board", isActive=True)
        focus("Editor")
        # Same executable, independent windows. A foreground switch is not an owned dialog.
        view = self.client.get(self.base + "agent/observe", params={"find": "ShowBoard"}, timeout=5).json()
        switched = self.post("input/checked", expectedHwnd=h, dialog=True, timeoutMs=1500,
                             actions=[dict(type="click", target=view["controls"][0]["click"])]).json()
        self.assertFalse(switched["verified"], switched)
        self.assertEqual(switched["verification"]["state"], "targetChanged")
        self.assertIsNone(switched["verification"].get("match"))
        self.assertEqual(switched["windowChange"]["hwnd"], board["hwnd"])
        self.assertEqual(switched["windowChange"]["relation"], "unknown")
        focus("Editor")
        click(h, "Reposition")
        self.assertNotEqual(window("Editor")["rect"]["y"], editor["rect"]["y"])
        click(h, "MinimizeEditor")
        window("Editor", minimized=True)
        self.assertEqual(self.post("agent/observe/window", hwnd=h).status_code, 400)
        restored = focus("Editor")
        board = focus("Board")
        r = board["rect"]
        # Neither a stale foreground guard nor a drag across windows may dispatch.
        other = restored["rect"]
        across = dict(type="drag", fromX=r["x"] + r["w"]//2, fromY=r["y"] + r["h"]//2,
                      toX=other["x"] + 50, toY=other["y"] + 80)
        for guard in (h, board["hwnd"]):
            rejected = self.post("input/pointer", expectedHwnd=guard, actions=[across]).json()
            self.assertFalse(rejected["ok"], rejected)
            self.assertEqual((rejected["outcome"], rejected["executedCount"]), ("notExecuted", 0))
            self.assertIn("Foreground" if guard == h else "within one window", rejected["error"])

        # The source and destination are at 17% and 82% of the board width.
        # Use a scaled image so both crop mapping and window DPI are exercised.
        shot = self.client.get(self.base + "screen/region/capture", timeout=5, params=dict(
            x=r["x"], y=r["y"], width=r["w"], height=r["h"], format="png", maxSide=240))
        shot.raise_for_status()
        width = int(shot.headers["X-Image-Width"])
        height = int(shot.headers["X-Image-Height"])
        drag = dict(type="drag", fromX=width*17//100, fromY=height*59//100,
                    toX=width*82//100, toY=height*59//100, frame=shot.headers["X-Frame-Id"], durationMs=450)
        result = self.post("input/pointer", expectedHwnd=board["hwnd"], actions=[drag], verify="Dropped").json()
        self.assertTrue(result.get("verified"), result)
        self.assertEqual(log.read_text().splitlines(), ["Saved Orbit True", "Dropped"])
