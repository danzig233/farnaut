#!/usr/bin/env python3
"""FARNAUT · Control a Windows terminal and desktop from macOS or Linux."""
import argparse
import asyncio
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import ssl
import sys
import tempfile
import time
from urllib.parse import urlsplit

import requests

from farnaut_live import Watch


INPUTS = ("click", "move", "drag", "scroll", "keys", "type")
CONFIG = Path.home() / ".config" / "farnaut"


def parser_for(batch=False):
    parser = argparse.ArgumentParser(prog="farnaut", description=__doc__)
    if not batch:
        parser.add_argument("--note", help="brief public step for the optional Windows overlay (96 characters max)")
    commands = parser.add_subparsers(dest="action", required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text)

    def compression_options(p):
        p.add_argument("--quality", type=int, help="JPEG transfer quality 1..100 (images 75, video 65)")
        p.add_argument("--max-side", dest="maxSide", type=int, help="downscale longest edge in pixels on Windows")

    def area_options(p):
        compression_options(p)
        group = p.add_mutually_exclusive_group()
        group.add_argument("--monitor", type=int, default=0, help="monitor index from farnaut info")
        group.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"),
                           help="global desktop pixels inside one monitor")

    def capture_options(p):
        if not batch:
            compression_options(p)
            p.add_argument("--out", metavar="FILE", help="save an after-action JPEG, or a regional PNG")
            p.add_argument("--after", type=int, default=200, metavar="MS", help="delay before --out (default 200)")
            area = p.add_mutually_exclusive_group()
            area.add_argument("--monitor", type=int, help="monitor index for --out (default 0)")
            area.add_argument("--region", type=int, nargs=4, metavar=("X","Y","W","H"),
                              help="capture only these physical pixels with --out")
            p.add_argument("--hwnd", help="stop if this window isn't in front")
            check = p.add_mutually_exclusive_group()
            check.add_argument("--verify", metavar="NAME", help="verify a unique match appeared enabled or became enabled")
            check.add_argument("--dialog", action="store_true", help="wait for a new owned dialog and return up to four buttons")
            p.add_argument("--timeout", type=float, metavar="SECONDS", help="wait 0.1..15 seconds for --verify or --dialog (default 5)")

    if not batch:
        command("connect", "Pair once using Copy connection code in the Windows tray")
        from farnaut_live import add_commands
        watch = command("watch", "Observe locally, wait for changes or review the last few seconds")
        sub = watch.add_subparsers(dest="operation", required=True)
        start = sub.add_parser("start", help="Start local observation without a model")
        area_options(start)
        start.set_defaults(monitor=None, maxSide=960, quality=65)
        start.add_argument("--fps", type=int, help="Fixed sampling rate 1..15 (default adaptive)")
        start.add_argument("--seconds", type=int, default=300, help="Feed lifetime 1..300 seconds")
        frame = sub.add_parser("frame", help="Save the latest JPEG, optionally after a change")
        frame.add_argument("file")
        frame.add_argument("--wait-change", type=int, default=0, metavar="SECONDS")
        frame.add_argument("--since", help="Include changes since a previous frame cursor, even before this wait")
        replay = sub.add_parser("replay", help="Save up to three recent JPEGs in a new directory")
        replay.add_argument("directory")
        replay.add_argument("--seconds", type=int, default=6, help="Look back 1..6 seconds")
        detail = sub.add_parser("detail", help="Capture native pixels around a watch image point, with a fresh frame ID")
        detail.add_argument("file")
        detail.add_argument("x", type=int)
        detail.add_argument("y", type=int)
        sub.add_parser("status", help="Check capture bounds and freshness")
        sub.add_parser("stop", help="Release the feed and clear in-memory history")
        add_commands(command("live", "Delegate a scoped task to OpenAI (optional Beta)"), area_options)
        task = command("task", "Mark a Windows tray task active, inspect it, or finish after verification")
        task.add_argument("operation", choices=("start", "status", "done"))
        task.add_argument("--session", help="task ID, defaults to FARNAUT_SESSION or this controller's default task")
        shell = command("shell", "Open PowerShell, or run one quoted PowerShell command")
        shell.add_argument("script", nargs="?")
        shell.add_argument("--session", help="reuse a named PowerShell process for quoted commands, end with 'exit'")
        shell.add_argument("--cwd", help="Windows directory or path relative to the first file root")
        shell.add_argument("--timeout", type=int, default=30, help="single command timeout in seconds (1..120)")
        command("info", "Show Windows status, monitors, cursor and active window")
        command("stats", "Show aggregate capture, encoding, transport and input timings")
        p = command("context", "Compact desktop state for agent hosts before each model turn")
        p.add_argument("--session", help="emit only on change within this conversation ID")
        p = command("observe", "Inspect foreground UI controls and obtain short-lived @references")
        p.add_argument("--hwnd", help="bind text observation and its @references to a restored window without focusing it")
        p.add_argument("--find", help="case-insensitive control name substring")
        p.add_argument("--limit", type=int, default=16, help="number of controls to return (1..40)")
        p.add_argument("--session", help="track changes in this task, defaults to FARNAUT_SESSION")
        p.add_argument("--full", action="store_true", help="discard previous observation for this request")
        view = p.add_mutually_exclusive_group()
        view.add_argument("--layout", action="store_true", help="draw controls with references, no screenshot")
        view.add_argument("--web", action="store_true", help="only controls and text inside a UIA Document")
        view.add_argument("--visual", nargs="?", const="", metavar="@REF", help="overview and detail from one capture")
        view.add_argument("--ocr", action="store_true", help="read a --region using Windows OCR")
        area_options(p)
        p.set_defaults(monitor=None)
        p.add_argument("--out", type=Path, help="directory for layout and visual images")
        command("windows", "List windows with their handles and positions")
        p = command("arrange", "Place a window in a physical desktop region and check its bounds")
        p.add_argument("hwnd")
        p.add_argument("placement", choices=("left", "right", "fill"))
        p.add_argument("--region", type=int, nargs=4, required=True, metavar=("X", "Y", "W", "H"))
        for action, help_text in [("focus", "Focus one window"), ("wait", "Wait for a window to appear")]:
            p = command(action, help_text)
            p.add_argument("window", nargs="?" if action == "wait" else None,
                           help="window handle (0x...), exact process name or part of a title")
            if action == "wait":
                group = p.add_mutually_exclusive_group()
                group.add_argument("--stable", action="store_true", help="wait for stable foreground controls")
                group.add_argument("--control", help="wait for an enabled control with a matching name")
                p.add_argument("--gone", action="store_true", help="wait for the window or control to disappear")
                p.add_argument("--timeout", type=int, default=10, help="seconds to wait (1..30)")
        p = command("screenshot", "Save a JPEG or lossless PNG and return a frame ID for --from")
        p.add_argument("file", nargs="?", default="screen.jpg")
        area_options(p)
        record = command("record", "Record a Windows monitor to a local H.264 MP4 (no audio)")
        record.add_argument("seconds", type=int, help="duration in seconds (1..300)")
        record.add_argument("--out", type=Path, metavar="MP4", help="default: recording-YYYYMMDD-HHMMSS.mp4")
        record.add_argument("--keyframes", type=Path, metavar="DIR", help="save timestamped changes, add --out for MP4 too")
        stream = command("stream", "Preview a Windows monitor. Close the window or press Esc to stop.")
        stream.add_argument("--stdout", action="store_true", help="send raw MJPEG to a pipe instead of opening a window")
        for video in (record, stream):
            area_options(video)
            video.add_argument("--fps", type=int, default=None if video == record else 10,
                               help="fixed target (1..15). Default recording is adaptive, preview is 10.")
        p = command("batch", "Execute quoted input commands in order. Use 'pause 200' between steps.")
        p.add_argument("steps", nargs="+")
        capture_options(p)
    else:
        command("pause", "Wait in milliseconds").add_argument("ms", type=int)

    for name in INPUTS:
        p = command(name, {"click": "Click at X Y", "move": "Move to X Y", "drag": "Drag from X Y to X Y",
                           "scroll": "Scroll in notches, negative for down", "keys": "Press a chord such as ctrl+s",
                           "type": "Type Unicode text"}[name])
        if name == "scroll":
            p.add_argument("amount", type=int)
        if name == "click":
            p.add_argument("point", metavar="X|@REF", help="X coordinate or click reference from observe")
            p.add_argument("y", type=int, nargs="?")
            p.add_argument("--wait-close", action="store_true", help="verify @REF's window closes within 5s")
        if name in ("move", "scroll"):
            for coord in ("x", "y"):
                p.add_argument(coord, type=int, nargs="?" if name == "scroll" else None)
        if name in ("click", "drag"):
            p.add_argument("--button", choices=["left", "right", "middle"])
        if name in ("click", "drag", "scroll"):
            p.add_argument("--modifiers", help="send ctrl, shift or ctrl+shift to the target window")
        if name in ("click", "drag", "scroll", "move"):
            p.add_argument("--from", dest="frame", metavar="FRAME", help="use pixels in a recent screenshot by frame ID")
        if name in ("click", "keys"):
            p.add_argument("--count", type=int)
        if name == "drag":
            for coord in ("fromX", "fromY", "toX", "toY"):
                p.add_argument(coord, type=int)
            p.add_argument("--duration", dest="durationMs", type=int, metavar="MS")
        if name == "keys":
            p.add_argument("combo", type=lambda text: text.split("+"))
        if name == "type":
            p.add_argument("text", help="quoted text, - for stdin, or @REF followed by replacement text")
            p.add_argument("replacement", nargs="?", help="set the full field value at @REF")
            p.add_argument("--clipboard", dest="useClipboard", action="store_true", help="paste via Ctrl+V")
        capture_options(p)
    if not batch:
        for name, help_text in [("ls", "List files"), ("get", "Download a file"), ("put", "Upload a file"),
                                ("mkdir", "Create a directory"), ("mv", "Rename or move"), ("rm", "Delete a file")]:
            p = command(name, help_text)
            if name == "put":
                p.add_argument("local")
            p.add_argument("path", nargs="?" if name == "ls" else None, default=".")
            if name == "get":
                p.add_argument("local")
            if name == "mv":
                p.add_argument("to")
            if name in ("put", "mv"):
                p.add_argument("--overwrite", action="store_true")
            if name == "rm":
                p.add_argument("--recursive", action="store_true")
            p.add_argument("--root", type=int, default=0)
    return parser


def compression(opts, video=False):
    result = {}
    if opts.quality is not None:
        if not 1 <= opts.quality <= 100:
            raise ValueError("Choose JPEG quality 1..100.")
        result["quality"] = opts.quality
    if opts.maxSide is not None:
        limit = 1920 if video else 16384
        if not 64 <= opts.maxSide <= limit:
            raise ValueError(f"Choose --max-side 64..{limit}.")
        result["maxSide"] = opts.maxSide
    return result


def input_data(opts):
    data = {k: v for k, v in vars(opts).items() if k not in
            ("action", "note", "out", "after", "monitor", "hwnd", "steps", "verify", "region", "dialog", "timeout") and v is not None}
    if opts.action == "batch":
        parser = parser_for(batch=True)
        data["actions"] = []
        for step in opts.steps:
            item = parser.parse_args(shlex.split(step))
            data["actions"].append({"type": "wait" if item.action == "pause" else item.action, **input_data(item)})
    if opts.action == "click":
        point = data.pop("point")
        if point.startswith("@"):
            if opts.y is not None or opts.button or opts.modifiers or opts.count is not None or opts.frame:
                raise ValueError("click @REF does not accept coordinates, buttons, modifiers or counts")
            data["target"] = point
        elif opts.y is None or opts.wait_close:
            raise ValueError("Use click X Y or click @REF [--wait-close]")
        else:
            data["x"] = int(point)
        if data.pop("wait_close"):
            data["waitClose"] = True
    if opts.action == "type":
        if opts.replacement is not None:
            if not opts.text.startswith("@") or opts.useClipboard:
                raise ValueError("Use type @REF 'value' without --clipboard")
            data["target"] = opts.text
            data["text"] = data.pop("replacement")
        elif opts.text.startswith("@") and opts.text[1:].isdigit():
            raise ValueError("Provide replacement text after @REF. To type a literal reference, use type - with stdin.")
        if data["text"] == "-":
            data["text"] = sys.stdin.read()
    if "target" in data and not data["target"][1:].isdigit():
        raise ValueError("Use the numeric @reference returned by observe")
    if data.get("modifiers"):
        data["modifiers"] = data["modifiers"].split("+")
    if "frame" in data and (not data["frame"] or (opts.action == "scroll" and opts.y is None)):
        raise ValueError("Provide a frame ID and image coordinates.")
    if hasattr(opts, "out"):
        settings = compression(opts)
        if opts.timeout is not None and (not (opts.verify or opts.dialog) or not .1 <= opts.timeout <= 15):
            raise ValueError("Use --timeout 0.1..15 with --verify or --dialog.")
        if opts.dialog and opts.out:
            raise ValueError("Use --dialog without --out. Inspect the new window separately.")
        if opts.out:
            ext = Path(opts.out).suffix.lower()
            if ext == ".png" and opts.region and not settings:
                data["format"] = "png"
            elif ext not in (".jpg", ".jpeg"):
                raise ValueError("Use a JPEG or a regional PNG without --quality or --max-side.")
            if not 0 <= opts.after <= 5000:
                raise ValueError("Use --after 0..5000 ms.")
            data["captureAfterMs"] = opts.after
            if opts.region:
                if min(opts.region[2:]) <= 0:
                    raise ValueError("Use positive region dimensions.")
                data["region"] = dict(zip(("x","y","width","height"),opts.region))
            else:
                data["monitor"] = opts.monitor or 0
        elif settings or opts.region or opts.monitor is not None:
            raise ValueError("Capture options require --out for input actions.")
    if getattr(opts, "hwnd", None):
        data["expectedHwnd"] = opts.hwnd
    if getattr(opts, "verify", None) is not None and not opts.verify.strip():
        raise ValueError("Use --verify with a nonempty control name.")
    return data


def screen_request(opts, kind):
    params = compression(opts, video=kind == "stream")
    if kind == "capture":
        ext = Path(opts.file).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png") or (ext == ".png" and opts.quality is not None):
            raise ValueError("Use .jpg for adjustable quality or .png without --quality.")
        params["format"] = "png" if ext == ".png" else "jpg"
    if opts.region:
        x, y, w, h = opts.region
        if w < 1 or h < 1:
            raise ValueError("Region width and height must be positive.")
        return "screen/region/" + kind, {**params, "x": x, "y": y, "width": w, "height": h}
    if opts.monitor < 0:
        raise ValueError("Choose a non-negative monitor index.")
    return "screen/" + kind, {**params, "monitor": opts.monitor}


def write_private(path, text):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    os.replace(tmp.name, path)


def pair(code):
    try:
        settings = json.loads(code)
        address = urlsplit(settings["url"])
        key, fingerprint = settings["key"], settings["fingerprint"]
        if not key or not address.hostname or not address.port or address.username or address.path or address.query or address.fragment:
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise ValueError("Invalid code. Use Copy connection code in the Windows tray.") from None
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    if address.scheme == "https":
        # Check the public certificate against the locally copied fingerprint before sending the key.
        pem = ssl.get_server_certificate((address.hostname, address.port), timeout=10)
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
        if digest != str(fingerprint).lower():
            raise ValueError("Certificate mismatch. Check the host and copy a fresh connection code.")
        settings["fingerprint"] = digest
        write_private(CONFIG / (digest + ".pem"), pem)
    elif address.scheme != "http" or address.hostname not in ("127.0.0.1", "::1") or fingerprint:
        raise ValueError("Remote Windows connections require HTTPS.")
    Client(settings).request("env")
    write_private(CONFIG / "connection.json", json.dumps(settings))
    return {"ok": True, "connected": settings["url"]}


class Client:
    def __init__(self, settings=None, *, note=None):
        if note is not None and (not note.strip() or len(note) > 96 or not note.isprintable()):
            raise ValueError("--note needs one printable line of up to 96 characters.")
        self.note = note
        profile = CONFIG
        if settings is None:
            # Read an existing pairing in place. Never mix one profile's key with the other's CA.
            if not (profile / "connection.json").exists():
                profile = CONFIG.with_name("clawdos")
            try:
                settings = json.loads((profile / "connection.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                raise ValueError("Run farnaut connect first.") from None
        self.profile = profile
        self.base = settings["url"]
        self.headers = {"X-Api-Key": settings["key"]}
        self.ca = str(profile / (settings["fingerprint"] + ".pem")) if settings["fingerprint"] else None
        self.http = requests.Session()
        self.http.trust_env = False
        self.response_bytes = 0
        self.session = os.getenv("FARNAUT_SESSION", os.getenv("CLAWDOS_SESSION"))
        # Observation baselines and PowerShell sessions may change within one task.
        self.task_session = self.session or None
        if self.task_session:
            self.headers["X-Farnaut-Task"] = self._task_id(self.task_session)
        self.context_enabled = os.getenv("FARNAUT_CONTEXT", os.getenv("CLAWDOS_CONTEXT", "1")) != "0"
        self.headers["X-Farnaut-Context"] = "1" if self.context_enabled else "0"
        if profile != CONFIG:  # Allow the controller to upgrade before the Windows host.
            if self.context_enabled:
                self.headers["X-Clawdos-Context"] = "1"
            if self.task_session:
                self.headers["X-Clawdos-Task"] = self.headers["X-Farnaut-Task"]

    def _task_id(self, session):
        if session is not None and not session.strip():
            raise ValueError("Choose a nonempty task session.")
        scope = json.dumps([socket.gethostname(), str(self.profile), self.base, session])
        return hashlib.sha256(scope.encode()).hexdigest()

    def task(self, action, session=None):
        """Keep the Windows tray active across calls, including time spent reasoning."""
        key = self._task_id(self.task_session if session is None else session)
        result = self.request("agent/task", {"action": action, "session": key})
        result.setdefault("checkedInput", False)  # Older trays omit this capability.
        return result

    def _delta(self, state, session):
        # No titles, values or history on disk. Each conversation has an independent baseline.
        if not isinstance(state, str) or not state or len(state) > 84 or not state.isascii() or not state.isprintable():
            return None
        if not session:
            return state
        key = hashlib.sha256(f"{self.base}|{self.ca}|{session}".encode()).hexdigest()
        digest = hashlib.sha256(state.encode()).hexdigest()
        directory = CONFIG / "context"
        cache = directory / key
        try:
            directory.mkdir(exist_ok=True, parents=True, mode=0o700)
            if cache.exists() and time.time() - cache.stat().st_mtime < 600 and cache.read_text() == digest:
                return None
            write_private(cache, digest)
        except OSError:
            pass  # Cache problems must not change a successful action into an error.
        return state

    def before_turn(self, session=None):
        """For an agent host. Call once per assembled turn, with a per-conversation ID."""
        if not self.context_enabled:
            return None
        try:
            response = self.http.get(self.base + "/v1/agent/context", headers=self.headers, timeout=(.6, .8),
                                     verify=self.ca or True, allow_redirects=False)
            if response.status_code != 200:
                return None
            state = response.json().get("ctx")
        except (requests.RequestException, ValueError):
            return None
        return self._delta(state, session or self.session)

    def _with_context(self, result, response):
        if self.context_enabled:
            state = response.headers.get("X-Farnaut-Context") or response.headers.get("X-Clawdos-Context")
            delta = self._delta(state, self.session)
            if delta:
                result["ctx"] = delta
        return result

    def request(self, path, body=None, *, params=None, timeout=30, image=False, stream=False):
        headers = self.headers
        if self.note:
            headers = {**headers, "X-Farnaut-Note": base64.b64encode(self.note.encode()).decode("ascii")}
            self.note = None
        response = self.http.request("POST" if body is not None else "GET", self.base + "/v1/" + path,
            json=body, params=params, headers=headers, timeout=timeout, verify=self.ca or True,
            allow_redirects=False, stream=stream)
        if not stream:
            self.response_bytes += len(response.content)
        if not 200 <= response.status_code < 300:
            try:
                error = response.json()
            except ValueError:
                error = {"error": response.reason}
            if path == "input/checked" and response.status_code == 404:
                error.update(error="Update the Windows tray client for checked input. Nothing sent.", outcome="notExecuted")
            if path.startswith("input/"):
                error.setdefault("outcome", "unknown" if response.status_code >= 500 else "notExecuted")
            if path == "agent/observe" and response.status_code in (409, 504) and (
                    not body or body.get("mode") == "text"):
                error["next"] = "screenshot"
            emit(self._with_context({**error, "ok": False, "status": response.status_code}, response), sys.stderr)
            raise SystemExit(1)
        if image or stream:
            return response
        result = response.json()
        if path.startswith("input/") and result.get("ok"):
            result = {k: v for k, v in result.items() if v is not None and k != "actionId"}
        return self._with_context(result, response)

    def window(self, opts):
        deadline = time.monotonic() + getattr(opts, "timeout", 0)
        query = opts.window.strip().casefold()
        if not query:
            raise ValueError("Specify a window handle, process name or title")
        while True:
            windows = self.request("window/list")["windows"]
            if query.startswith("0x"):
                matches = [w for w in windows if w["hwnd"].casefold() == query]
            else:
                matches = [w for w in windows if query == w["processName"].casefold() or query in w["title"].casefold()]
            if getattr(opts, "gone", False):
                if not matches:
                    return {"ok": True, "gone": True}
                if time.monotonic() >= deadline:
                    raise TimeoutError("Matching window still present")
                time.sleep(.2)
                continue
            if len(matches) > 1:
                raise ValueError("Several windows match. Use a handle from farnaut windows.")
            if matches:
                if opts.action == "wait":
                    return matches[0]
                return self.request("window/focus", {"hwnd": matches[0]["hwnd"]})
            if time.monotonic() >= deadline:
                raise TimeoutError("No matching window found")
            time.sleep(.2)

    def powershell(self, script, *, timeout, cwd=None, stdin=None):
        prelude = "[Console]::InputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
        payload = {"command": "powershell", "workingDir": cwd, "timeoutMs": timeout * 1000,
                   "args": ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", prelude + script]}
        if stdin is not None:
            payload["stdin"] = stdin
        return self.request("shell/exec", payload, timeout=timeout + 5)

    def shell(self, opts):
        if opts.session is not None and (opts.script is None or opts.cwd or not opts.session):
            raise ValueError("Use shell --session NAME 'command'. Use Set-Location inside the session.")
        if opts.script is None and sys.stdin.isatty():
            from farnaut_terminal import connect_terminal
            return asyncio.run(connect_terminal(self.base, self.headers, self.ca, "powershell", opts.cwd, 10))
        if not 1 <= opts.timeout <= 120:
            raise ValueError("--timeout must be 1..120 seconds")
        script = opts.script if opts.script is not None else sys.stdin.read()
        stdin = sys.stdin.read() if opts.script is not None and not sys.stdin.isatty() else None
        if opts.session:
            if stdin:
                raise ValueError("Named sessions do not accept piped stdin.")
            result = self.request("shell/session", {"session": opts.session, "script": script,
                                  "timeoutMs": opts.timeout * 1000}, timeout=opts.timeout + 5)
        else:
            result = self.powershell(script, timeout=opts.timeout, cwd=opts.cwd, stdin=stdin)
        # PowerShell returns CRLF. Let the local text streams handle newlines once.
        sys.stdout.write(result["stdout"].replace("\r\n", "\n"))
        sys.stderr.write(result["stderr"].replace("\r\n", "\n"))
        if result.get("truncated"):
            print("Windows output truncated. Narrow the query or save the result to a file.", file=sys.stderr)
        if result["timedOut"]:
            print("Windows command timed out. Check its effects before retrying.", file=sys.stderr)
            return 124
        code = result["exitCode"]
        return code if 0 <= code <= 255 else 1

    def screenshot(self, opts, *, exclusive=False):
        path, params = screen_request(opts, "capture")
        resp = self.request(path, params=params, image=True)
        if exclusive:
            actual = [int(resp.headers["X-Desktop-"+k]) for k in ("X","Y","Width","Height")]
            if actual != opts.region:
                raise ValueError("Capture bounds changed. Refresh the watch.")
        with Path(opts.file).open("xb" if exclusive else "wb") as output:
            output.write(resp.content)
        meta = {"ok": True, "saved_to": opts.file, "bytes": len(resp.content)}
        for key, header in (("x", "Desktop-X"), ("y", "Desktop-Y"), ("width", "Image-Width"),
                            ("height", "Image-Height"), ("desktopWidth", "Desktop-Width"),
                            ("desktopHeight", "Desktop-Height")):
            if "X-" + header in resp.headers:
                meta[key] = int(resp.headers["X-" + header])
        if resp.headers.get("X-Frame-Id"):
            meta["frame"] = resp.headers["X-Frame-Id"]
        return self._with_context(meta, resp)

    def arrange(self, hwnd, placement, region):
        from farnaut_live.desktop import arrange, handles
        handle = int(handles(hwnd)[0], 16)
        def target():
            rows = self.request("window/list")["windows"]
            return next((row for row in rows if int(row["hwnd"], 16) == handle), None)

        window = target()
        if not window:
            raise ValueError("Window not found. Refresh windows.")
        try:
            expected = arrange(self, window, region, placement)
            for _ in range(8):
                current = target()
                if not current or current["pid"] != window["pid"]:
                    raise ValueError("Window changed")
                actual = current["rect"]
                if actual == expected:
                    break
                time.sleep(.06)
        except (ValueError, requests.RequestException, SystemExit):
            return {"ok":False, "outcome":"unknown", "error":"Check window bounds before retrying."}
        return {"ok":actual == expected, "outcome":"executed", "hwnd":window["hwnd"],
                "rect":actual, "expected":expected, "isActive":current["isActive"]}

    def perform(self, opts):
        action = opts.action
        if action == "task":
            return self.task(opts.operation, opts.session)
        if action == "observe":
            from farnaut_observe import observe
            result = observe(self, opts, CONFIG, write_private)
            # Keep the text path cheap and private. Let the agent choose the capture area.
            if result.get("controls") == [] and not opts.find and not opts.layout and opts.hwnd is None:
                result["next"] = "observe" if opts.web else "screenshot"
            return result
        if action == "stats":
            return self.request("agent/stats")
        if action == "wait":
            if not 1 <= opts.timeout <= 30 or sum([bool(opts.window), opts.stable, bool(opts.control)]) != 1:
                raise ValueError("Choose a window, --stable or --control NAME and --timeout 1..30")
            if opts.gone and opts.stable:
                raise ValueError("--gone needs a window or --control NAME")
            if not opts.window:
                params = {"timeoutMs": opts.timeout * 1000}
                params.update({"stable": "true"} if opts.stable else {"control": opts.control})
                if opts.gone:
                    params["gone"] = "true"
                result = self.request("agent/wait", params=params, timeout=opts.timeout + 4)
                if opts.gone and not result.get("gone"):
                    raise ValueError("Update Farnaut on Windows to wait for disappearance.")
                return result
        if action in ("info", "windows"):
            return self.request("env" if action == "info" else "window/list")
        if action in ("wait", "focus"):
            return self.window(opts)
        if action == "screenshot":
            return self.screenshot(opts)
        if action == "arrange":
            return self.arrange(opts.hwnd, opts.placement, opts.region)
        if action in (*INPUTS, "batch"):
            data = input_data(opts)
            mouse = ("move", "click", "scroll", "drag")
            checked = bool(opts.verify or opts.dialog or opts.region)
            if action in mouse or "target" in data or (checked and action != "batch"):
                capture = {k: data.pop(k) for k in ("captureAfterMs", "monitor", "quality", "maxSide", "format", "region", "expectedHwnd") if k in data}
                data = {"actions": [{"type": action, **data}], **capture}
            if opts.verify:
                data["verify"] = opts.verify
            if opts.dialog:
                data["dialog"] = True
            if opts.timeout is not None:
                data["timeoutMs"] = round(opts.timeout * 1000)
            route = "agent" if opts.verify or any("frame" in a or "target" in a for a in data.get("actions", [])) else action
            # A pre-0.5 host must never fall back to moving the user's physical cursor.
            if any(a["type"] in mouse and "target" not in a for a in data.get("actions", [])):
                route = "pointer"
            try:
                # Never retry through an older endpoint that silently ignores checks or crop bounds.
                result = (self.request("input/checked", data, timeout=45) if checked else
                          self.request("input/" + route, data))
            except (requests.RequestException, ValueError):
                return {"ok": False, "outcome": "unknown", "error": "Input response lost. Check state before retrying."}
            if opts.out and (result["ok"] or result.get("afterCapture")):
                capture = result.get("afterCapture")
                try:
                    if not capture:
                        raise ValueError()
                    Path(opts.out).write_bytes(base64.b64decode(capture.pop("data"), validate=True))
                except (OSError, KeyError, ValueError):
                    return {**result, "ok": False, "outcome": "executed",
                            "error": "Input sent. Screenshot unavailable. Inspect before retrying."}
                capture["saved_to"] = opts.out
            return result
        data = {"rootId": opts.root, "path": opts.path}
        if action == "ls":
            return self.request("fs/list", params=data)
        if action == "get":
            raw = self.request("fs/read", params=data)
            Path(opts.local).write_bytes(base64.b64decode(raw["data"], validate=True))
            return {"ok": True, "saved_to": opts.local}
        if action == "put":
            data.update(encoding="base64", data=base64.b64encode(Path(opts.local).read_bytes()).decode("ascii"),
                        overwrite=opts.overwrite)
        if action == "mv":
            data.update({"from": data.pop("path"), "to": opts.to, "overwrite": opts.overwrite})
        if action == "rm":
            data["recursive"] = opts.recursive
        return self.request("fs/" + {"put": "write", "mv": "move", "rm": "delete", "mkdir": "mkdir"}[action], data)


def emit(value, stream=None):
    print(json.dumps(value, ensure_ascii=False, separators=(",", ":")), file=stream or sys.stdout)


def local_watch(opts):
    watch = Watch()
    if opts.operation == "start":
        return watch.start(region=opts.region, monitor=opts.monitor, fps=opts.fps,
                           seconds=opts.seconds, max_side=opts.maxSide, quality=opts.quality)
    if opts.operation == "frame":
        return watch.frame(opts.file, wait_change=opts.wait_change, since=opts.since)
    if opts.operation == "detail":
        return watch.detail(opts.file, opts.x, opts.y)
    if opts.operation == "replay":
        return watch.replay(opts.directory, seconds=opts.seconds)
    return watch.status() if opts.operation == "status" else watch.stop()


def cli():
    try:
        opts = parser_for().parse_args()
        if opts.action == "watch":
            result = local_watch(opts)
            emit(result)
            return int(result.get("ok") is False)
        if opts.action == "live":
            from farnaut_live import run
            result = run(opts)
            emit(result)
            return int(result.get("ok") is False)
        if opts.action == "connect":
            result = pair(getpass.getpass("Paste the private connection code from the Windows tray: ").strip())
            emit(result)
            return int(result.get("ok") is False)
        client = Client(note=opts.note)
        if opts.action == "context":
            state = client.before_turn(opts.session)
            if state:
                emit({"ctx": state})
            return 0
        elif opts.action == "shell":
            return client.shell(opts)
        elif opts.action in ("record", "stream"):
            from farnaut_video import video
            result = video(client, opts)
            if result is None:  # Binary stdout or a preview window
                return 0
        else:
            result = client.perform(opts)
        emit(result)
        return int(result.get("ok") is False)
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        emit({"ok": False, "error": str(error)}, sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(cli())
