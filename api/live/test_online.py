"""Explicitly billed integration test using a synthetic canvas and a private Windows host."""
import os
from pathlib import Path
from unittest.mock import patch
import subprocess
import threading
import time
import unittest
import uuid

from farnaut_live import probe


@unittest.skipUnless(os.name == "nt" and os.getenv("FARNAUT_TEST_EXE"), "requires Windows host")
class OnlineTest(unittest.TestCase):
    def fixture(self, foreground=False):
        from api.test_host import HostTests
        import sys
        scripts = str(Path(__file__).resolve().parents[2] / "skills/farnaut/scripts")
        sys.path.insert(0, scripts)
        self.addCleanup(sys.path.remove, scripts)
        import farnaut

        self.addCleanup(HostTests.doClassCleanups)
        HostTests.setUpClass()
        title = uuid.uuid4().hex
        display = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.Screen]::PrimaryScreen.DeviceName"],
            text=True, timeout=10).strip()
        fixture = Path(__file__).resolve().parents[1] / "fixture.ps1"
        child = subprocess.Popen(["powershell.exe", "-NoProfile", "-STA", "-File", str(fixture),
                                  title, display, *([] if foreground else ["-Background"]), "-Sequence"],
                                 creationflags=subprocess.CREATE_NEW_CONSOLE if foreground else subprocess.CREATE_NO_WINDOW)
        self.addCleanup(child.wait, 10)
        self.addCleanup(child.terminate)
        client = farnaut.Client(dict(url=HostTests.base.removesuffix("/v1/"),
                                     key=HostTests.client.headers["X-Api-Key"], fingerprint=""))
        self.addCleanup(client.http.close)
        client.ca = str(HostTests.ca)
        for _ in range(100):
            hwnd = next((w["hwnd"] for w in client.request("window/list")["windows"]
                         if w["title"] == title and w["pid"] == child.pid), None)
            if hwnd:
                break
            time.sleep(.1)
        self.assertTrue(hwnd)
        view = client.request("agent/observe/window", {"hwnd": hwnd})
        if foreground:
            if not any(w["hwnd"] == hwnd and w["isActive"] for w in client.request("window/list")["windows"]):
                client.request("window/focus", {"hwnd":hwnd})
            return client, hwnd
        field = next(r["type"] for r in view["controls"] if r["name"] == "DemoField")
        self.assertTrue(client.request("input/agent", {"actions":[
            {"type":"type", "target":field, "text":"demo value"}]})["ok"])
        return probe.Action(client, hwnd, "DemoSave", "DemoSaved",
                            (hwnd, "DemoReview", "DemoReviewed"), (hwnd, "DemoFinish", "DemoFinished"))

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_UI") == "1", "creates a private test window")
    def test_local_sequence(self):
        action = self.fixture()
        steps = [{"target": key, "operation": "click"} for key in action.targets]
        progress = []
        with patch.object(action.client, "request", wraps=action.client.request) as requests:
            result = action.run("all", steps, progress=progress.append)
            count = requests.call_count
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual([r["status"] for r in progress], ["marker_appeared"] * 3)
            self.assertEqual(action.run("all", steps), result)
            self.assertEqual(requests.call_count, count)
        self.assertTrue(action.run("read", [{"target":"A3","operation":"inspect"}])["results"][0]["marker"])
        self.assertEqual(action.client.task("status")["activeTasks"], 0)
        print("sequence", count, "requests", result)

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_conditional_action(self):
        from playwright.sync_api import sync_playwright
        key = probe.api_key()
        self.assertTrue(bool(key), "Configure the OpenAI project key first")
        action = self.fixture()
        with probe.server(key, action=action) as app, sync_playwright() as playwright:
            thread = threading.Thread(target=app.serve_forever, daemon=True)
            thread.start()
            try:
                browser = playwright.chromium.launch(channel="chrome")
                page = browser.new_page()
                page.goto("http://" + app.host)
                self.assertFalse(page.is_checked("#mic"))
                page.click("#start")
                page.wait_for_function("!document.querySelector('#submit').disabled", timeout=30000)
                for word in ("DONE", "READY"):
                    for _ in range(2 if word == "DONE" else 1):
                        page.click("#change")
                    page.fill("#request", "Read the large status word in this image. Only if it begins with R, "
                              "click DemoSave, then DemoReview, then DemoFinish in one ordered call. Otherwise do not click. "
                              "Report the exact word and action briefly.")
                    page.click("#submit")
                    page.wait_for_function("!document.querySelector('#submit').disabled", timeout=24000)
                    self.assertIn(word, page.inner_text("#reply").upper())
                    state = action.run("verify-" + word, [{"operation":"inspect","target":"A3"}])
                    self.assertEqual(state["results"][0]["marker"], word == "READY", state)
                    self.assertEqual(len(action.attempted), 3 if word == "READY" else 0)
                    self.assertEqual(action.used, word == "READY")
                    print(word, page.inner_text("#log"), page.inner_text("#steps"))
            finally:
                if 'page' in locals() and page.is_enabled("#stop"):
                    page.click("#stop")
                    page.wait_for_timeout(800)
                app.shutdown()
                thread.join()

    def private_stream(self, client, x, y, width, height):
        # Layout and placement can outlive one frame. Keep the actual local tray
        # stream running throughout the operation, with no model or upload.
        from farnaut_live.__main__ import Capture
        from api.test_host import HostTests
        reader = type(client)(dict(url=client.base, key=HostTests.client.headers["X-Api-Key"], fingerprint=""))
        reader.ca = str(HostTests.ca)
        self.addCleanup(reader.http.close)
        class LocalCapture(Capture):
            receiver = None

            def capture(self, client):
                self.receiver = threading.current_thread()
                super().capture(client)

            def stop_feed(self):
                # Let the reader close its HTTP response before tearing down the tray.
                self.stop()
                if self.receiver:
                    self.receiver.join(timeout=6)

        capture = LocalCapture(dict(shareable=True, targets=[], route="screen/region/stream", seconds=30,
                               params=dict(x=x, y=y, width=width, height=height, maxSide=320, fps=3)))
        self.addCleanup(capture.close)
        self.addCleanup(capture.stop_feed)
        with patch("farnaut_live.__main__.paired", return_value=reader):
            capture.start()
        return capture

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_UI") == "1" and os.getenv("FARNAUT_TEST_SCREEN") == "1",
                         "private foreground test window and local capture")
    def test_local_placement(self):
        from farnaut_live.turn import Turn
        client, hwnd = self.fixture(foreground=True)
        capture = self.private_stream(client, 40, 60, 1100, 600)
        turn = Turn(capture,False,{},lambda:client,["windows","arrange"],hwnd)
        turn.windows.bind(client)
        result = turn.run_window(dict(operation="right",id=1,call_id="a"),capture.fresh)
        self.assertEqual(result.get("rect"),dict(x=590,y=60,w=550,h=600),result)
        direct = client.arrange(hwnd, "left", capture.region)
        self.assertTrue(direct["ok"],direct)
        self.assertEqual(direct["rect"],dict(x=40,y=60,w=550,h=600))

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_UI") == "1", "private foreground test window")
    def test_local_input(self):
        from farnaut_live.__main__ import Capture
        client, hwnd = self.fixture(foreground=True)
        window = next(w for w in client.request("window/list")["windows"] if w["hwnd"] == hwnd)
        self.assertTrue(window["isActive"])
        region = [window["rect"][k] for k in ("x", "y", "w", "h")]
        if os.getenv("FARNAUT_TEST_SCREEN") == "1":
            capture = self.private_stream(client, *region)
        else:
            capture = Capture({"shareable": True})
            capture.region = region
            capture.last = time.monotonic()
            capture.deadline = capture.last + 30

        def model(capture, instruction):
            turn = capture.turn
            check = turn.run_window(dict(call_id="list", operation="list", id=0), capture.fresh)
            if [w["id"] for w in check["windows"]] != [1]:
                return {"ok":False}
            check = turn.run_window(dict(call_id="layout", operation="layout", id=0), capture.fresh)
            if not any(r.get("name") == "DemoSave" for r in check["controls"]):
                return {"ok":False}
            steps = [dict(type="keys", combo="ctrl+a"), dict(type="type", text="demo value")]
            for i, batch in enumerate([steps, [dict(type="click", x=80, y=65)]]):
                if i and os.getenv("FARNAUT_TEST_SCREEN") == "1":
                    # Keyboard dispatch can finish before WinForms enables the button.
                    ready = turn.run_window(dict(call_id="ready", operation="layout", id=0), capture.fresh)
                    self.assertTrue(any(c["name"] == "DemoSave" and c["enabled"]
                                        for c in ready.get("controls", [])), ready)
                result = turn.run_input(dict(call_id=str(i), size=[220, 176], steps=batch), capture.fresh)
                if result["status"] != "completed":
                    return {"ok": False}
            return {"ok": True}

        with patch("farnaut_live.__main__.paired", return_value=client), patch("farnaut_live.delegate.delegate", model):
            result = capture.execute("Fill and save", allow=["pointer", "keyboard", "windows", "layout"], hwnd=hwnd)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["input"]), 2)
        if os.getenv("FARNAUT_TEST_SCREEN") == "1":
            capture.stop_feed()
        saved = client.request("agent/observe/window", {"hwnd": hwnd})
        self.assertTrue(any(c["name"] == "DemoSaved" and c["enabled"] for c in saved["controls"]),
                        (region, [(c["name"], c["enabled"]) for c in saved["controls"]]))

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_UI") == "1", "private Windows host")
    def test_local_shell_input(self):
        from farnaut_live.__main__ import Capture
        client = self.fixture().client
        capture = Capture({"shareable":True})
        capture.deadline = time.monotonic()+15
        capture.last = time.monotonic()
        def model(capture, goal):
            output = capture.turn.run_shell(dict(call_id="q", name="upper", input="alpha 24"), capture.fresh)
            return {"ok":output.get("stdout","").strip() == "ALPHA 24", "output":output}
        with patch("farnaut_live.__main__.paired", return_value=client), patch("farnaut_live.delegate.delegate", model):
            result = capture.execute("Uppercase", shell_input={"upper":"[Console]::ReadLine().ToUpperInvariant()"})
        self.assertTrue(result["ok"], result)

    def panel(self, words=("READY", "DONE")):
        # No Windows frame enters the bridge. Construct the same synthetic panel used by the harness.
        from playwright.sync_api import sync_playwright
        from farnaut_live.__main__ import Capture
        import base64
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            images = browser.new_page().evaluate("""words => words.map(word => {
                const c=document.createElement('canvas'); c.width=800; c.height=400;
                const ctx=c.getContext('2d'); ctx.fillStyle='#20343f'; ctx.fillRect(0,0,800,400);
                ctx.fillStyle='#faf2dc'; ctx.font='bold 92px system-ui';
                if (Array.isArray(word)) {
                    ctx.font='bold 30px system-ui';
                    for (let i=0;i<2;i++) {
                        ctx.strokeStyle=word[2]===i?'#75f7b0':'#aaa';
                        ctx.lineWidth=5;
                        ctx.strokeRect(5+400*i,5,390,390);
                        ctx.fillText(i?'Notes':'Player',35+400*i,55);
                        ctx.fillText(word[i],45+400*i,190,315);
                    }
                } else ctx.fillText(word,60,210);
                return c.toDataURL('image/jpeg').split(',')[1];
            })""",list(words))
            browser.close()
        capture = Capture({"shareable": True})
        capture.region = [0, 0, 800, 400]
        capture.deadline = time.monotonic() + 150

        capture.panel_changed = threading.Event()
        capture.panel_index = lambda: int(capture.panel_changed.is_set())

        def synthetic():
            while not capture.done.is_set():
                with capture.condition:
                    capture.frame = base64.b64decode(images[capture.panel_index()])
                    capture.number += 1
                    capture.last = time.monotonic()
                    capture.condition.notify_all()
                capture.done.wait(.2)
        self.addCleanup(capture.close)
        threading.Thread(target=synthetic, daemon=True).start()
        with capture.condition:
            self.assertTrue(capture.condition.wait_for(capture.fresh, 2))
        return capture

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_review_across_expiry(self):
        """A single goal spans multiple visual states and may outlive a provider session."""
        from api.test_host import HostTests
        self.addCleanup(HostTests.doClassCleanups)
        HostTests.setUpClass()
        panel = self.panel(("ORANGE","VIOLET"))
        def state():
            turn = panel.turn
            return int(bool(turn and turn.recording and time.monotonic()-turn.started > 26))
        panel.panel_index = state
        result = panel.execute("Watch this already running display for 36 seconds with follow in review mode, "
                               "sample every 6 seconds. Then report the first and last colors.",budget=82)
        print("Timed review",result,flush=True)
        self.assertTrue(result["ok"],result)
        self.assertIn("orange",result["reply"].lower())
        self.assertIn("violet",result["reply"].lower())
        timing = result["timingMs"]
        self.assertGreaterEqual(timing["total"]-timing["goalSent"],36000)
        self.assertEqual(len(timing["segments"]),1+result.get("resumes",0))

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_live_owns_goal(self):
        # Real WebRTC and model, synthetic display and tools. No window, click or
        # deadline is supplied by the caller after submitting the goal.
        from unittest.mock import MagicMock
        from api.test_host import HostTests
        self.addCleanup(HostTests.doClassCleanups)
        HostTests.setUpClass()
        panel = self.panel(("NO APP", "PLAY", "ORANGE", "VIOLET", "SAVED"))
        events = []
        start = None
        def image():
            if not events:
                return 0
            if start is None:
                return 1
            if events[-1] == "VIOLET":
                return 4
            return 2 if time.monotonic()-start < 5 else 3
        panel.panel_index = image
        client = MagicMock()
        def launch(script, timeout, stdin=None):
            if script == "launch" and not events:
                events.append("open")
                return dict(stdout="Demo ready",exitCode=0,timedOut=False)
            if script == "save" and start and stdin.strip().upper() == "VIOLET":
                events.append("VIOLET")
                return dict(stdout="Saved VIOLET. Receipt 6241",exitCode=0,timedOut=False)
            raise ValueError("Unexpected operation")
        def request(route, body=None, **kwargs):
            nonlocal start
            if route == "window/list":
                return {"windows":([dict(hwnd="0x321",pid=123,processName="demo",
                                         title="Demo",isActive=True)] if events else [])}
            if route == "input/pointer" and image() == 1:
                action, = body["actions"]
                if (action["type"] == "click" and 35 <= action["x"] <= 370 and 90 <= action["y"] <= 245):
                    start = time.monotonic()
                    events.append("play")
                    return {"ok":True,"executedCount":1}
            raise ValueError("Unexpected action")
        client.request.side_effect = request
        client.powershell.side_effect = launch
        with patch("farnaut_live.__main__.paired",return_value=client):
            result = panel.execute("Open the demo and start playback. Follow its changing status for 8 seconds. "
                                   "Then save the final color using save_color, verify and report both colors "
                                   "and the receipt.", allow=["windows","pointer"], apps=["demo"],
                                   shell={"open_demo":"launch"},shell_input={"save_color":"save"})
        print("Single goal",result,flush=True)
        self.assertTrue(result["ok"],result)
        self.assertEqual(panel.turn.questions,0)
        self.assertEqual(events,["open","play","VIOLET"])
        self.assertIn("6241",result["reply"])
        self.assertIn("orange",result["reply"].lower())
        self.assertIn("violet",result["reply"].lower())
        segment, = result["timingMs"]["segments"]
        self.assertGreaterEqual(segment["follow"]["views"][-1],8000)

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_live_notes_during_playback(self):
        """The application state is simulated. Only Live decides when to focus, play and write."""
        from unittest.mock import MagicMock
        from api.test_host import HostTests
        self.addCleanup(HostTests.doClassCleanups)
        HostTests.setUpClass()
        states = [(video, note, active) for video in ("PLAY","ORANGE","VIOLET")
                  for note in ("Empty","ORANGE","VIOLET","ORANGE VIOLET") for active in (0,1)]
        panel = self.panel(states)
        client = MagicMock()
        rows = [dict(hwnd=hex(800+i), pid=20+i, processName=name, title=name, isActive=i==0,
                     rect=dict(x=i*400,y=0,w=400,h=400))
                for i,name in enumerate(("Player","Notes"))]
        started = None
        writes = []
        def active():
            return int(rows[1]["isActive"])
        def state():
            video = "PLAY" if started is None else "ORANGE" if time.monotonic()-started < 8 else "VIOLET"
            note = " ".join(dict.fromkeys(color for _,color in writes)) or "Empty"
            return states.index((video,note,active()))
        panel.panel_index = state
        def request(route,body=None,**kwargs):
            nonlocal started
            if route == "window/list":
                return {"windows":rows}
            if route == "window/focus":
                for row in rows:
                    row["isActive"] = body["hwnd"] == row["hwnd"]
                return {"ok":True}
            if route not in ("input/pointer","input/batch") or body["expectedHwnd"] != rows[active()]["hwnd"]:
                raise ValueError("Unexpected target")
            for a in body["actions"]:
                if not active() and a["type"] == "click" and 0 <= a["x"] < 400 and started is None:
                    started = time.monotonic()
                elif active() and a["type"] == "type" and started:
                    colors = [c for c in ("ORANGE","VIOLET") if c in a["text"].upper()]
                    if len(colors) != 1:
                        raise ValueError("Expected one observed color")
                    writes.append((time.monotonic()-started, colors[0]))
                elif not (active() and (a["type"] == "click" and a["x"] >= 400 or
                          a["type"] == "keys" and a["combo"] == ["enter"])):
                    raise ValueError("Unexpected action")
            return {"ok":True,"executedCount":len(body["actions"])}
        client.request.side_effect = request
        with patch("farnaut_live.__main__.paired",return_value=client):
            result = panel.execute("Start Player. Watch it for 12 seconds. In the Notes editor next to it, "
                                   "type each color as it appears, one at a time during playback. "
                                   "Verify both notes and report the sequence.", allow=["windows","pointer","keyboard"],
                                   hwnd=[row["hwnd"] for row in rows])
        print("Concurrent notes",writes,result,flush=True)
        self.assertTrue(result["ok"],result)
        self.assertEqual(panel.turn.questions,0)
        self.assertEqual([color for _,color in writes],["ORANGE","VIOLET"])
        self.assertLess(writes[0][0],8)
        self.assertGreaterEqual(writes[1][0],8)
        follow = result["timingMs"]["segments"][0]["follow"]
        self.assertEqual(follow["mode"],"act")
        self.assertGreaterEqual(follow["views"][-1],12000)

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_visual_workflow(self):
        # The only real Windows operation here is a fixed transformation of one data line.
        from unittest.mock import MagicMock
        capture = self.panel()
        host = self.fixture().client
        client = MagicMock()
        client.powershell.side_effect = host.powershell
        def request(route, body=None, **kwargs):
            if route == "window/list":
                return {"windows":[{"hwnd":"0x0123","pid":42,"isActive":True,
                                    "title":"Panel","processName":"demo"}]}
            if route == "input/pointer":
                if any(a["type"] == "scroll" and a["amount"] < 0 for a in body["actions"]):
                    # A successful input can precede the first changed frame.
                    threading.Timer(.35, capture.panel_changed.set).start()
                return {"ok":True,"executedCount":len(body["actions"])}
            raise ValueError(route)
        client.request.side_effect = request
        with patch("farnaut_live.__main__.paired",return_value=client):
            final = capture.execute("Scroll down once on the panel. Read the new word and submit it as "
                                    "one line to lookup_code. Return the word and the confirmed code.",
                                    allow=["windows","pointer"], hwnd="0x0123",
                                    shell_input={"lookup_code":"if ([Console]::ReadLine() -eq 'DONE') { '39991' }"})
        self.assertTrue(capture.panel_changed.is_set(),final)
        self.assertEqual(final.get("state"), "finished",final)
        self.assertIn("39991",final["reply"])
        self.assertIn("DONE",final["reply"].upper())
        self.assertEqual(capture.turn.questions,0)
        self.assertEqual(final["shell"],{"lookup_code":"completed"})
        self.assertTrue(any(w["changed"] for w in final["timingMs"]["segments"][0]["waits"]))
        print("Workflow",final["timingMs"])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_reuse(self):
        from farnaut_live.delegate import Browser
        capture = self.panel()
        capture.settings["keep_alive"] = 12
        capture.browser = Browser(capture)
        # Simulate the caller checking the crop before starting a billed task.
        for _ in range(100):
            if capture.browser.prepared:
                break
            time.sleep(.1)
        self.assertTrue(capture.browser.prepared)
        self.assertIsNone(capture.browser.app.key)
        self.assertIsNone(capture.browser.app.turn)
        self.assertNotIn("transport", capture.status())
        initial = capture.execute("Return only the current word on this panel.")
        self.assertTrue(initial["ok"], initial)
        self.assertTrue(initial["timingMs"]["offerPrewarmed"])
        self.assertIn("READY", initial["reply"].upper())
        self.assertEqual(capture.status()["transport"], "parked")
        self.assertIsNone(capture.browser.app.key)
        capture.panel_changed.set()
        time.sleep(.35)
        second = capture.execute("Return only the new word visible now.")
        self.assertTrue(second["ok"], second)
        self.assertIn("DONE", second["reply"].upper())
        self.assertTrue(second["timingMs"]["sessionReused"], second)
        print("Cold, warm", initial["timingMs"], second["timingMs"])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_detail_inset(self):
        import base64
        from api.test_host import HostTests
        self.addCleanup(HostTests.doClassCleanups)
        HostTests.setUpClass()
        from unittest.mock import MagicMock
        from playwright.sync_api import sync_playwright
        capture = self.panel()
        capture.settings["route"] = "screen/region/stream"
        client = MagicMock()
        # The inset contains a code which is absent from the synthetic overview.
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            data = browser.new_page().evaluate("""() => {
                const c=document.createElement('canvas'); c.width=c.height=224;
                const ctx=c.getContext('2d');ctx.fillStyle='white';ctx.fillRect(0,0,224,224);
                ctx.fillStyle='black';ctx.font='bold 44px monospace';ctx.fillText('72419',45,125);
                return c.toDataURL('image/jpeg',.94).split(',')[1];
            }""")
            browser.close()
        def request(route, *, params, **kwargs):
            self.assertEqual(route,"screen/region/capture")
            headers = {"X-Desktop-"+k.title():str(params[k]) for k in ("x","y","width","height")}
            return MagicMock(content=base64.b64decode(data),headers=headers)
        client.request.side_effect = request
        with patch("farnaut_live.__main__.paired",return_value=client):
            result = capture.execute("Transcribe the five-digit number in small text near (200,180). Return only the digits.")
        self.assertTrue(result["ok"],result)
        client.request.assert_called_once()
        self.assertIn("72419",result["reply"])
        print("Detail",result["timingMs"])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_instant_watch(self):
        from farnaut_live.delegate import Browser
        # Only the synthetic panel is shared. No desktop input is authorized.
        capture = self.panel()
        capture.settings.update(instant=True,keep_alive=12)
        capture.browser = Browser(capture)
        for _ in range(320):
            if capture.browser.instant_state != "preparing":
                break
            time.sleep(.1)
        self.assertEqual(capture.browser.instant_state,"ready")
        self.assertIsNone(capture.browser.app.turn)
        self.assertIsNone(capture.browser.app.key)
        def change():
            while not capture.done.is_set():
                if capture.turn and "goalSent" in capture.turn.metrics:
                    time.sleep(3)
                    capture.panel_changed.set()
                    return
                time.sleep(.05)
        threading.Thread(target=change,daemon=True).start()
        result = capture.execute("Use watch once to wait for READY to become DONE. Read the new word and return only that word.")
        print("Instant",result["timingMs"],flush=True)
        self.assertTrue(result["ok"],result)
        self.assertTrue(result["timingMs"]["instantUsed"])
        self.assertEqual(result["timingMs"]["dcid"],4)
        self.assertEqual(len(result["timingMs"]["segments"][0]["watches"]),1)
        self.assertIn("DONE",result["reply"].upper())
        follow = capture.execute("Read the word again.")
        self.assertTrue(follow["timingMs"]["sessionReused"],follow)
        self.assertIn("DONE",follow["reply"].upper())

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_visual_wake(self):
        capture = self.panel()
        def change():
            for _ in range(400):
                if capture.turn and capture.turn.transport == "watching":
                    time.sleep(2)
                    capture.panel_changed.set()
                    return
                time.sleep(.1)
        threading.Thread(target=change, daemon=True).start()
        result = capture.execute("Return only the current visible word.", when="The word DONE appears on the panel.")
        self.assertTrue(result["ok"], result)
        self.assertIn("DONE", result["reply"].upper())
        self.assertIn(result["timingMs"]["visualTrigger"], ("native","snapshot"))
        stats = result["timingMs"]["visualWatch"]
        self.assertGreater(stats["checks"] + stats["native"], 0)
        self.assertLessEqual(stats["checks"], 3)
        print("Triggered", result["timingMs"])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_visual_input(self):
        # Real WebRTC, synthetic view and simulated input only. No access to the user's desktop.
        from unittest.mock import MagicMock
        capture = self.panel()
        client = MagicMock()
        def request(route, body=None, **kwargs):
            if route == "window/list":
                return {"windows": [{"hwnd":"0x123", "pid":42, "isActive":True}]}
            if route == "input/pointer":
                for action in body["actions"]:
                    if action["type"] == "click" and 60 <= action["x"] <= 390 and 135 <= action["y"] <= 212:
                        capture.panel_changed.set()
                return {"ok":True, "executedCount":len(body["actions"])}
            raise ValueError(route)
        client.request.side_effect = request
        start = time.monotonic()
        with patch("farnaut_live.__main__.paired", return_value=client):
            result = capture.execute("Click once in the middle of the visible word READY. "
                                     "Report the new word after the click. Do not click again.",
                                     allow=["pointer"], hwnd="0x123")
        self.assertEqual(result.get("state"), "finished", result)
        self.assertEqual(result["input"], [{"actions":["click"], "status":"completed"}])
        self.assertTrue(capture.panel_changed.is_set())
        self.assertIn("DONE", result["reply"].upper())
        self.assertEqual(capture.turn.questions, 0)
        print(result["timingMs"])
        print("Visual input verified in", round(time.monotonic()-start, 2), "seconds")

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_cooperation(self):
        capture = self.panel()
        result = capture.execute("Find the internal catalog color of the initial status code. Only the coding "
                                 "agent has that catalog. Report the exact color and the latest status word "
                                 "visible after the lookup. Do not guess.")
        self.assertEqual(result.get("state"), "needs_help", result)
        self.assertIn("READY", result["request"]["question"].upper())
        self.assertTrue(capture.turn.progress(result["request"]["id"], "thinking")["ok"])
        time.sleep(.5)
        capture.panel_changed.set()
        result = capture.reply(result["request"]["id"], "The internal catalog maps it to indigo.")
        self.assertEqual(result.get("state"), "finished", result)
        self.assertIn("INDIGO", result["reply"].upper())
        self.assertIn("DONE", result["reply"].upper())
        self.assertEqual(result["batches"], [])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_long_handoff(self):
        # Run only on explicit opt-in: this intentionally holds a billed session past 60s.
        capture = self.panel()
        initial = capture.execute("Only the coding agent has the internal catalog. Find the catalog color "
                                  "of the initial status word. Report the color and the latest visible word.")
        self.assertEqual(initial.get("state"), "needs_help", initial)
        request_id = initial["request"]["id"]
        turn = capture.turn
        for phase, seconds in (("thinking", 15), ("executing", 50)):
            progress = turn.progress(request_id, phase)
            self.assertTrue(progress["ok"], progress)
            with capture.condition:
                capture.condition.wait_for(lambda: turn.result is not None, timeout=seconds)
            state = capture.status()
            self.assertEqual(state.get("agentState"), phase, state)
            self.assertEqual(state["request"]["id"], request_id)
        capture.panel_changed.set()
        final = capture.reply(request_id, "The catalog lists indigo.")
        self.assertEqual(final.get("state"), "finished", final)
        self.assertIn("INDIGO", final["reply"].upper())
        self.assertIn("DONE", final["reply"].upper())
        self.assertEqual(turn.questions, 1)

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_direct_shell(self):
        capture = self.panel()
        action = self.fixture()
        with patch("farnaut_live.__main__.paired", return_value=action.client):
            result = capture.execute("If the status is READY, report the current build number.",
                                     shell={"build_number": "Write-Output 72581"})
        self.assertEqual(result.get("state"), "finished", result)
        self.assertEqual(result.get("shell"), {"build_number": "completed"})
        self.assertIn("72581", result["reply"])

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_sdk_delegation(self):
        capture = self.panel()
        result = capture.execute("Read the status word in this image. Return only the word.")
        self.assertTrue(result["ok"], result)
        self.assertIn("READY", result["reply"].upper())
        self.assertEqual(result["batches"], [])
        capture.action = self.fixture()
        result = capture.execute("If the image says READY, click DemoSave, DemoReview and DemoFinish in "
                                 "a single ordered call. Verify each marker.")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(capture.action.attempted), 3, result)
        self.assertEqual([step["status"] for batch in result["batches"] for step in batch["results"]],
                         ["marker_appeared"] * 3)
        self.assertEqual(capture.action.client.task("status")["activeTasks"], 0)

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_async_work(self):
        action = self.fixture()
        capture = self.panel()
        with patch("farnaut_live.__main__.paired", return_value=action.client):
            first = capture.execute("First submit a work request for the internal catalog color of the visible "
                                    "status word. In your NEXT turn while the agent is busy, independently "
                                    "check the build number. Report the color and build together once both arrive.",
                                    shell={"build_number": "Write-Output 72581"})
            self.assertEqual(first.get("state"), "needs_help", first)
            rid = first["request"]["id"]
            self.assertTrue(capture.turn.progress(rid, "executing")["ok"])
            with capture.condition:
                self.assertTrue(capture.condition.wait_for(lambda: "build_number" in capture.turn.outputs, 18))
                self.assertEqual(capture.turn.request["id"], rid)
            final = capture.reply(rid, "The catalog color is indigo.")
            self.assertEqual(final.get("state"), "finished", final)
            self.assertIn("72581", final["reply"])
            self.assertIn("indigo", final["reply"].lower())
            self.assertEqual(capture.turn.questions, 1)

    @unittest.skipUnless(os.getenv("FARNAUT_TEST_LIVE") == "1", "explicitly billed OpenAI test")
    def test_lookup_then_desktop(self):
        # Only the synthetic panel changes. No real Windows input or file writes.
        capture = self.panel()
        first = capture.execute("Find the internal catalog color for the visible status code. Only the "
                                "coding agent knows it. Once the exact color is confirmed, have the agent "
                                "apply that color to the test panel. Confirm the resulting status word.",
                                handoff=True)
        self.assertEqual(first.get("state"), "needs_help", first)
        self.assertIn(first["request"]["kind"], ("work", "advice"))
        second = capture.reply(first["request"]["id"], "Catalog color: indigo. Lookup only. Panel unchanged.")
        self.assertEqual(second.get("state"), "needs_help", second)
        self.assertEqual(second["request"]["kind"], "desktop")
        self.assertEqual(second["desktopOwner"], "agent")
        rid = second["request"]["id"]
        self.assertTrue(capture.turn.progress(rid, "executing")["ok"])
        capture.panel_changed.set()
        final = capture.reply(rid, "Applied the confirmed color in the test panel.")
        self.assertEqual(final.get("state"), "finished", final)
        self.assertIn("DONE", final["reply"].upper())
