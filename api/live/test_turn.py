"""Controller collaboration with a deterministic model and no external services."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import MagicMock, patch

from farnaut_live import Live
from farnaut_live.__main__ import Capture, Control
from farnaut_live.actions import live_session


def wait_for_answer(turn, call, connected):
    """A deterministic model with no independent work left."""
    receipt = turn.submit(call, connected)
    if receipt["status"] != "submitted":
        return receipt
    with turn.condition:
        while turn.active() and turn.request:
            turn.condition.wait(.1)
        return turn.agent_context() or {"state": "interrupted"}


class Cooperation(unittest.TestCase):
    def test_dedicated_goal_survives_help_and_stops_after_reply(self):
        self.capture.settings["one_goal"] = True
        def model(capture, goal):
            self.assertEqual(capture.turn.budget, 120)
            answer = wait_for_answer(capture.turn, dict(call_id="1",kind="advice",question="Which?"),
                                     capture.fresh)
            return {"ok":True,"reply":answer["result"]}
        with patch.object(self.live,"start",return_value={"ok":True}) as start, \
                patch("farnaut_live.delegate.delegate", model):
            first = self.live.do("Review", region=[10,20,300,200], budget=120)
            start.assert_called_once_with(region=[10,20,300,200],monitor=None,_one_goal=True)
            self.assertEqual(first["state"],"needs_help")
            self.assertFalse(self.capture.done.is_set())
            self.assertFalse(self.live.reply("other","ignore")["ok"])
            self.assertFalse(self.capture.done.is_set())
            result = self.live.reply(first["request"]["id"],"first")
            self.assertEqual(result["reply"],"first")
            self.assertTrue(self.capture.done.wait(1))

    def test_dedicated_goal_checks_scope_before_capture(self):
        with patch.object(self.live,"start") as start:
            for invalid in (dict(budget=True),dict(budget=0),dict(budget=181),
                            dict(allow=["arrange"],hwnd="0x12"),dict(allow=["keyboard"])):
                with self.assertRaises(ValueError):
                    self.live.do("test",monitor=0,**invalid)
            start.assert_not_called()

    def test_placement_is_scoped_to_view_and_window(self):
        from farnaut_live.turn import Turn
        self.capture.region = [-801,10,801,520]
        client = MagicMock()
        entry = dict(hwnd="0x111", pid=12, isActive=True, rect=dict(x=-401,y=10,w=401,h=520))
        client.request.return_value = dict(windows=[entry])
        client.powershell.return_value = dict(exitCode=0,timedOut=False)
        for grants in (["windows"],["windows","arrange"]):
            turn = Turn(self.capture,False,{},lambda: client,grants,"0x111")
            turn.windows.bind(client)
            def place(idx,cid):
                return turn.run_window(dict(operation="right",id=idx,call_id=cid),self.capture.fresh)
            self.assertNotEqual(place(2,"other")["status"],"completed")
            result = place(1,"x")
            if "arrange" not in grants:
                self.assertEqual(result["status"],"rejected")
                client.powershell.assert_not_called()
                continue
            self.assertTrue(result["matched"])
            self.assertEqual(place(1,"x")["status"],"rejected")
            entry["pid"] = 20
            self.assertNotEqual(place(1,"again")["status"],"completed")
            self.assertEqual(client.powershell.call_count,1)
            self.assertIn("-401,10,401,520",client.powershell.call_args.args[0])

    def test_expired_ticket_never_activates_prepared_peer(self):
        from farnaut_live.delegate import Browser
        worker = Browser.__new__(Browser)
        worker.capture = self.capture
        worker.app, worker.session = MagicMock(), MagicMock()
        old = worker.page = MagicMock()
        worker.prepared = True
        worker.until = time.monotonic() - 1
        worker.ticket = "expired"
        worker.instant_state = "ready"
        fresh = MagicMock()
        worker.open_page = lambda: setattr(worker, "page", fresh)
        turn = MagicMock(when=None, metrics={})
        self.assertTrue(worker.connect("dummy",turn))
        self.assertIsNone(worker.ticket)
        self.assertEqual(worker.instant_state,"expired")
        self.assertFalse(turn.metrics["offerPrewarmed"])
        old.evaluate.assert_called_once_with("window.liveClose?.()")
        self.assertEqual(fresh.evaluate.call_args_list[0].args[1],[False,None])

    def setUp(self):
        capture = self.capture = Capture({"shareable": True})
        capture.deadline = time.monotonic() + 45
        capture.last = time.monotonic()
        app = ThreadingHTTPServer(("127.0.0.1", 0), Control)
        app.capture = capture
        app.token = secrets.token_urlsafe()
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.live = Live(session="collaboration")
        self.live.path = Path(home.name) / "endpoint.json"
        self.live.path.write_text(json.dumps({"port": app.server_port, "token": app.token}))
        Thread(target=app.serve_forever, args=(.05,), daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        self.addCleanup(capture.stop)

    def test_turns(self):
        def model(capture, instruction):
            ask = lambda call, connected: wait_for_answer(capture.turn, call, connected)
            first = ask(dict(call_id="a", kind="advice", question="Which layout?"), capture.fresh)
            second = ask(dict(call_id="b", kind="desktop", question="Open preview"), capture.fresh)
            return {"ok": True, "reply": first["result"] + " " + second["state"]}

        with patch("farnaut_live.delegate.delegate", model):
            a = self.live.do("Review", handoff=True)
            self.assertEqual(a["state"], "needs_help")
            self.assertEqual(self.live.status()["request"], a["request"])
            self.assertFalse(self.live.do("Replace")["ok"])
            self.assertFalse(self.live.reply("wrong", "Skip")["ok"])
            b = self.live.reply(a["request"]["id"], "两列")
            self.assertEqual(b["request"]["kind"], "desktop")
            self.assertFalse(self.live.reply(a["request"]["id"], "stale")["ok"])
            done = self.live.reply(b["request"]["id"], "No preview here", decline=True)
            self.assertEqual(done["state"], "finished")
            self.assertEqual(done["reply"], "两列 declined")
            self.assertFalse(self.live.reply(b["request"]["id"], "again")["ok"])
            self.assertNotIn("request", self.live.status())

    def test_stop_and_expiry(self):
        def model(capture, instruction):
            return wait_for_answer(capture.turn, dict(call_id="c", kind="work", question="Compare"), capture.fresh)
        with patch("farnaut_live.delegate.delegate", model):
            pending = self.live.do("Check")
            self.capture.turn.deadline = time.monotonic()
            self.assertFalse(self.live.reply(pending["request"]["id"], "late")["ok"])
            self.assertTrue(self.capture.busy.acquire(timeout=1))
            self.capture.busy.release()
            self.live.do("Check")
            self.capture.stop()
            self.assertTrue(self.capture.busy.acquire(timeout=1))
            self.capture.busy.release()
            self.assertNotIn("request", self.live.status())

    def test_permissions_and_shell(self):
        client = MagicMock()
        client.powershell.return_value = dict(exitCode=0, timedOut=False, stdout="x"*700, stderr="private")

        def model(capture, instruction):
            turn = capture.turn
            ask = turn.submit(dict(call_id="x", kind="desktop", question="Switch"), capture.fresh)
            def call(**kw):
                return turn.run_shell(kw, capture.fresh)
            results = [ask, call(name="other", call_id="a"), call(name="build", call_id="b", args="ignored"),
                       call(name="build", call_id="c"), call(name="build", call_id="d")]
            return {"ok": True, "results": results}

        with patch("farnaut_live.__main__.paired", return_value=client), patch("farnaut_live.delegate.delegate", model):
            result = self.live.do("read", shell={"build": "Write-Output 123"})
        self.assertEqual([r["status"] for r in result["results"]],
                         ["rejected", "rejected", "rejected", "completed", "rejected"])
        output = result["results"][3]
        self.assertTrue(output["truncated"])
        self.assertEqual(len(output["stdout"]), 600)
        self.assertNotIn("stderr", output)
        client.powershell.assert_called_once_with("Write-Output 123", timeout=5)

    def test_direct_input_per_goal(self):
        self.capture.region = [-800, 30, 1600, 800]
        client = MagicMock()
        window = dict(hwnd="0x0011", pid=10, isActive=True)
        client.request.side_effect = lambda path, *args, **kwargs: (
            {"windows": [window]} if path == "window/list" else {"ok":True, "executedCount":1})
        call = dict(call_id="move", steps=[dict(type="click", x=0, y=399)], size=[800,400])

        def model(capture, instruction):
            turn = capture.turn
            if turn.allow:
                turn.submit(dict(call_id="ask", kind="work", question="Check"), capture.fresh)
                self.assertEqual(turn.run_input(call, capture.fresh)["status"], "completed")
                self.assertEqual(turn.run_input(call, capture.fresh)["status"], "rejected")
                window["pid"] = 11
                changed = turn.run_input({**call,"call_id":"changed"}, capture.fresh)
                self.assertEqual(changed["status"], "inactive")
                with turn.condition:
                    turn.condition.wait_for(lambda: turn.answer, 1)
            return {"ok":True, "status":turn.run_input(call, capture.fresh)["status"]}

        with patch("farnaut_live.__main__.paired", return_value=client), patch("farnaut_live.delegate.delegate", model):
            first = self.live.do("Check", allow=["pointer"], hwnd="0x0011")
            done = self.live.reply(first["request"]["id"], "verified")
            self.assertEqual([i["status"] for i in done["input"]], ["completed","inactive"])
            self.assertEqual(self.live.do("Read")["status"], "rejected")
        dispatched = [c for c in client.request.call_args_list if c.args[0] != "window/list"]
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0].args, ("input/pointer", {"expectedHwnd":"0x0011",
                         "actions":[dict(type="click", x=-799, y=829, count=1, button="left")]}))

    def test_windows_and_parameterized_shell(self):
        rows = [dict(hwnd="0x0011",pid=3,isActive=True,processName="preview",title="First"),
                dict(hwnd="0x0022",pid=4,isActive=False,processName="reader",title="Second"),
                dict(hwnd="0x0033",pid=5,isActive=False,processName="editor",title="private")]
        client = MagicMock()
        def request(path, body=None, **kwargs):
            if path == "window/list":
                return {"windows":rows}
            if path == "window/focus":
                for row in rows:
                    row["isActive"] = row["hwnd"] == body["hwnd"]
                return {"ok":True}
            if path == "agent/observe/window":
                return dict(hwnd="0x0022",pid=4,windowBound=True,
                            controls=[dict(name="Save",role="Button",value="private")])
            raise AssertionError(path)
        client.request.side_effect = request
        client.powershell.return_value = dict(stdout="value",exitCode=0,timedOut=False)
        def model(capture, goal):
            turn = capture.turn
            def window(op, index, cid):
                return turn.run_window(dict(operation=op,id=index,call_id=cid), capture.fresh)
            def shell(**data):
                return turn.run_shell(dict(call_id="stdin",name="label",**data), capture.fresh)
            before = window("list",0,"a")
            bad = shell(input="line\nbreak")
            missing = shell()
            ok = shell(input="demo")
            rows.append(dict(hwnd="0x0044",pid=6,isActive=False,processName="editor",title="New"))
            next_view = window("focus",2,"b")
            layout = window("layout",0,"c")
            self.assertEqual(turn.hwnd, "0x0022")
            rows[1]["pid"] = 40
            after = window("list",0,"d")
            return dict(ok=True, before=before, next=next_view, layout=layout, after=after,
                        bad=bad, missing=missing, sent=ok)
        with patch("farnaut_live.__main__.paired", return_value=client), patch("farnaut_live.delegate.delegate", model):
            done = self.live.do("review", allow=["windows","layout"], hwnd=["0x11","0x22"],
                                apps=["editor"], shell_input={"label":"$input | Write-Output"})
        self.assertTrue(done["ok"], done)
        self.assertNotIn("private",json.dumps(done))
        self.assertEqual([w["title"] for w in done["before"]["windows"]], ["First","Second"])
        self.assertEqual([w["title"] for w in done["next"]["windows"]], ["First","Second","New"])
        self.assertEqual([w["id"] for w in done["after"]["windows"]], [1,3])
        self.assertEqual(done["layout"]["controls"], [{"name":"Save","role":"Button"}])
        self.assertEqual(done["bad"]["status"],"rejected")
        self.assertEqual(done["missing"]["status"],"rejected")
        self.assertEqual(done["sent"]["stdout"],"value")
        client.powershell.assert_called_once_with("$input | Write-Output", timeout=5, stdin="demo\n")

    def test_scope_boundaries(self):
        from farnaut_live.turn import Turn
        from farnaut_live.desktop import permissions
        for args in [(["windows"],["0x01","0x1"],()), (["pointer"],None,["editor"]),
                     (["windows"],None,["*.exe"]), (["keyboard"],["0x1","0x2"],())]:
            with self.assertRaises(ValueError):
                permissions(*args)
        for invalid in ["", "x"*161, "x\ny"]:
            with self.assertRaises(ValueError):
                self.live.do("read", when=invalid)
        with self.assertRaises(ValueError):
            self.live.do("read", shell={"x":"a"}, shell_input={"x":"b"})
        with self.assertRaises(ValueError):
            Live().start(region=[0,0,20,20], keep_alive=31)
        with self.assertRaises(ValueError):
            Live().start(instant=True)
        with self.assertRaises(ValueError):
            Live().start(monitor=0,instant=1)
        a = Turn(self.capture,False,{"task":"Get-Date"},None)
        b = Turn(self.capture,False,{"task":"Get-Date"},None)
        self.assertEqual(a.scope(),b.scope())
        b.shell["task"] = "Get-Location"
        self.assertNotEqual(a.scope(),b.scope())
        self.assertNotIn("Get-Date",str(a.scope()))
        b.shell = a.shell
        b.windows.bound[5] = 45
        self.assertNotEqual(a.scope(),b.scope())

    def test_park_scope_and_expiry(self):
        from farnaut_live.delegate import Browser
        from farnaut_live.turn import Turn
        turn = Turn(self.capture, False, {"read":"Get-Date"}, None)
        worker = Browser(self.capture)
        self.addCleanup(worker.close)
        worker.app = MagicMock()
        worker.app.session = None
        worker.scope = turn.scope()
        worker.until = time.monotonic() + 5
        worker.page = page = MagicMock()
        page.evaluate.return_value = True
        other = Turn(self.capture, True, {"read":"Get-Date"}, None)
        self.assertFalse(worker.resume(other, other.scope()))
        page.evaluate.assert_not_called()
        self.assertTrue(worker.resume(turn, turn.scope()))
        self.assertIs(worker.app.turn, turn)
        self.assertTrue(worker.app.session)
        worker.until = time.monotonic() - 1
        self.assertFalse(worker.resume(turn, turn.scope()))
        for _ in range(25):
            if worker.page is None:
                break
            time.sleep(.02)
        self.assertIsNone(worker.page)
        self.assertIsNone(worker.app.session)
        page.evaluate.assert_called_with("window.liveClose?.()")

    def test_watch_and_window_tools(self):
        model = live_session({}, handoff=False, allow=["layout","windows"], when="Ready",
                             shell=["data"], inputs=["data"])["delegation"]["responses"]
        tools = {t["name"] for t in model["tools"]}
        self.assertTrue({"windows", "focus", "layout"} <= tools)
        self.assertNotIn("arrange", tools)
        self.assertTrue({"detail","observe","watch"} <= tools)
        self.assertIn("shell_input",tools)
        self.assertNotIn("desktop_input",tools)
        self.assertNotIn("shell",tools)
        self.assertEqual(model["tool_choice"], "none")
        self.assertEqual(model["reasoning"], {"effort":"none"})
        self.assertEqual(model["text"], {"verbosity":"low"})
        self.assertFalse(model["parallel_tool_calls"])

    def test_detail_never_leaves_crop_or_replaces_overview(self):
        from farnaut_live.turn import Turn
        self.capture.region = [-800,10,400,200]
        self.capture.settings["route"] = "screen/region/stream"
        client = MagicMock()
        client.request.return_value.headers = dict(zip(
            ("X-Desktop-X","X-Desktop-Y","X-Desktop-Width","X-Desktop-Height"), ("-624","10","224","200")))
        client.request.return_value.content = b"\xff\xd8\xff\xd9"
        turn = Turn(self.capture,False,{},lambda: client)
        call = dict(call_id="1",x=199,y=0,size=[200,100])
        for data in (dict(x=-1),dict(y=100),dict(x=True),dict(size=[0,0]),dict(extra=5)):
            self.assertEqual(turn.detail({**call,**data},self.capture.fresh)["status"],"rejected")
        client.request.assert_not_called()
        result = turn.detail(call,self.capture.fresh)
        self.assertEqual(result["rect"],[88,0,112,100])
        self.assertEqual(client.request.call_args.kwargs["params"],
                         dict(x=-624,y=10,width=224,height=200,format="jpg",quality=94))
        self.assertEqual(turn.detail(call,self.capture.fresh)["status"],"rejected")
        self.assertEqual(client.request.call_count,1)
        client.request.return_value.headers["X-Desktop-X"]="-625"
        self.assertEqual(turn.detail(dict(call,call_id="2"),self.capture.fresh),{"status":"rejected"})
        self.assertFalse(turn.inputs)

    def test_live_instructions_follow_grants(self):
        def config(allow=(), handoff=False):
            return live_session({}, handoff=handoff, allow=allow)["delegation"]["responses"]
        basic = config()
        self.assertIn("WAIT", basic["instructions"])
        self.assertNotIn("desktop_input", basic["instructions"])
        self.assertNotIn("arrange", basic["instructions"])
        granted = config(["windows","arrange","keyboard"], True)
        self.assertIn("side-by-side", granted["instructions"])
        self.assertIn("desktopOwner", granted["instructions"])
        tools = {t["name"]:t["parameters"] for t in granted["tools"]}
        self.assertNotIn("window", tools)
        self.assertNotIn("layout", tools)
        self.assertEqual(tools["arrange"]["properties"]["position"]["enum"], ["left","right","fill"])
        self.assertEqual(tools["focus"]["required"], ["id"])
        self.assertEqual(tools["windows"]["required"], [])

    def test_context_and_rejected_actions(self):
        from farnaut_live.turn import Turn
        rows = [dict(hwnd=hex(i), pid=i, processName="demo", title="private", isActive=i==5)
                for i in range(1,6)]
        rows.append(dict(hwnd="0x70",pid=99,processName="other",title="private",isActive=False))
        client = MagicMock()
        client.request.return_value = dict(windows=rows)
        client.powershell.return_value = dict(stdout="secret", exitCode=0, timedOut=False)
        turn = Turn(self.capture,False,{"save":"hidden command"},lambda:client,["windows"],
                    [r["hwnd"] for r in rows[:5]])
        turn.select(turn.windows.bind(client))
        state = turn.context()
        self.assertEqual(state["lastFocus"],5)
        self.assertEqual(state["targets"][0],[5,"demo"])
        self.assertEqual(state["more"],1)
        self.assertEqual(state["unused"],["save"])
        self.assertEqual(client.request.call_count,1)
        focus = turn.run_window(dict(operation="focus",id=1,call_id="a"),self.capture.fresh)
        self.assertEqual(focus["reason"],"focus_mismatch")
        self.assertEqual(turn.hwnd,"0x5")
        turn.run_shell(dict(name="save",call_id="b"),self.capture.fresh)
        duplicate = turn.run_shell(dict(name="save",call_id="c"),self.capture.fresh)
        self.assertEqual(duplicate["reason"],"already_used")
        self.assertEqual(client.powershell.call_count,1)
        self.assertEqual(turn.context()["unused"],[])
        for value in ("other","private","hidden","secret","hwnd","pid"):
            self.assertNotIn(value,json.dumps(turn.context()))

    def test_other_window_click_is_never_dispatched_or_redirected(self):
        from farnaut_live.turn import Turn
        self.capture.region = [-1000, 50, 1200, 600]
        rows = [dict(hwnd=hex(80+i),pid=2+i,processName="editor",isActive=i==0,
                     rect=dict(x=-1000+600*i,y=50,w=600,h=600)) for i in range(2)]
        client = MagicMock()
        client.request.return_value = {"windows":rows}
        turn = Turn(self.capture,False,{},lambda:client,["windows","pointer","keyboard"],
                    [r["hwnd"] for r in rows])
        turn.select(turn.windows.bind(client))
        call = dict(call_id="a",size=[600,300],steps=[dict(type="type",text="hidden"),
                                                      dict(type="click",x=300,y=50)])
        result = turn.run_input(call, self.capture.fresh)
        self.assertEqual(result,dict(status="rejected",reason="outside_foreground",candidate=2))
        self.assertEqual(turn.inputs,[])
        for step,reason in [(dict(type="type",text="private\n"),"invalid_text"),
                            (dict(type="keys",combo="win+r"),"invalid_chord"),
                            (dict(type="click",x=600,y=0),"outside_view")]:
            invalid = turn.run_input({**call,"steps":[step],"call_id":reason},self.capture.fresh)
            self.assertEqual(invalid,dict(status="rejected",reason=reason))
        self.assertEqual(turn.hwnd,rows[0]["hwnd"])
        self.assertEqual(turn.run_input(call,self.capture.fresh)["status"],"rejected")
        self.assertEqual([c.args[0] for c in client.request.call_args_list],["window/list"]*2)

    def test_paste_requires_keyboard_and_explicit_grant(self):
        from farnaut_live.desktop import translate, permissions
        with self.assertRaises(ValueError):
            permissions(["paste"], "0x11")
        def actions(allow, text):
            return translate([dict(type="type",text=text)], [100,100], [0,0,100,100], allow)
        self.assertNotIn("useClipboard",actions(["keyboard"],"观察结果")[0])
        self.assertTrue(actions(["keyboard","paste"],"观察结果")[0]["useClipboard"])
        self.assertNotIn("useClipboard",actions(["keyboard","paste"],"Orbit")[0])
        with self.assertRaises(ValueError):
            actions(["keyboard","paste"],"line\nbreak")

    def test_input_limits(self):
        from farnaut_live.desktop import translate
        for opts in [dict(allow=["keyboard"]), dict(hwnd="0x0011"), dict(allow=["shell"], hwnd="0x0011"),
                     dict(allow=["pointer"], hwnd="0x00")]:
            with self.assertRaises(ValueError):
                self.live.do("No", **opts)
        def convert(steps, allow=("pointer",)):
            return translate(steps, [320,160], [20,10,640,320], allow)
        for bad in [dict(type="click", x=320, y=0), dict(type="move", x=True, y=0),
                    dict(type="scroll", x=1, y=1, amount=0), dict(type="keys", combo="enter"),
                    dict(type="click", x=1, y=2, target="@1"), dict(type="drag", x=0,y=0,toX=-1,toY=0)]:
            with self.assertRaises(ValueError):
                convert([dict(type="move", x=0, y=0), bad])
        for bad in [dict(type="keys", combo="win+r"), dict(type="type", text="line\n"),
                    dict(type="type", text="value", useClipboard=True), dict(type="click", x=1, y=1)]:
            with self.assertRaises(ValueError):
                convert([bad], ("keyboard",))
        self.assertEqual(convert([dict(type="drag", x=0, y=0, toX=319, toY=159)]),
                         [dict(type="drag", fromX=21, fromY=11, toX=659, toY=329)])
        self.assertEqual(convert([dict(type="keys", combo="Ctrl+A")], ("keyboard",)),
                         [dict(type="keys", combo=["ctrl","a"])])
        for allow in [(), ("pointer",), ("keyboard",)]:
            schema = live_session({}, handoff=False, allow=allow)["delegation"]["responses"]["tools"]
            advertised = [t for t in schema if t["name"] == "desktop_input"]
            self.assertEqual(bool(advertised), bool(allow))
            self.assertEqual('"click"' in json.dumps(advertised), "pointer" in allow)
            self.assertEqual('"combo"' in json.dumps(advertised), "keyboard" in allow)

    def test_input_blocked_during_desktop_help(self):
        from farnaut_live.turn import Turn
        self.capture.region = [0,0,100,100]
        turn = Turn(self.capture, True, {}, MagicMock(), ["pointer"], "0x123")
        turn.owner = 42
        turn.submit(dict(call_id="a", kind="desktop", question="Check"), self.capture.fresh)
        call = dict(call_id="click", steps=[dict(type="click", x=10,y=10)], size=[100,100])
        self.assertEqual(turn.run_input(call, self.capture.fresh)["status"], "rejected")
        turn.paired.assert_not_called()

    def test_tool_scope(self):
        for handoff in (False, True):
            model = live_session({}, handoff=handoff, shell={"build": "private script"})["delegation"]["responses"]
            self.assertNotIn("private script", json.dumps(model))
            tools = {t["name"]: t["parameters"]["properties"] for t in model["tools"]}
            self.assertEqual("desktop" in tools["ask_agent"]["kind"]["enum"], handoff)
            self.assertEqual(tools["shell"]["name"]["enum"], ["build"])
            self.assertNotIn("farnaut", tools)
        for shell in ([("x","a"),("x","b")], {"bad name":"x"}, {"bad":"a\nb"}):
            with self.assertRaises(ValueError):
                self.live.do("read", shell=shell)

    def test_caller_loop_and_progress(self):
        def model(capture, instruction):
            results = []
            for kind in ("advice", "desktop"):
                call = dict(call_id=kind, kind=kind, question="Help with " + kind)
                results.append(wait_for_answer(capture.turn, call, capture.fresh))
            return {"ok": True, "results": results}

        def handle(request):
            self.assertEqual(self.live.status()["agentState"], "thinking")
            if request["kind"] == "advice":
                return "Choose green"
            return None

        with patch("farnaut_live.delegate.delegate", model):
            final = self.live.do("Review", handoff=True, on_request=handle)
        self.assertEqual(final["state"], "finished")
        self.assertEqual([r["state"] for r in final["results"]], ["answered", "declined"])
        self.assertEqual(final["results"][0]["result"], "Choose green")

    def test_budget_pauses_once_and_is_bounded(self):
        def model(capture, instruction):
            capture.turn.deadline = time.monotonic() + 10
            result = wait_for_answer(capture.turn, dict(call_id="job", kind="work", question="Check"), capture.fresh)
            return {"ok": True, "answer": result, "remaining": capture.turn.deadline - time.monotonic()}

        with patch("farnaut_live.delegate.delegate", model):
            pending = self.live.do("Check")
            self.assertEqual(pending["agentState"], "waiting")
            rid = pending["request"]["id"]
            self.assertFalse(self.live.progress("wrong", "thinking")["ok"])
            self.assertLessEqual(self.live.status()["replyWithinSeconds"], 10)
            self.assertTrue(self.live.progress(rid, "thinking")["ok"])
            remaining = self.capture.turn.remaining
            self.assertTrue(self.live.progress(rid, "executing")["ok"])
            self.assertTrue(self.live.progress(rid, "executing")["ok"])
            self.assertFalse(self.live.progress(rid, "thinking")["ok"])
            self.assertEqual(self.capture.turn.remaining, remaining)
            self.assertEqual(self.capture.turn.deadline, self.capture.deadline)
            self.assertEqual(self.live.status()["agentState"], "executing")
            final = self.live.reply(rid, "verified")
            self.assertEqual(final["answer"]["state"], "answered")
            self.assertLessEqual(final["remaining"], 10)
            self.assertFalse(self.live.progress(rid, "executing")["ok"])

    def test_expired_transport_preserves_pending_request(self):
        def model(capture, goal):
            turn = capture.turn
            turn.submit(dict(call_id="a", kind="work", question="What code?"), capture.fresh)
            prompt = turn.resume_after_expiry(goal, [{"status": "completed", "results": []}])
            return {"ok": True, "prompt": prompt, "batches": []}

        with patch("farnaut_live.delegate.delegate", model):
            pending = self.live.do("Inspect")
            rid = pending["request"]["id"]
            with self.capture.condition:
                self.assertTrue(self.capture.condition.wait_for(
                    lambda: self.capture.turn.transport == "waiting_for_reply", timeout=1))
            self.assertEqual(self.live.progress(rid, "executing")["transport"], "waiting_for_reply")
            self.assertFalse(self.live.do("Duplicate")["ok"])
            final = self.live.reply(rid, "indigo")
            self.assertEqual(final["resumes"], 1)
            self.assertEqual(len(final["batches"]), 1)
            self.assertIn("What code?", final["prompt"])
            self.assertIn("indigo", final["prompt"])
            self.assertFalse(self.live.reply(rid, "again")["ok"])

    def test_resume_normal_progress_only_once_and_keep_clock(self):
        from farnaut_live.turn import Turn
        turn = Turn(self.capture,False,{"save":"never expose script"},None,act_for=10)
        turn.inputs.append(dict(actions=["keys"],status="completed"))
        self.assertTrue(turn.action_allowed(start=True))
        end = turn.action_end
        turn.segment_start = time.monotonic()-7
        turn.checkpoint({"follow":dict(start=1000,seconds=12,interval=1,views=[2000],mode="act")})
        context = turn.resume_after_expiry("Keep playing",[])
        self.assertIn("Keep playing",context)
        self.assertNotIn("never expose script",context)
        self.assertIsNone(turn.resume_after_expiry("Keep playing",[]))
        self.assertEqual(turn.action_end,end)
        self.assertGreaterEqual(turn.browser_state()["follow"]["elapsedMs"],6000)
        turn.inputs.append(dict(actions=["keys"],status="unknown"))
        self.assertIsNone(turn.resume_after_expiry("Keep playing",[]))
        turn.inputs[-1]["status"] = "completed"
        for i in range(2):
            self.assertTrue(turn.resume_after_expiry("Keep playing",[]))
            turn.inputs.append(dict(actions=["keys"],status="completed"))
        self.assertIsNone(turn.resume_after_expiry("Keep playing",[]))

    def test_action_deadline_checked_inside_batch_and_while_waiting(self):
        from farnaut_live.turn import Turn
        self.capture.region = [0,0,300,200]
        client = MagicMock()
        row = dict(hwnd="0x11",pid=11,isActive=True)
        calls = []
        def request(path,body=None,**opts):
            if path == "window/list":
                return dict(windows=[row])
            calls.append(body)
            turn.action_end = time.monotonic()-.1
            return dict(ok=True,executedCount=1)
        client.request.side_effect = request
        turn = Turn(self.capture,False,{"test":"x"},lambda:client,["keyboard","windows"],"0x11",act_for=2)
        turn.select(turn.windows.bind(client))
        call = dict(steps=[dict(type="keys",combo="left")]*3,size=[300,200],call_id="one")
        result = turn.run_input(call,self.capture.fresh)
        self.assertEqual(result["reason"],"action_deadline")
        self.assertEqual(result["executedCount"],1)
        self.assertEqual(len(calls),1)
        self.assertEqual(turn.context()["actionSecondsLeft"],0)
        self.assertEqual(turn.run_shell(dict(name="test",call_id="two"),self.capture.fresh)["reason"],
                         "action_deadline")
        client.powershell.assert_not_called()
        self.assertTrue(turn.active())
        self.assertIsNone(turn.resume_after_expiry("move",[]))
        self.assertFalse(turn.action_allowed(start=True))

    def test_timing_validation_and_mode_routing(self):
        from farnaut_live.turn import Turn
        for opts in (dict(act_for=True),dict(act_for=0),dict(act_for=9,budget=8),dict(act_for=1,handoff=True)):
            with self.assertRaises(ValueError):
                self.live.do("Play",**opts)
        from unittest.mock import patch
        with patch.object(self.live, "_advance", return_value={"state":"finished"}) as dispatch:
            self.live.do("Play", act_for=60)
            self.assertEqual(dispatch.call_args.kwargs["budget"],90)
        turn = Turn(self.capture,False,{},None)
        turn.configure("Pause immediately and transcribe the small text")
        self.assertTrue(turn.interactive and turn.precise)
        other = Turn(self.capture,False,{},None)
        other.configure("看到变化就暂停，核对标注")
        self.assertTrue(other.interactive and other.precise)
        basic = Turn(self.capture,False,{},None)
        basic.configure("Watch and summarize at the end")
        self.assertFalse(basic.interactive or basic.precise)

    def test_replay_bounded_fresh_and_owned_by_one_goal(self):
        from farnaut_live.turn import Turn
        turn = Turn(self.capture,False,{},None)
        t = time.monotonic()
        for i in range(35):
            turn.history.add(t-8+i*.22,b"\xff\xd8"+bytes([i])*225000)
        self.assertLessEqual(turn.history.bytes,4*1024*1024)
        def call(cid,seconds=6):
            return turn.replay(dict(call_id=cid,seconds=seconds),self.capture.fresh)
        self.assertEqual(call("off")["status"],"rejected")
        turn.recording = True
        self.assertEqual(call("bad",7)["status"],"rejected")
        frames = call("a")["frames"]
        self.assertEqual(len(frames),3)
        self.assertGreater(frames[0]["agoMs"],frames[2]["agoMs"])
        self.assertLessEqual(frames[0]["agoMs"],6000)
        self.assertEqual(call("a")["status"],"rejected")
        self.assertEqual(call("b")["status"],"completed")
        turn.history.trim(t+7)
        self.assertFalse(call("c")["frames"])
        self.assertEqual(call("d")["status"],"rejected")
        self.assertEqual(Turn(self.capture,False,{},None).history.bytes,0)

    def test_no_retry_on_uncertain_action(self):
        from farnaut_live.turn import Turn
        turn = Turn(self.capture, False, {}, None)
        self.assertIsNone(turn.resume_after_expiry("goal", []))
        turn.questions = 1
        turn.request = {"id": "sample"}
        self.assertIsNone(turn.resume_after_expiry("goal", [{"status": "unknown"}]))
        turn.attempts["build"] = "unknown"
        self.assertIsNone(turn.resume_after_expiry("goal", []))

    def test_stop_during_provider_expiry_never_reconnects(self):
        from farnaut_live.turn import Turn
        turn = Turn(self.capture, False, {}, None)
        turn.questions = 1
        turn.request = {"id": "a"}
        output = []
        waiter = Thread(target=lambda: output.append(turn.resume_after_expiry("task", [])), daemon=True)
        waiter.start()
        with self.capture.condition:
            self.assertTrue(self.capture.condition.wait_for(lambda: turn.transport == "waiting_for_reply", 1))
        self.capture.stop()
        waiter.join(1)
        self.assertEqual(output, [None])
        self.assertEqual(turn.resumes, 0)
        self.assertFalse(turn.progress("a", "thinking")["ok"])
        self.assertFalse(turn.reply("a", "late", False)["ok"])

    def test_expiry_after_reply_can_resume_once_without_replay(self):
        def model(capture, goal):
            turn = capture.turn
            wait_for_answer(turn, dict(call_id="a", kind="advice", question="why?"), capture.fresh)
            context = turn.resume_after_expiry(goal, [])
            retry = turn.resume_after_expiry(goal, [])
            return {"ok": True, "context": context, "retry": retry}
        with patch("farnaut_live.delegate.delegate", model):
            first = self.live.do("Review")
            final = self.live.reply(first["request"]["id"], "approved evidence")
        self.assertIn("approved evidence", final["context"])
        self.assertIsNone(final["retry"])
        self.assertEqual(final["resumes"], 1)

    def test_direct_submit_and_desktop_lock(self):
        from farnaut_live.turn import Turn
        turn = Turn(self.capture, True, {"read": "Get-Date"}, MagicMock())
        receipt = turn.submit(dict(call_id="a", kind="desktop", question="Open"), self.capture.fresh)
        self.assertEqual(receipt["status"], "submitted")
        self.assertEqual(turn.agent_context()["desktopOwner"], "agent")
        self.assertTrue(turn.agent_context()["canRequestDesktop"])
        self.assertNotIn("No desktop actions", live_session({}, handoff=True)["instructions"])
        self.assertEqual(turn.run_shell(dict(call_id="b", name="read"), self.capture.fresh)["status"], "rejected")
        turn.paired.assert_not_called()
        self.assertEqual(turn.submit(dict(call_id="c", kind="work", question="lookup"),
                                     self.capture.fresh)["status"], "rejected")
