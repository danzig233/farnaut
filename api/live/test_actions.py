"""Offline tests for scoped Live actions. No Windows, microphone or API key needed."""
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from unittest import TestCase, mock

import requests

from farnaut_live import probe
from farnaut_live.actions import Action, live_session


class Actions(TestCase):
    def setUp(self):
        self.client = mock.Mock()
        self.pid = 17
        self.controls = [{"role":"Button", "name":"Save", "enabled":True, "click":"@5"}]
        self.changed = False
        self.clicks = 0
        self.fail = False
        self.client.request.side_effect = self.request
        self.action = Action(self.client, "0x1234", "Save", "Saved")

    def request(self, path, data=None, timeout=None):
        if path == "window/list":
            return {"windows":[{"hwnd":"0x1234", "pid":self.pid}]}
        if path == "agent/observe/window":
            self.assertEqual(data, {"hwnd":"0x1234"})
            return {"hwnd":"0x1234", "windowBound":True, "more":self.changed, "controls":self.controls}
        self.assertEqual(path, "input/agent")
        self.assertEqual(data, {"actions":[{"type":"click", "target":"@5"}]})
        self.clicks += 1
        if self.fail:
            raise requests.Timeout()
        self.controls = [{"name":"Saved"}]
        return {"ok":True}

    def test_concurrent_clicks_and_replay(self):
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda i: self.action.run(str(i), "click"), [0,1,2,3]))
        self.assertEqual(sum(r["status"] == "marker_appeared" for r in results), 1)
        self.assertEqual(self.action.run("0", "click"), results[0])
        self.assertEqual(self.clicks, 1)
        self.assertTrue(self.action.run("check", "inspect")["marker"])
        self.assertEqual([c.args[0] for c in self.client.task.call_args_list], ["start", "done"])

    def test_changed_window_and_ambiguous_controls(self):
        self.pid = 18
        self.assertEqual(self.action.run("changed", "click")["status"], "unavailable")
        self.pid = 17
        self.changed = True
        self.assertEqual(self.action.run("partial", "click")["status"], "unavailable")
        self.changed = False
        self.controls *= 2
        self.assertEqual(self.action.run("ambiguous", "click")["status"], "unavailable")
        self.controls = [{"name":"Saved"}]
        self.assertEqual(self.action.run("already", "click")["status"], "already_present")
        self.assertEqual(self.clicks, 0)

    def test_disconnect_before_dispatch(self):
        active = mock.Mock(side_effect=[True, False])
        self.assertEqual(self.action.run("a", "click", active)["status"], "inactive")
        self.assertEqual(self.clicks, 0)
        self.assertEqual(self.client.task.call_args.args[0], "done")

    def test_timeout_not_retried(self):
        self.fail = True
        self.assertEqual(self.action.run("a", "click")["status"], "unknown")
        self.assertEqual(self.action.run("b", "click")["status"], "already_attempted")
        self.assertEqual(self.clicks, 1)
        self.assertEqual(self.client.task.call_args.args[0], "done")

    def test_session_lifecycle(self):
        self.assertNotIn("responses", live_session()["delegation"])
        self.assertEqual(live_session("Save")["delegation"]["responses"]["tools"][0]["name"], "farnaut")
        with probe.server("test", action=self.action) as app:
            thread = Thread(target=app.serve_forever, daemon=True)
            thread.start()
            try:
                base = "http://" + app.host
                headers = {"Origin": base}
                def run(**extra):
                    return requests.post(base+"/tool", headers=headers, timeout=3,
                        json={"operation":"click", "call_id":"demo", **extra})
                self.assertEqual(run().status_code, 403)
                with mock.patch.object(probe, "exchange", return_value="answer"):
                    data = requests.post(base+"/session", timeout=3, headers={**headers, "Content-Type":"application/sdp"},
                        data="v=0\r\nm=audio\r\nm=video\r\na=rtpmap:100 H264/90000").json()
                headers["X-Live-Session"] = data["token"]
                self.assertEqual(run(hwnd="other").status_code, 400)
                self.assertEqual(run().json()["status"], "marker_appeared")
                requests.post(base+"/disconnect", headers=headers, timeout=3).raise_for_status()
                self.assertEqual(run().status_code, 403)
            finally:
                app.shutdown()
                thread.join()


class Sequences(TestCase):
    def setUp(self):
        self.client = mock.Mock()
        self.names = ("Save", "Review", "Finish")
        self.steps = [{"operation":"click", "target":f"A{i+1}"} for i in range(3)]
        self.index = 0
        self.verify = True
        self.client.request.side_effect = self.request
        self.action = Action(self.client, "0x1234", "Save", "done0",
                             ("0x1234", "Review", "done1"), ("0x1234", "Finish", "done2"))

    def request(self, path, data=None, timeout=None):
        if path == "window/list":
            return {"windows":[{"hwnd":"0x1234", "pid":1}]}
        if path == "agent/observe/window":
            rows = []
            if self.index < 3:
                rows.append({"role":"Button", "name":self.names[self.index], "enabled":True,
                             "click":f"@{self.index}"})
            if self.index and self.verify:
                rows.append({"name":f"done{self.index-1}"})
            return {"windowBound":True,"hwnd":"0x1234","pid":1,"controls":rows}
        self.assertEqual(path, "input/agent")
        self.assertEqual(data["actions"][0]["target"], f"@{self.index}")
        self.index += 1
        return {"ok":True}

    def test_reuse_and_single_task(self):
        result = self.action.run("batch", self.steps)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.index, 3)
        paths = [c.args[0] for c in self.client.request.call_args_list]
        self.assertEqual(paths.count("window/list"), 1)
        self.assertEqual(paths.count("agent/observe/window"), 4)
        self.assertEqual(self.client.task.call_count, 2)
        self.assertEqual(self.action.run("batch", self.steps), result)
        self.assertEqual(self.index, 3)

    def test_reused_id_different_steps(self):
        self.assertEqual(self.action.run("batch", self.steps[:1])["status"], "completed")
        self.assertEqual(self.action.run("batch", self.steps[1:])["status"], "rejected")
        self.assertEqual(self.index, 1)

    def test_preflight_whole_batch(self):
        for steps in ([], self.steps*5, self.steps[:1]*2, self.steps + [{"operation":"click","target":"A4"}],
                      self.steps + [{"operation":"click","target":"A2","text":"no"}]):
            self.assertEqual(self.action.run("bad", steps)["status"], "rejected")
        self.assertEqual(self.index, 0)

    def test_stop_on_missing_marker(self):
        self.verify = False
        with mock.patch("farnaut_live.actions.time.sleep"):
            result = self.action.run("batch", self.steps)
        self.assertEqual(result["status"], "dispatched_unverified")
        self.assertEqual(result["remaining"], 2)
        self.assertEqual(self.index, 1)

    def test_append_and_cancel(self):
        from threading import Event
        entered, release, cancelled = Event(), Event(), Event()
        def hold(step):
            entered.set()
            release.wait(4)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.action.run, "first", self.steps[:2], lambda: not cancelled.is_set(), hold)
            self.assertTrue(entered.wait(2))
            next_job = pool.submit(self.action.run, "second", self.steps[2:], lambda: not cancelled.is_set())
            cancelled.set()
            release.set()
            self.assertEqual(first.result()["status"], "inactive")
            self.assertIn(next_job.result()["status"], ("inactive", "interrupted"))
        self.assertEqual(self.index, 1)
        self.assertEqual(self.action.run("replanned", self.steps[1:])["status"], "completed")

    def test_fifo_append(self):
        from threading import Event
        started, release = Event(), Event()
        def hold(step):
            started.set()
            release.wait(4)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.action.run, "first", self.steps[:1], progress=hold)
            self.assertTrue(started.wait(2))
            second = pool.submit(self.action.run, "second", self.steps[1:])
            release.set()
            self.assertEqual(first.result()["status"], "completed")
            self.assertEqual(second.result()["status"], "completed")
        self.assertEqual(self.index, 3)

    def test_cancel_stream_and_replan(self):
        import json
        from threading import Event
        pause = Event()
        entered = Event()
        original = self.request

        def delayed(path, data=None, timeout=None):
            if path == "input/agent" and self.index == 0:
                entered.set()
                pause.wait(5)
            return original(path, data, timeout)

        self.client.request.side_effect = delayed
        with probe.server("test", action=self.action) as app:
            app.session = "fake"
            app.expiry = float("inf")
            worker = Thread(target=app.serve_forever, daemon=True)
            worker.start()
            base = "http://" + app.host
            headers = {"Origin":base, "X-Live-Session":"fake", "Accept":"application/x-ndjson"}
            try:
                with requests.post(base+"/tool", headers=headers, stream=True, timeout=6,
                                   json={"steps":self.steps, "call_id":"first"}) as response:
                    self.assertTrue(entered.wait(3))
                    revision = requests.post(base+"/cancel", headers=headers, timeout=2).json()["revision"]
                    pause.set()
                    lines = [json.loads(line) for line in response.iter_lines()]
                    self.assertEqual(lines[-1]["result"]["status"], "dispatched_unverified")
                    self.assertEqual(self.index, 1)
                self.assertEqual(requests.post(base+"/tool", headers=headers,
                    json={"steps":self.steps[1:], "call_id":"late"}, timeout=2).status_code, 403)
                headers["X-Live-Revision"] = str(revision)
                res = requests.post(base+"/tool", headers=headers,
                    json={"steps":self.steps[1:], "call_id":"replanned"}, timeout=2)
                lines = [json.loads(line) for line in res.iter_lines()]
                self.assertEqual([l["step"]["target"] for l in lines[:-1]], ["A2","A3"])
                self.assertEqual(lines[-1]["result"]["status"], "completed")
            finally:
                pause.set()
                app.shutdown()
                worker.join()
