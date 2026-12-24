"""Controller-side Live SDK. A session is shared by CLI invocations on this machine."""
import argparse
import base64
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
from queue import Queue, Empty
import subprocess
import sys
from threading import Thread
import time

import requests

from .desktop import CAPABILITIES


def require_live():
    """Fail before opening a feed, contacting a provider or prompting for a key."""
    if find_spec("playwright") is None or (not os.getenv("OPENAI_API_KEY") and find_spec("keyring") is None):
        raise ValueError("Live (Beta) needs the farnaut[live] extra. For an existing pipx install, run "
                         "pipx inject farnaut 'playwright>=1.50,<2' 'keyring>=25,<26'. "
                         "Use farnaut watch for local observation.")


def add_commands(parser, area_options):
    cmds = parser.add_subparsers(dest="operation", required=True)
    cmds.add_parser("setup", help="Configure OpenAI privately on this controller for do and start --instant")
    start = cmds.add_parser("start", help="Start local capture. Optional --instant prepares an OpenAI ticket.")
    area_options(start)
    start.set_defaults(monitor=None, maxSide=960, quality=65)
    start.add_argument("--instant", action="store_true",
                       help="Pre-negotiate with OpenAI in the background. No screen or goals sent before do.")
    start.add_argument("--keep-alive", type=int, default=0, metavar="SECONDS",
                       help="Prewarm locally and retain same-scope model context between goals for 1..30s. Idle time can be billed.")
    start.add_argument("--fps", type=int, help="Fixed sampling rate 1..15 (default adaptive)")
    start.add_argument("--seconds", type=int, default=300, help="Session limit in seconds (1..300)")
    start.add_argument("--action", dest="targets", nargs=3, action="append", default=[],
                       metavar=("HWND", "BUTTON", "MARKER"), help="Allow one click per target. Repeat for more.")
    cmds.add_parser("status", help="Show capture and model status")
    frame = cmds.add_parser("frame", help="Save the latest JPEG locally, optionally waiting for a change")
    frame.add_argument("file")
    frame.add_argument("--wait-change", type=int, default=0, metavar="SECONDS")
    task = cmds.add_parser("do", help="Delegate a complete goal to Live (billed)",
                           description="Shares the selected view, goal, tool results and replies with OpenAI. "
                                       "Charges apply, including up to three automatic reconnections on expiry. "
                                       "If state is needs_help, use live reply with the request ID.")
    task.add_argument("instruction")
    view = task.add_mutually_exclusive_group()
    view.add_argument("--monitor", type=int, help="Share this monitor for one goal")
    view.add_argument("--region", type=int, nargs=4, metavar=("X","Y","W","H"),
                      help="Share a region for one goal. Omit both view options to use an existing feed.")
    task.add_argument("--budget", type=int, help="Active seconds 1..180, default 60 or --act-for + 30 if larger (up to 180)")
    task.add_argument("--act-for", type=int, metavar="SECONDS",
                      help="Stop dispatching actions 1..180s after the first action. Leave budget for verification.")
    task.add_argument("--allow", nargs="+", choices=CAPABILITIES, default=[],
                      help="Let Live choose actions for this goal. Bind them to --hwnd or --app.")
    task.add_argument("--hwnd", action="append", help="Authorize this handle. Repeat with --allow windows.")
    task.add_argument("--app", action="append", default=[], help="Allow newly opened windows of this process during the goal. Requires --allow windows.")
    task.add_argument("--when", help="Watch for this visible condition before acting, up to 15s")
    task.add_argument("--shell-input", nargs=2, action="append", default=[], metavar=("NAME", "POWERSHELL"),
                      help="Offer a fixed script that accepts one line of model data on standard input.")
    task.add_argument("--handoff", action="store_true", help="Let Live request desktop help from the calling agent")
    task.add_argument("--shell", nargs=2, action="append", default=[], metavar=("NAME", "POWERSHELL"),
                      help="Offer one fixed command by name, once per goal. Its output is shared with OpenAI.")
    progress = cmds.add_parser("progress", help="Acknowledge help. Sharing may continue to capture expiry.")
    progress.add_argument("request_id")
    progress.add_argument("phase", choices=("thinking", "executing"))
    reply = cmds.add_parser("reply", help="Answer a pending request. May open a new billed connection after expiry.")
    reply.add_argument("request_id")
    reply.add_argument("text", help="Brief evidence, advice or reason for declining (up to 600 characters)")
    reply.add_argument("--decline", action="store_true", help="Refuse the request without performing it")
    cmds.add_parser("stop", help="End capture and cancel outstanding work")


def run(opts):
    if opts.operation == "setup":
        return Live.setup()
    live = Live()
    if opts.operation == "start":
        return live.start(region=opts.region, monitor=opts.monitor, targets=opts.targets, fps=opts.fps,
                          seconds=opts.seconds, max_side=opts.maxSide, quality=opts.quality,
                          keep_alive=opts.keep_alive, instant=opts.instant)
    if opts.operation == "do":
        return live.do(opts.instruction, handoff=opts.handoff, shell=opts.shell, allow=opts.allow, hwnd=opts.hwnd,
                       apps=opts.app, when=opts.when, shell_input=opts.shell_input,
                       monitor=opts.monitor, region=opts.region, budget=opts.budget, act_for=opts.act_for)
    if opts.operation == "progress":
        return live.progress(opts.request_id, opts.phase)
    if opts.operation == "reply":
        return live.reply(opts.request_id, opts.text, decline=opts.decline)
    if opts.operation == "frame":
        return live.frame(opts.file, wait_change=opts.wait_change)
    return live.status() if opts.operation == "status" else live.stop()


class _Feed:
    namespace = "live"
    def __init__(self, session=None):
        from farnaut import CONFIG
        if session is None:
            session = os.getenv("FARNAUT_SESSION") or os.getenv("CLAWDOS_SESSION") or "default"
        name = hashlib.sha256(session.encode()).hexdigest()
        self.path = CONFIG / self.namespace / (name + ".json")

    def _call(self, method, timeout=4, **payload):
        try:
            endpoint = json.loads(self.path.read_text(encoding="utf8"))
            url = f"http://127.0.0.1:{int(endpoint['port'])}/{method}"
            with requests.Session() as http:
                http.trust_env = False
                response = http.post(url, headers={"X-Live-Control": endpoint["token"]},
                                     json=payload, timeout=(1, timeout), allow_redirects=False)
                if response.status_code != 200:
                    raise ValueError("Live session refused this request.")
                result = response.json()
            if (endpoint.get("one_goal") and method in ("do","reply")
                    and result.get("state") in ("finished","interrupted")):
                # Let the worker release its profile lock before the next goal.
                deadline = time.monotonic()+8
                while time.monotonic() < deadline:
                    try:
                        if json.loads(self.path.read_text(encoding="utf8")) != endpoint:
                            break
                    except FileNotFoundError:
                        break
                    time.sleep(.08)
                else:
                    result["cleanupPending"] = True
            return result
        except (FileNotFoundError, requests.ConnectionError):
            if method in ("status", "stop"):
                return {"ok": True, "state": "stopped"}
            raise ValueError(f"Feed unavailable. Check {self.namespace} status and verify any prior action.") from None
        except requests.RequestException:
            raise ValueError("Lost Live response. Check the target before retrying.") from None

    def _start(self, *, region=None, monitor=None, targets=(), fps=None, seconds=300, max_side=960,
              quality=65, keep_alive=0, instant=False, _one_goal=False):
        from farnaut import screen_request
        if region is not None and monitor is not None:
            raise ValueError("Choose a monitor or a region.")
        if monitor is not None and (type(monitor) is not int or monitor < 0):
            raise ValueError("Use a nonnegative monitor index.")
        if region is not None and (len(region) != 4 or any(type(i) != int for i in region)
                                   or min(region[2:]) < 1):
            raise ValueError("Use four physical pixel coordinates X Y W H.")
        if (fps is not None and not 1 <= fps <= 15) or not 1 <= seconds <= 300:
            raise ValueError("Choose 1..15 FPS and 1..300 seconds.")
        if type(keep_alive) is not int or not 0 <= keep_alive <= 30:
            raise ValueError("Choose --keep-alive between 0 and 30 seconds.")
        if type(instant) is not bool:
            raise ValueError("instant must be a boolean.")
        if (targets or keep_alive or instant) and monitor is None and region is None:
            raise ValueError("Select --region or --monitor explicitly for Live actions.")
        if instant or keep_alive:
            require_live()
        route, params = screen_request(argparse.Namespace(region=region, monitor=monitor or 0,
                                       quality=quality, maxSide=max_side), "stream")
        if fps is not None:
            params["fps"] = fps
        options = dict(local=self.namespace == "watch", path=str(self.path), route=route, params=params, instant=instant, one_goal=_one_goal,
                       seconds=seconds, keep_alive=keep_alive, targets=list(targets), shareable=self.namespace == "live" and (monitor is not None or region is not None))
        raw = json.dumps(options).encode()
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[1]),
                                                         env.get("PYTHONPATH"))))
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-m", "farnaut_live"], env=env, **flags,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        ready = Queue()
        Thread(target=lambda: ready.put(proc.stdout.readline()), daemon=True).start()
        try:
            with proc.stdin:
                proc.stdin.write(raw)
            result = json.loads(ready.get(timeout=22))
            proc.stdout.close()
            if not result.get("ok"):
                proc.wait(timeout=3)
            else:
                # Reap the worker when the caller is a long-running Python host.
                Thread(target=proc.wait, daemon=True).start()
            return result
        except (Empty, ValueError, OSError, subprocess.TimeoutExpired):
            proc.kill()
            proc.wait()
            raise ValueError("Live failed to start. Check pairing, dependencies and the capture area.") from None

    def status(self):
        return self._call("status")

    def frame(self, file, *, wait_change=0, since=None):
        out = Path(file)
        if out.suffix.lower() not in (".jpg", ".jpeg") or not 0 <= wait_change <= 60:
            raise ValueError("Use a new .jpg file and a wait of 0..60 seconds.")
        result = self._call("frame", timeout=wait_change + 5, wait=wait_change, since=since)
        if "jpeg" in result:
            data = base64.b64decode(result.pop("jpeg"), validate=True)
            with out.open("xb") as stream:
                stream.write(data)
            result["saved_to"] = str(out.resolve())
        return result

    def stop(self):
        result = self._call("stop", timeout=12)
        if result.get("state") == "stopping":
            deadline = time.monotonic() + 8
            while self.path.exists() and time.monotonic() < deadline:
                time.sleep(.08)
            if not self.path.exists():
                return {"ok": True, "state": "stopped"}
        return result


class Watch(_Feed):
    """A local feed. No delegation, browser, credentials or action grants."""
    namespace = "watch"

    def start(self, *, region=None, monitor=None, fps=None, seconds=300, max_side=960, quality=65):
        return self._start(region=region, monitor=monitor, fps=fps, seconds=seconds,
                           max_side=max_side, quality=quality)

    def replay(self, directory, *, seconds=6):
        if type(seconds) is not int or not 1 <= seconds <= 6:
            raise ValueError("Choose 1..6 seconds of history.")
        result = self._call("replay", seconds=seconds)
        frames = result.get("frames", [])
        if frames:
            folder = Path(directory)
            folder.mkdir(mode=0o700)
            for i, item in enumerate(frames, 1):
                path = folder / f"{i}-{item['agoMs']}ms-ago.jpg"
                with path.open("xb") as out:
                    out.write(base64.b64decode(item.pop("jpeg"), validate=True))
                item["saved_to"] = str(path.resolve())
        return result

    def detail(self, file, x, y):
        from farnaut import Client
        from .desktop import detail_bounds
        view = self.status()
        if not view.get("fresh"):
            raise ValueError("Start a fresh watch first.")
        bounds = detail_bounds(x, y, view["size"], view["region"])
        client = Client()
        with client.http:
            return client.screenshot(argparse.Namespace(file=str(file), region=bounds,
                                     maxSide=None, quality=None), exclusive=True)


class Live(_Feed):
    start = _Feed._start

    @staticmethod
    def setup():
        require_live()
        from .probe import api_key
        if os.environ.get("OPENAI_API_KEY"):
            return {"ok": True, "source": "OPENAI_API_KEY"}
        try:
            api_key(save=True)
        except Exception:
            raise ValueError("Run farnaut live setup interactively with an unlocked OS keyring, or set "
                             "OPENAI_API_KEY privately before launching the controller. WSL uses Linux Secret Service.") from None
        return {"ok": True, "source": "OS keyring"}

    def do(self, instruction, *, handoff=False, shell=(), allow=(), hwnd=None, apps=(), when=None,
           shell_input=(), on_request=None, region=None, monitor=None, budget=None, act_for=None):
        """Delegate one goal. An explicit view owns its feed through any replies."""
        if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 300:
            raise ValueError("Supply an instruction of 1..300 characters.")
        from .turn import commands
        from .desktop import permissions
        if on_request is not None and not callable(on_request):
            raise ValueError("on_request must be callable.")
        fixed, inputs = commands(shell), commands(shell_input)
        commands([*fixed.items(), *inputs.items()])
        if type(handoff) is not bool:
            raise ValueError("handoff must be a boolean.")
        grants = permissions(allow, hwnd, apps, when)
        if budget is None:
            budget = min(180, max(60, act_for + 30)) if type(act_for) is int else 60
        if type(budget) is not int or not 1 <= budget <= 180:
            raise ValueError("Use a task budget of 1..180 seconds.")
        from .turn import validate_duration
        validate_duration(act_for, budget)
        if act_for and handoff:
            raise ValueError("Timed actions cannot be handed off to a different executor.")
        require_live()
        dedicated = region is not None or monitor is not None
        if dedicated:
            started = self.start(region=region, monitor=monitor, _one_goal=True)
            if not started.get("ok"):
                return started
        try:
            result = self._advance("do", instruction=instruction, handoff=handoff, shell=fixed,
                                   allow=grants, hwnd=hwnd, apps=apps, budget=budget,
                                   when=when, shell_input=inputs, act_for=act_for)
        except Exception:
            if dedicated:
                self.stop()
            raise
        while on_request is not None and result.get("state") == "needs_help":
            request = result["request"]
            request_id = request["id"]
            try:
                progress = self.progress(request_id, "thinking")
                if not progress.get("ok"):
                    return progress
                answer = on_request(request)
                result = self.reply(request_id, "Declined." if answer is None else answer,
                                    decline=answer is None)
            except (Exception, KeyboardInterrupt, SystemExit):
                self.stop()
                raise
        return result

    def progress(self, request_id, phase):
        """Acknowledge a request without completing it. Capture and billing continue."""
        if phase not in ("thinking", "executing"):
            raise ValueError("Choose thinking or executing.")
        return self._call("progress", request_id=request_id, phase=phase)

    def reply(self, request_id, text, *, decline=False):
        if not isinstance(text, str) or not text.strip() or len(text) > 600:
            raise ValueError("Supply a reply of 1..600 characters.")
        return self._advance("reply", request_id=request_id, text=text, declined=decline)

    def _advance(self, method, **payload):
        try:
            return self._call(method, timeout=310, **payload)
        except KeyboardInterrupt:
            self.stop()
            raise
