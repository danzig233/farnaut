"""Short-lived, per-conversation capture worker. Local watch and delegated goals own separate histories."""
import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sys
from threading import Condition, Event, Lock, Thread
import select
import socket
import time

from farnaut import Client, write_private
from farnaut_video import frames
from .actions import Action
from .history import History
from .desktop import permissions
from .turn import Turn, commands, validate_duration


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Advisory locks are released even when the controller host exits unexpectedly.
    with path.with_suffix(".lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError(f"Feed already running. Use {path.parent.name} status or stop.") from None
        try:
            yield
        finally:
            path.unlink(missing_ok=True)


def paired():
    client = Client()
    for header in ("X-Farnaut-Task", "X-Clawdos-Task"):
        client.headers.pop(header, None)
    return client


class Capture:
    def __init__(self, options):
        self.settings = options
        self.condition = Condition()
        self.done = Event()
        self.busy = Lock()
        self.turn = None
        self.browser = None
        self.frame = None
        self.history = History() if options.get("local") else None
        self.feed_id = secrets.token_hex(8)
        self.number = self.changes = 0
        self.adaptive = False
        self.last = 0
        self.region = self.size = None
        self.action = None
        self.deadline = 0

    def stop(self):
        with self.condition:
            self.done.set()
            if self.history:
                self.history.clear()
            self.condition.notify_all()

    def close(self):
        self.stop()
        if self.busy.acquire(timeout=7):
            self.busy.release()
        if self.browser:
            self.browser.close()
        if self.action:
            self.action.client.http.close()

    def fresh(self):
        return (not self.done.is_set() and time.monotonic() - self.last < 1.5
                and (not self.deadline or time.monotonic() < self.deadline))

    def start(self):
        if self.settings.get("keep_alive") or self.settings.get("instant"):
            from .delegate import Browser
            self.browser = Browser(self)
        targets = self.settings["targets"]
        if targets:
            self.action = Action(paired(), *targets[0], *targets[1:])
        reader = paired()
        Thread(target=self.capture, args=(reader,), daemon=True).start()
        with self.condition:
            self.condition.wait_for(lambda: self.frame or self.done.is_set(), timeout=11)
            if not self.fresh():
                raise ValueError("No fresh Windows frame. Check pairing, video availability and desktop bounds.")
            self.deadline = time.monotonic() + self.settings["seconds"]

    def capture(self, client):
        params = {**self.settings["params"], "seconds": self.settings["seconds"]}
        try:
            with client.http, client.request(self.settings["route"], params=params, stream=True,
                                             timeout=(5, 5)) as response:
                self.adaptive = response.headers.get("X-Frame-Timebase") == "1000"
                self.region = [int(response.headers["X-Desktop-" + k]) for k in ("X", "Y", "Width", "Height")]
                if "x" in params and self.region != [params[k] for k in ("x", "y", "width", "height")]:
                    return
                self.size = [int(response.headers["X-Image-" + k]) for k in ("Width", "Height")]
                for _, jpeg in frames(response):
                    with self.condition:
                        if self.done.is_set():
                            return
                        self.number += 1
                        if self.frame != jpeg:
                            self.changes += 1
                        self.frame = jpeg
                        self.last = time.monotonic()
                        if self.history:
                            self.history.add(self.last, jpeg)
                        self.condition.notify_all()
        finally:
            self.stop()

    def stream(self):
        sent = 0
        while self.fresh():
            with self.condition:
                self.condition.wait_for(lambda: self.number != sent or self.done.is_set(), timeout=1.5)
                if not self.fresh():
                    return
                sent, jpeg = self.number, self.frame
                if self.turn and self.turn.recording:
                    self.turn.history.add(self.last, jpeg)
            yield jpeg

    def replay(self, seconds):
        with self.condition:
            if not self.history or not self.fresh() or type(seconds) is not int or not 1 <= seconds <= 6:
                raise ValueError("Start a local watch and choose 1..6 seconds.")
            return {"ok":True, "frames":self.history.sample(time.monotonic(), seconds),
                    "region":self.region, "size":self.size}

    def get_frame(self, wait, since=None):
        with self.condition:
            before = self.changes
            if since is not None:
                if not isinstance(since, str) or not since.startswith(self.feed_id + "."):
                    raise ValueError("Use a cursor from this watch.")
                before = int(since.split(".", 1)[1])
                if not 1 <= before <= self.changes:
                    raise ValueError("Invalid watch cursor.")
            if wait:
                self.condition.wait_for(lambda: self.changes != before or self.done.is_set(), timeout=wait)
            if not self.fresh():
                return {"ok": False, "error": "Capture stopped or stale."}
            cursor = f"{self.feed_id}.{self.changes}"
            if (wait or since is not None) and before == self.changes:
                return {"ok": True, "changed": False, "cursor":cursor}
            frame, version = self.frame, self.number
        return {"ok": True, "jpeg": base64.b64encode(frame).decode(), "number": version, "cursor":cursor,
                "region": self.region, "size": self.size, **({"changed": True} if wait or since is not None else {})}

    def status(self):
        with self.condition:
            state = "stopping" if self.done.is_set() else "busy" if self.busy.locked() else "running"
            pending = self.turn.pending() if self.turn else {}
            if self.browser and self.settings.get("instant"):
                pending["instant"] = self.browser.instant_state
            if (self.browser and not self.busy.locked() and not self.browser.prepared
                    and self.browser.until > time.monotonic()):
                pending.update(transport="parked", warmSeconds=round(self.browser.until-time.monotonic(), 1))
            if self.turn and self.busy.locked():
                pending.update(transport=self.turn.transport, resumes=self.turn.resumes, timing=self.turn.timing())
            if self.turn and self.turn.result and not self.turn.result.get("ok"):
                pending["lastInterruption"] = self.turn.result.get("error", "Live interrupted. Verify effects.")
        return {"ok": True, "state": state, **pending, "region": self.region, "size": self.size,
                "adaptive": self.adaptive, "frames": self.number, "changes": self.changes, "fresh": self.fresh(),
                "remainingSeconds": max(0, round(self.deadline - time.monotonic())),
                "canDelegate": self.settings["shareable"], "targets": len(self.action.targets) if self.action else 0}

    def execute(self, instruction, handoff=False, shell=None, allow=(), hwnd=None, apps=(), when=None, shell_input=None, budget=60, act_for=None):
        validate_duration(act_for, budget)
        if act_for and handoff:
            raise ValueError("Timed actions cannot be handed off to a different executor.")
        if type(budget) is not int or not 1 <= budget <= 180:
            raise ValueError("Invalid task budget")
        allow = permissions(allow, hwnd, apps, when)
        fixed, inputs = commands(shell or {}), commands(shell_input or {})
        combined = commands([*fixed.items(), *inputs.items()])
        if not self.settings["shareable"]:
            return {"ok": False, "error": "Start with an explicit --region or --monitor before sharing with OpenAI."}
        if not self.busy.acquire(blocking=False):
            return {"ok": False, "error": "A Live instruction is already running."}
        if self.settings.get("one_goal") and self.turn is not None:
            self.busy.release()
            return {"ok":False, "error":"Dedicated capture already used."}
        if not self.fresh() or time.monotonic() >= self.deadline:
            self.busy.release()
            return {"ok": False, "state":"interrupted", "error": "Capture expired or stale."}
        self.turn = Turn(self, handoff, combined, paired, allow, hwnd, apps, when, tuple(inputs), budget, act_for)
        return self.turn.start(instruction)

    def reply(self, request_id, text, declined=False):
        if not self.turn:
            return {"ok": False, "error": "No active Live goal."}
        return self.turn.reply(request_id, text, declined)


class Control(BaseHTTPRequestHandler):
    def watch_disconnect(self, finished):
        # Stop dispatch if the requesting agent dies while the model is still working.
        while not finished.wait(.2):
            try:
                readable, _, _ = select.select([self.connection], [], [], 0)
                if not readable or self.connection.recv(1, socket.MSG_PEEK):
                    continue
            except (OSError, ValueError):
                pass
            if not finished.is_set():
                self.server.capture.stop()
            return

    def do_POST(self):
        self.connection.settimeout(5)
        app, capture = self.server, self.server.capture
        if (self.headers.get("Host") != f"127.0.0.1:{app.server_port}" or "Origin" in self.headers
                or not secrets.compare_digest(self.headers.get("X-Live-Control", ""), app.token)):
            return self.send_error(403)
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 32768:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            if self.path == "/status":
                result = capture.status()
            elif self.path == "/frame" and type(data["wait"]) is int and 0 <= data["wait"] <= 60:
                result = capture.get_frame(data["wait"], data.get("since"))
            elif self.path == "/replay":
                result = capture.replay(data["seconds"])
            elif self.path == "/stop":
                result = {"ok": True, "state": "stopping"}
            elif self.path == "/progress" and isinstance(data["request_id"], str):
                turn = capture.turn
                result = (turn.progress(data["request_id"], data["phase"]) if turn else
                          {"ok": False, "error": "No active Live goal."})
            elif self.path in ("/do", "/reply"):
                if self.path == "/do":
                    if not all(isinstance(data.get(k, {}), dict) for k in ("shell", "shell_input")):
                        raise ValueError()
                    shell = commands(data.get("shell", {}))
                    if (not isinstance(data["instruction"], str) or not 0 < len(data["instruction"]) <= 300
                            or not data["instruction"].strip() or type(data.get("handoff", False)) is not bool):
                        raise ValueError()
                elif (not isinstance(data["text"], str) or not 0 < len(data["text"]) <= 600
                      or not data["text"].strip() or type(data["declined"]) is not bool
                      or not isinstance(data["request_id"], str)):
                    raise ValueError()
                finished = Event()
                Thread(target=self.watch_disconnect, args=(finished,), daemon=True).start()
                try:
                    if self.path == "/do":
                        result = capture.execute(data["instruction"], data.get("handoff", False), shell,
                                                 data.get("allow", []), data.get("hwnd"), data.get("apps", []),
                                                 data.get("when"), data.get("shell_input"), data.get("budget",60),
                                                 data.get("act_for"))
                    else:
                        result = capture.reply(data["request_id"], data["text"], data["declined"])
                finally:
                    finished.set()
            else:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            return self.send_error(400)
        if self.path == "/stop" or (capture.settings.get("one_goal")
                and self.path in ("/do", "/reply") and result.get("state") in ("finished","interrupted")):
            capture.stop()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


def main():
    options = json.load(sys.stdin)
    path = Path(options["path"])
    capture = Capture(options)
    with exclusive(path), ThreadingHTTPServer(("127.0.0.1", 0), Control) as app:
        app.capture = capture
        app.token = secrets.token_urlsafe()
        app.timeout = .1
        try:
            capture.start()
            write_private(path, json.dumps({"port": app.server_port, "token": app.token,
                                            "one_goal": options.get("one_goal", False)}))
            print(json.dumps(capture.status()), flush=True)
            while not capture.done.is_set() and time.monotonic() < capture.deadline:
                app.handle_request()
        finally:
            capture.close()


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), flush=True)
    except (Exception, SystemExit):
        print(json.dumps({"ok": False, "error": "Check Farnaut pairing and authorized targets."}), flush=True)
