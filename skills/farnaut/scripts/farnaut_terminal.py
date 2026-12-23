"""Interactive POSIX terminal for the Farnaut ConPTY WebSocket."""
import asyncio
import json
import os
import signal
import ssl
import sys
from urllib.parse import urlencode


async def session(ws, fd, output):
    """Forward raw bytes and window changes until the remote shell exits."""
    import termios
    import tty

    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    resized = asyncio.Event()

    async def read_keys():
        while True:
            await ready.wait()
            ready.clear()
            chunk = os.read(fd, 8192)
            if not chunk:
                return 0
            await ws.send(chunk)

    async def resize():
        while True:
            await resized.wait()
            resized.clear()
            cols, rows = os.get_terminal_size(fd)
            await ws.send(json.dumps({"cols": cols, "rows": rows}))

    async def display():
        async for frame in ws:
            if isinstance(frame, str):
                return int(json.loads(frame)["exitCode"])
            output.write(frame)
            output.flush()
        raise RuntimeError("Terminal disconnected without an exit status.")

    saved = termios.tcgetattr(fd)
    tasks = []
    try:
        tty.setraw(fd)
        loop.add_reader(fd, ready.set)
        loop.add_signal_handler(signal.SIGWINCH, resized.set)
        tasks = [asyncio.create_task(fn()) for fn in (display, read_keys, resize)]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(task.result() for task in tasks if task in done)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        loop.remove_reader(fd)
        loop.remove_signal_handler(signal.SIGWINCH)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def connect_terminal(base, headers, ca, shell, cwd, timeout):
    if os.name != "posix" or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("shell requires a macOS/Linux terminal. Pass a PowerShell command for scripts.")
    try:
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus
    except ImportError as error:
        raise ValueError("Install websockets>=15,<17 for interactive mode.") from error

    fd = sys.stdin.fileno()
    cols, rows = os.get_terminal_size(fd)
    query = {"shell": shell, "cols": cols, "rows": rows}
    if cwd:
        query["workingDir"] = cwd
    url = base.replace("http", "ws", 1) + "/v1/shell/terminal?" + urlencode(query)
    context = ssl.create_default_context(cafile=ca or None) if url.startswith("wss:") else None
    try:
        async with connect(url, additional_headers=headers, ssl=context, proxy=None,
                           compression=None, open_timeout=timeout, close_timeout=2) as ws:
            return await session(ws, fd, sys.stdout.buffer)
    except InvalidStatus as error:
        body = error.response.body.decode("utf-8", errors="replace")[:512]
        raise RuntimeError(f"Terminal rejected ({error.response.status_code}) {body}") from error
