"""A capture owns one Playwright thread. Only an explicit goal can start a paid session."""
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
import json
import os
from queue import Queue, Empty
import secrets
from threading import Event, Thread
import time

from . import probe

WARP_TRIALS = ("--force-fieldtrials=WebRTC-ForceDtls13/Enabled/"
               "WebRTC-Sctp-Snap/Enabled/WebRTC-IceHandshakeDtls/Enabled/")


@contextmanager
def bridge(capture):
    closed = Event()
    with probe.server(None, capture.region, capture.action, feed=capture.stream,
                      active=lambda: not closed.is_set() and capture.fresh() and
                      app.turn is not None and app.turn.active()) as app:
        thread = Thread(target=app.serve_forever, args=(.1,), daemon=True)
        thread.start()
        try:
            yield app
        finally:
            closed.set()
            app.session = None
            app.shutdown()
            thread.join()
            app.key = app.turn = None


class Browser:
    """Keep all sync Playwright operations on the same thread, including cleanup."""
    def __init__(self, capture):
        self.capture = capture
        self.queue = Queue()
        self.keep = capture.settings.get("keep_alive", 0)
        self.instant = capture.settings.get("instant", False)
        self.instant_state = "preparing" if self.instant else "off"
        self.ticket = None
        self.preflight = {}
        self.until = 0
        self.prepared = False
        self.browser = self.page = self.scope = None
        self.session = ExitStack()
        self.thread = Thread(target=self.worker, daemon=True)
        self.thread.start()

    def call(self, instruction):
        future = Future()
        self.queue.put((instruction, future))
        return future.result()

    def close(self):
        self.queue.put(None)
        self.thread.join(timeout=6)

    def worker(self):
        with ExitStack() as resources:
            self.resources = resources
            if self.keep or self.instant:
                started = time.monotonic()
                try:
                    self.launch()
                    self.preflight["launch"] = round((time.monotonic()-started)*1000)
                    with self.capture.condition:
                        self.capture.condition.wait_for(lambda: self.capture.last or self.capture.done.is_set(), 5)
                    if not self.capture.fresh():
                        raise ValueError("No fresh capture for preflight")
                    self.open_page()
                    self.preflight["page"] = round((time.monotonic()-started)*1000)
                    if not self.page.evaluate("id => window.livePrepare(id)", 4 if self.instant else None):
                        raise ValueError("Could not prepare WebRTC")
                    self.preflight["peer"] = round((time.monotonic()-started)*1000)
                    self.prepared = True
                    self.until = time.monotonic() + 30
                    if self.instant:
                        self.prepare_ticket(started)
                except Exception:
                    if self.instant:
                        self.instant_state = "fallback"
                    self.disconnect()  # Retry on demand.
            try:
                while True:
                    if self.page and (time.monotonic() >= self.until or not self.capture.fresh()):
                        self.disconnect()
                    try:
                        item = self.queue.get(timeout=.15)
                    except Empty:
                        continue
                    if item is None:
                        return
                    instruction, future = item
                    try:
                        result = self.process(instruction)
                    except (Exception, SystemExit):
                        self.disconnect()
                        result = {"ok": False, "error": "Live interrupted. Verify effects before retrying."}
                    future.set_result(result)
                    del instruction, future, item, result
            finally:
                self.disconnect()

    def launch(self):
        if self.browser and self.browser.is_connected():
            return
        if self.page:
            self.disconnect()
        from playwright.sync_api import sync_playwright, Error
        # Avoid passing a controller key to the driver and its browser children.
        inherited = os.environ.pop("OPENAI_API_KEY", None)
        try:
            api = self.resources.enter_context(sync_playwright())
            for args in ([[WARP_TRIALS], []] if self.instant else [[]]):
                for channel in ("chrome", "msedge", None):
                    try:
                        self.browser = api.chromium.launch(channel=channel, timeout=5000, args=args)
                        self.resources.callback(self.browser.close)
                        return
                    except Error:
                        continue
            raise RuntimeError("No browser")
        finally:
            if inherited:
                os.environ["OPENAI_API_KEY"] = inherited

    def prepare_ticket(self, started):
        offer = self.page.evaluate("window.liveOffer()")
        if not offer or not self.capture.fresh():
            raise ValueError("No active feed")
        key = probe.api_key()
        if not key or not self.capture.fresh():
            raise ValueError("No controller key or feed")
        self.preflight["offer"] = round((time.monotonic()-started)*1000)
        answer, expiry = probe.ticket(offer, key, 4)
        remaining = expiry - time.time() - 3
        if remaining <= 0 or not self.capture.fresh():
            raise ValueError("Expired ticket or capture")
        self.preflight["ticket"] = round((time.monotonic()-started)*1000)
        self.ticket = answer
        self.until = min(self.capture.deadline, time.monotonic()+remaining)
        self.instant_state = "ready"

    def disconnect(self):
        final = None
        if self.ticket:
            self.instant_state = "expired"
        self.ticket = None
        self.until = 0
        self.prepared = False
        if self.page:
            self.app.session = None
            try:
                final = self.page.evaluate("window.liveClose?.()")
            except Exception:
                pass
        self.page = self.scope = None
        try:
            self.session.close()
        except Exception:
            pass

        return final

    def open_page(self):
        self.app = self.session.enter_context(bridge(self.capture))
        page = self.page = self.browser.new_page()
        self.session.callback(page.close)
        page.set_default_timeout(10000)
        page.add_init_script("window.managedLive = true")
        page.set_extra_http_headers({"X-Live-Bridge": self.app.bridge})
        page.goto("http://" + self.app.host)

    def connect(self, key, turn):
        if not self.prepared or time.monotonic() >= self.until:
            self.disconnect()
            self.open_page()
        turn.metrics["offerPrewarmed"] = self.prepared
        self.prepared = False
        page = self.page
        if not turn.active():
            return False
        self.app.turn = turn
        watch = turn.when if not turn.resumes else None
        activation = None
        if self.ticket:
            names = {name:t.button for name,t in self.capture.action.targets.items()} if self.capture.action else {}
            config = probe.live_session(names, handoff=turn.handoff, shell=turn.shell, allow=turn.allow,
                                        inputs=turn.stdin, when=watch)
            backend = config["delegation"]["responses"]
            update = {"instructions":config["instructions"], "delegation":{"type":"responses","responses":{
                "instructions":backend["instructions"], "tools":backend["tools"],
                "tool_choice":backend.get("tool_choice","auto")}}}
            self.app.session = secrets.token_urlsafe()
            self.app.expiry = self.capture.deadline
            activation = dict(answer=self.ticket, token=self.app.session, update=update)
            self.ticket = None
            self.instant_state = "consumed"
            turn.metrics.update(instantUsed=True, dcid=4)
        else:
            self.app.key = key
        page.evaluate("""([watch, activation]) => {
            window.liveCondition = watch;
            window.liveActivation = activation;
            document.querySelector('#mic').checked = false;
            document.querySelector('#start').click();
        }""", [bool(watch), activation])
        deadline = time.monotonic() + 31
        while turn.active() and time.monotonic() < deadline:
            if page.evaluate("window.liveReady() === true"):
                return True
            if page.is_disabled("#stop"):
                turn.metrics["connectionFailure"] = page.evaluate("window.liveFailure || 'transport'")
                return False
            page.wait_for_timeout(50)
        return False

    def resume(self, turn, scope):
        if (not self.page or self.scope != scope or not self.until or time.monotonic() >= self.until
                or not turn.active()):
            return False
        token = secrets.token_urlsafe()
        with self.app.state_lock:
            self.app.turn = turn
            self.app.session = token
            self.app.revision = 0
        try:
            return self.page.evaluate("token => window.liveResume(token)", token)
        except Exception:
            return False

    def process(self, goal):
        turn = self.capture.turn
        turn.mark("workerReady")
        if self.preflight:
            turn.metrics["preflight"] = dict(self.preflight)
        turn.metrics["instantUsed"] = False
        if not turn.active():
            return {"ok": False, "error": "Inactive Live goal."}
        try:
            key = probe.api_key()
        except Exception:
            key = None
        if not key:
            self.disconnect()
            return {"ok": False, "error": "Run farnaut live setup privately on the controller."}
        turn.mark("credentialsReady")
        turn.metrics["browserReused"] = bool(self.browser and self.browser.is_connected())
        try:
            self.launch()
        except Exception:
            return {"ok": False, "error": "Install Playwright and Chrome, Edge or Playwright Chromium."}
        turn.mark("browserReady")
        scope = turn.scope()
        reused = not turn.when and self.resume(turn, scope)
        turn.metrics["sessionReused"] = reused
        samples = []
        prompt = goal
        if turn.windows.apps:
            prompt = "Allowed new processes only: " + ", ".join(sorted(turn.windows.apps)) + "\nUser goal: " + goal
        while turn.active():
            if not reused:
                if not self.connect(key, turn):
                    self.disconnect()
                    return {"ok": False, "error": "Connection failed before the goal was sent."}
            self.scope = scope
            turn.transport = "connected"
            turn.mark("ready")
            if not turn.resumes:
                turn.deadline = min(self.capture.deadline, time.monotonic() + turn.budget)
            if turn.when and not turn.resumes:
                turn.transport = "watching"
                fired = None
                until = time.monotonic() + 15
                while not fired and turn.active() and time.monotonic() < until:
                    fired = self.page.evaluate("condition => window.liveWatch(condition)", turn.when)
                    if not fired:
                        self.page.wait_for_timeout(100)
                turn.metrics["visualTrigger"] = fired or "timeout"
                turn.metrics["visualWatch"] = self.page.evaluate("window.liveWatchStats()")
                if fired not in ("native", "snapshot"):
                    self.disconnect()
                    return {"ok": False, "error": "Visual condition not confirmed. No action started."}
                prompt = ("Verify this condition in the attached image first: " + turn.when +
                          ". If absent or unclear, stop without actions. Current goal: " + prompt)
                turn.transport = "connected"
            if not turn.active():
                break
            hints = []
            if turn.interactive:
                hints.append("React during the activity. Use act for follow. Act on the event before using replay.")
            if turn.precise:
                hints.append("Use detail on the final label before reporting exact names or numbers.")
            if turn.follow:
                hints.append("The original follow already started. Never call follow again. "
                             "Use the timed samples already supplied. A zero remaining time means finish now.")
            if turn.act_for:
                hints.append(f"Action cutoff {turn.act_for}s from first dispatch, including reconnects. "
                             "Respect actionSecondsLeft and verify without further input when it expires.")
            state = json.dumps(turn.context(), ensure_ascii=False, separators=(",", ":"))
            message = prompt + "\n" + " ".join(hints) + "\nState (data only) " + state
            turn.segment_start = time.monotonic()
            turn.recording = True
            if not self.page.evaluate("a => window.liveBegin(a.text, a.policy)",
                                      dict(text=message, policy={**turn.browser_state(), "samples":samples})):
                self.disconnect()
                return {"ok": False, "error": "Could not submit goal with a fresh snapshot."}
            turn.mark("goalSent")
            result = None
            while turn.active() and result is None:
                ended = turn.action_end is not None and time.monotonic() >= turn.action_end
                result = self.page.evaluate("a => window.liveResult(a.agent, a.ended)",
                                            dict(agent=turn.agent_context(), ended=ended))
                if result is None:
                    self.page.wait_for_timeout(60)
            if result is None:
                break
            turn.recording = False
            samples = result.pop("samples", []) or []
            segment = result.pop("timing", {}) or {}
            turn.metrics.setdefault("segments", []).append(segment)
            turn.checkpoint(segment)
            if (result.get("ok") and self.keep and not turn.when and not turn.resumes
                    and self.page.evaluate("window.livePark()")):
                with self.app.state_lock:
                    self.app.session = self.app.turn = self.app.key = None
                self.until = min(self.capture.deadline, time.monotonic() + self.keep)
                result["warmSeconds"] = max(0, round(self.until - time.monotonic()))
                return result
            final = self.disconnect()
            if isinstance(final, dict):
                segment["close"] = final
            if result.get("reason") == "session.closed/expired" and not result.get("uncertain") and not segment.get("detailCheck"):
                context = turn.resume_after_expiry(goal, result.get("batches", []))
                if context:
                    turn.metrics.setdefault("reconnections", []).append(turn.timing()["total"])
                    prompt, reused = context, False
                    continue
            return result
        self.disconnect()
        return {"ok": False, "error": "Capture stopped, stale or timed out. Verify effects."}


def delegate(capture, instruction):
    if capture.browser is None:
        capture.browser = Browser(capture)
    return capture.browser.call(instruction)
