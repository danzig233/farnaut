"""Read Farnaut desktop frames for a preview, MJPEG pipe, or local MP4 recording."""
from collections import deque
from datetime import datetime
from fractions import Fraction
import io
import os
from pathlib import Path
import sys
import tempfile
import threading


def frames(response):
    """Yield (time slot, JPEG) without buffering the stream. A missing trailer is an error."""
    content_type = response.headers.get("Content-Type", "")
    media, _, name = content_type.partition("; boundary=")
    if media != "multipart/x-mixed-replace" or name not in ("farnaut-frame", "clawdos-frame"):
        raise ValueError("Expected a Farnaut desktop video stream. Check the Windows version.")
    boundary = b"--" + name.encode("ascii")
    reader = response.raw
    previous = -1
    while True:
        line = reader.readline(128)
        if line == boundary + b"--\r\n":
            return
        if line != boundary + b"\r\n":
            raise EOFError("Video disconnected before the end of the stream.")
        headers = {}
        for _ in range(8):
            line = reader.readline(256)
            if line == b"\r\n":
                break
            key, sep, value = line.partition(b":")
            if not sep or not line.endswith(b"\r\n"):
                raise ValueError("Invalid video frame header.")
            headers[key.lower()] = value.strip()
        else:
            raise ValueError("Too many video frame headers.")
        length = int(headers.get(b"content-length", b"0"))
        index = int(headers.get(b"x-frame-index", b"-1"))
        if not 0 < length <= 16 * 1024 * 1024 or index <= previous or headers.get(b"content-type") != b"image/jpeg":
            raise ValueError("Invalid video frame metadata.")
        data = reader.read(length)
        if len(data) != length or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9") or reader.read(2) != b"\r\n":
            raise EOFError("Incomplete JPEG frame.")
        yield index, data
        previous = index


def record(source, destination, seconds, fps):
    import av

    decoder = av.CodecContext.create("mjpeg", "r")
    adaptive = fps is None
    total = seconds * (1000 if adaptive else fps)
    count = captured = jpeg_bytes = 0
    last = None
    # Keep incomplete files out of the destination, even on Ctrl+C or a dropped connection.
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".mp4", delete=False) as temp:
        partial = Path(temp.name)
    try:
        with av.open(str(partial), "w", format="mp4", options={"movflags": "+faststart"}) as container:
            stream = container.add_stream("libx264", rate=fps or 5,
                options={"preset": "veryfast", "crf": "18", "tune": "zerolatency"})
            stream.pix_fmt = "yuv420p"
            if adaptive:
                stream.time_base = stream.codec_context.time_base = Fraction(1, 1000)

            def write(frame, duration=1):
                nonlocal count
                frame.pts = count
                for packet in stream.encode(frame):
                    packet.duration = duration
                    container.mux(packet)
                count += duration

            for index, jpeg in source:
                jpeg_bytes += len(jpeg)
                if index >= total or (last is None and index != 0):
                    raise ValueError("Unexpected video timeline.")
                frame = decoder.decode(av.Packet(jpeg))[0]
                if last is None:
                    stream.width, stream.height = frame.width, frame.height
                if (frame.width, frame.height) != (stream.width, stream.height):
                    raise ValueError("Monitor size changed while recording.")
                # Variable-rate video holds a frame until the next timestamp, without encoding copies.
                if adaptive:
                    if last is not None:
                        write(last, index - count)
                else:
                    while count < index:
                        write(last)
                last = frame.reformat(format=stream.pix_fmt)
                if not adaptive:
                    write(last)
                captured += 1
            if last is None:
                raise EOFError("No desktop frames received.")
            while count < total:
                write(last, total - count if adaptive else 1)
            container.mux(stream.encode())
        if destination.exists():
            raise FileExistsError(f"File already exists: {destination}")
        partial.replace(destination)
        return {"ok": True, "saved_to": str(destination), "seconds": seconds,
                "fps": round(captured / seconds, 2) if adaptive else fps, "adaptive": adaptive,
                "width": last.width, "height": last.height, "capturedFrames": captured, "jpegBytes": jpeg_bytes,
                "repeatedFrames": 0 if adaptive else total - captured}
    finally:
        partial.unlink(missing_ok=True)


def preview(source, monitor):
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame

    # Never let the network reader block window events or queue old desktop images.
    latest = deque(maxlen=1)
    stopped = threading.Event()

    def receive():
        try:
            for _, data in source:
                if stopped.is_set():
                    return
                latest.append(data)
            latest.append(EOFError("Windows stopped sharing the desktop."))
        except Exception as error:
            latest.append(error)

    pygame.display.init()
    reader = threading.Thread(target=receive, daemon=True)
    try:
        desktop = pygame.display.get_desktop_sizes()[0]
        width, height = min(1280, desktop[0] * 4 // 5), min(720, desktop[1] * 4 // 5)
        screen = pygame.display.set_mode((width, height), pygame.RESIZABLE)
        pygame.display.set_caption(f"Farnaut   |   {monitor}   |   Esc to stop")
        reader.start()
        clock = pygame.time.Clock()
        picture = None
        while True:
            redraw = False
            for event in pygame.event.get():
                if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
                    return
                if event.type in (pygame.WINDOWRESIZED, pygame.WINDOWEXPOSED):
                    redraw = True
            if latest:
                data = latest.pop()
                if isinstance(data, Exception):
                    raise data
                picture = pygame.image.load(io.BytesIO(data), "frame.jpg").convert()
                redraw = True
            if redraw and picture is not None:
                rect = picture.get_rect().fit(screen.get_rect())
                screen.fill((18, 20, 23))
                screen.blit(pygame.transform.smoothscale(picture, rect.size), rect)
                pygame.display.flip()
            clock.tick(60)
    finally:
        stopped.set()
        pygame.display.quit()
        if reader.is_alive():
            reader.join(timeout=1.2)


def video(client, opts):
    from farnaut import screen_request
    path, params = screen_request(opts, "stream")
    if opts.fps is not None:
        if not 1 <= opts.fps <= 15:
            raise ValueError("Choose 1..15 fps.")
        params["fps"] = opts.fps
    if opts.action == "record":
        if not 1 <= opts.seconds <= 300:
            raise ValueError("Recordings must last 1..300 seconds.")
        if opts.keyframes and (opts.keyframes.exists() or not opts.keyframes.parent.is_dir()):
            raise ValueError("Use a new --keyframes directory under an existing folder.")
        destination = opts.out
        if not destination and not opts.keyframes:
            destination = Path(datetime.now().strftime("recording-%Y%m%d-%H%M%S.mp4"))
        if destination and (destination.suffix.lower() != ".mp4" or not destination.parent.is_dir()):
            raise ValueError("Choose an .mp4 path in an existing directory.")
        if destination and destination.exists():
            raise FileExistsError(f"File already exists: {destination}")
        if destination and opts.keyframes and destination.resolve() == opts.keyframes.resolve():
            raise ValueError("Use separate video and keyframe paths.")
        params["seconds"] = opts.seconds
    elif opts.stdout and sys.stdout.isatty():
        raise ValueError("Pipe --stdout to a program that accepts MJPEG, or omit it for a live preview.")

    with client.request(path, params=params, timeout=(10, 10), stream=True) as response:
        source = frames(response)
        if opts.action == "record":
            if opts.fps is None and response.headers.get("X-Frame-Timebase") != "1000":
                raise ValueError("Update Farnaut on Windows for adaptive recording.")
            if opts.keyframes:
                from farnaut_keyframes import extract
                result = extract(source, opts.keyframes, destination, opts.seconds, opts.fps, record)
            else:
                result = record(source, destination, opts.seconds, opts.fps)
            for key, header in (("x", "X-Desktop-X"), ("y", "X-Desktop-Y"),
                                ("desktopWidth", "X-Desktop-Width"), ("desktopHeight", "X-Desktop-Height")):
                if header in response.headers:
                    result[key] = int(response.headers[header])
            if opts.region:
                result["region"] = opts.region
            return result
        if not opts.stdout:
            return preview(source, f"Region {opts.region}" if opts.region else f"Monitor {opts.monitor}")
        try:
            for _, jpeg in source:
                sys.stdout.buffer.write(jpeg)
                sys.stdout.buffer.flush()
        except BrokenPipeError:
            # A consumer such as head may intentionally stop reading.
            sys.stdout = None
    return None
