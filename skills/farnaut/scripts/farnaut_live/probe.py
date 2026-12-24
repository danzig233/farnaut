"""Shared WebRTC session bridge for Live and the development harness."""
from getpass import getpass
from contextlib import closing
import sys
from threading import Lock
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import time
import os
from pathlib import Path

import requests

from .actions import Action, live_session


def vault():
    # Explicit native backends only. Never fall back to plaintext files.
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring()
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    else:
        from keyring.backends.SecretService import Keyring
    return Keyring()


def api_key(save=False):
    if not save and os.getenv("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    store = vault()
    account = ("Farnaut.Live", "openai")
    if save:
        if not sys.stdin.isatty():
            raise ValueError("Run --save-key in an interactive terminal.")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            value = getpass("New OpenAI project key (hidden): ").strip()
        if not value or not value.isascii() or not value.isprintable() or " " in value:
            raise ValueError("Invalid key format.")
        store.set_password(*account, value)
        return
    return store.get_password(*account)


def desktop_frames(region, client=None):
    from farnaut import Client
    from farnaut_video import frames
    client = client or Client()
    # Streaming observations alone must not start an agent task.
    for header in ("X-Farnaut-Task", "X-Clawdos-Task"):
        client.headers.pop(header, None)
    params = dict(zip(("x", "y", "width", "height"), region))
    params.update(fps=4, maxSide=960, quality=65, seconds=65)
    with client.http, client.request("screen/region/stream", params=params,
                                     timeout=(5, 5), stream=True) as response:
        bounds = [int(response.headers["X-Desktop-" + dim]) for dim in ("X", "Y", "Width", "Height")]
        if bounds != list(region):
            raise ValueError("Unexpected capture region")
        for _, jpeg in frames(response):
            yield jpeg


def negotiate(sdp, key, session, *, instant=False, dcid=None):
    transport = {"type":"webrtc", "sdp":sdp}
    if dcid is not None:
        transport["dcid"] = dcid
    result = requests.post("https://api.openai.com/v1/live/" + ("connections" if instant else "sessions"),
        headers={"Authorization": f"Bearer {key}"},
        json={"session":session, "transport":transport},
        timeout=(5, 15), allow_redirects=False)
    if result.status_code not in (200, 201):
        raise ValueError(f"OpenAI HTTP {result.status_code}")
    return result.json()


def exchange(sdp, key, button=None, *, handoff=None, shell=(), allow=(), inputs=(), when=None):
    session = live_session(button, handoff=handoff, shell=shell, allow=allow, inputs=inputs, when=when)
    return negotiate(sdp, key, session)["transport"]["sdp"]


def ticket(sdp, key, dcid):
    # No goal, tool, screen or user-provided name enters the preflight request.
    session = {"model":"gpt-live-1.2", "instructions":"Stay silent. Do not delegate.",
               "delegation":{"type":"responses", "responses":{
                   "model":"gpt-6-luna", "parallel_tool_calls":False, "tool_choice":"none",
                   "reasoning":{"effort":"none"}, "text":{"verbosity":"low"}}}}
    data = negotiate(sdp, key, session, instant=True, dcid=dcid)
    answer = data["transport"]["sdp"]
    if not isinstance(answer, str) or not answer.startswith("v=0"):
        raise ValueError("Invalid ticket")
    return answer, int(data["expires_at"])


class Probe(BaseHTTPRequestHandler):
    def reply(self, status, data, mime="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), display-capture=()")
        self.end_headers()
        self.wfile.write(data.encode())

    def do_GET(self):
        if self.server.bridge and self.headers.get("X-Live-Bridge") != self.server.bridge:
            return self.reply(403, "Private session")
        if self.headers.get("Host") != self.server.host or self.path not in ("/", "/controller.js"):
            return self.reply(404, "Not found")
        if self.path == "/controller.js":
            script = Path(__file__).with_name("controller.js").read_text(encoding="utf8")
            return self.reply(200, script, "text/javascript")
        page = Path(__file__).with_name("probe.html").read_text(encoding="utf8")
        page = page.replace("{{live}}", json.dumps(bool(self.server.key or self.server.bridge)))
        action = self.server.action
        config = {} if self.server.bridge else None
        if action:
            config = {name: {"hwnd": t.hwnd, "button": t.button, "expected": t.expected}
                      for name, t in action.targets.items()}
        page = page.replace("{{actions}}", json.dumps(config).replace("<", r"\u003c"))
        self.reply(200, page.replace("{{region}}", json.dumps(self.server.region)), "text/html")

    def stream(self):
        if not self.server.feed_lock.acquire(blocking=False):
            return self.reply(409, "Region already in use")
        started = False
        try:
            with closing(self.server.feed() if self.server.feed else desktop_frames(self.server.region)) as feed:
                for jpeg in feed:
                    if not started:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        started = True
                    self.wfile.write(len(jpeg).to_bytes(4, "big") + jpeg)
        except (OSError, EOFError, KeyError, ValueError, SystemExit, requests.RequestException):
            if not started:
                self.reply(502, "Farnaut region unavailable")
        finally:
            self.server.feed_lock.release()

    def controller(self):
        app = self.server
        token = self.headers.get("X-Live-Session")
        # Closing a Windows socket with an unread POST body can reset the
        # connection before the client receives a rejection. Bound the read,
        # then authenticate before parsing or dispatching any action.
        raw = None
        if self.headers.get("Content-Type") == "application/json":
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if 0 < n <= 4096:
                    self.connection.settimeout(5)
                    raw = self.rfile.read(n)
            except (ValueError, OSError):
                return self.reply(400, "Invalid request")

        def active():
            return (app.active() and token and token == app.session and time.monotonic() < app.expiry
                    and self.headers.get("X-Live-Revision", "0") == str(app.revision))

        with app.state_lock:
            turn = app.turn
            if not token or token != app.session:
                return self.reply(403, "Inactive session")
            if self.path == "/disconnect":
                app.session = None
                return self.reply(204, "")
            if not active():
                return self.reply(403, "Inactive session")
            if self.path == "/cancel":
                app.revision += 1
                return self.reply(200, json.dumps({"revision": app.revision}), "application/json")
        if raw is None:
            return self.reply(400, "Expected JSON")
        try:
            call = json.loads(raw)
            if self.path in ("/assist", "/shell", "/input", "/window", "/detail", "/replay"):
                handle = {"/assist": "submit", "/shell": "run_shell", "/input": "run_input",
                          "/window":"run_window","/detail":"detail","/replay":"replay"}[self.path]
                if not turn or not active():
                    return self.reply(403, "Inactive session")
                result = getattr(turn, handle)(call, active)
                if self.path in ("/input", "/window", "/shell"):
                    result = {**result, "ctx": turn.context()}
                try:
                    return self.reply(200, json.dumps(result), "application/json")
                except OSError:
                    # The browser may already have closed during a long handoff.
                    return
            if not isinstance(call, dict) or set(call) not in ({"call_id", "operation"}, {"call_id", "steps"}):
                raise ValueError
            steps = call.get("steps", call.get("operation"))
            if ("steps" in call) != isinstance(steps, list):
                raise ValueError
        except ValueError:
            return self.reply(400, "Invalid call")

        stream = self.headers.get("Accept") == "application/x-ndjson"
        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        connected = True

        def emit(item):
            nonlocal connected
            if stream and connected:
                try:
                    self.wfile.write((json.dumps(item) + "\n").encode())
                except OSError:
                    connected = False

        options = {}
        if turn and turn.act_for:
            options["before_click"] = lambda: turn.action_allowed(start=True)
        result = app.action.run(call["call_id"], steps, lambda: connected and active(),
                                lambda step: emit({"step": step}), **options)
        if result.get("status") == "action_deadline":
            result = {**result, "reason":"action_deadline"}
        if stream:
            emit({"result": result})
        else:
            self.reply(200, json.dumps(result), "application/json")

    def do_POST(self):
        if self.server.bridge and (self.headers.get("X-Live-Bridge") != self.server.bridge or not self.server.active()):
            return self.reply(403, "Inactive session")
        if (self.headers.get("Host") != self.server.host
                or self.headers.get("Origin") != "http://" + self.server.host):
            return self.reply(403, "Invalid origin")
        if self.path == "/region" and self.server.region:
            return self.stream()
        if self.path in ("/assist", "/shell", "/input", "/window", "/detail", "/replay") and self.server.turn:
            return self.controller()
        if self.path in ("/disconnect", "/cancel") and (self.server.action or self.server.turn):
            return self.controller()
        if self.path == "/tool" and self.server.action:
            if self.server.turn and self.server.turn.desktop_reserved():
                return self.reply(409, "Waiting for controller")
            return self.controller()
        if (not self.server.key or self.path != "/session"
                or self.headers.get("Content-Type") != "application/sdp"):
            return self.reply(403, "Session disabled")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError
            sdp = self.rfile.read(length).decode()
            if not sdp.startswith("v=0") or not all(part in sdp for part in ("m=video", "m=audio", "H264/")):
                raise ValueError
        except ValueError:
            return self.reply(400, "Expected an audio and H.264 video offer")
        try:
            if self.server.action or self.server.bridge:
                names = ({name: t.button for name, t in self.server.action.targets.items()}
                         if self.server.action else {})
                handoff = self.server.turn.handoff if self.server.turn else None
                shell = self.server.turn.shell if self.server.turn else ()
                if self.server.turn:
                    self.server.turn.mark("offerReady")
                answer = exchange(sdp, self.server.key, names, handoff=handoff, shell=shell,
                                  allow=self.server.turn.allow if self.server.turn else (),
                                  inputs=self.server.turn.stdin if self.server.turn else (),
                                  when=self.server.turn.when if self.server.turn and not self.server.turn.resumes else None)
            else:
                answer = exchange(sdp, self.server.key)
        except (requests.RequestException, KeyError, TypeError, ValueError) as error:
            reason = str(error) if str(error).startswith("OpenAI HTTP ") else "Session exchange failed"
            return self.reply(502, reason)
        if self.server.action or self.server.bridge:
            if self.server.turn:
                self.server.turn.mark("answerReady")
            token = secrets.token_urlsafe()
            with self.server.state_lock:
                self.server.revision = 0
                self.server.expiry = (self.server.turn.capture.deadline if self.server.turn
                                      else time.monotonic() + 75)
                self.server.session = token
            return self.reply(200, json.dumps({"answer": answer, "token": token}), "application/json")
        self.reply(200, answer, "application/sdp")


def server(key=None, region=None, action=None, *, feed=None, turn=None, active=lambda: True):
    http = ThreadingHTTPServer(("127.0.0.1", 0), Probe)
    http.host = f"127.0.0.1:{http.server_port}"
    http.key = key
    http.feed = feed
    http.turn = turn
    http.active = active
    http.bridge = secrets.token_urlsafe() if feed else None
    http.action = action
    http.state_lock = Lock()
    http.revision = 0
    http.session = None
    http.expiry = 0
    http.region = region
    http.feed_lock = Lock()
    return http
