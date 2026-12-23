"""Bounded online selection of changes from the exact same stream as the MP4."""
from collections import deque
import json
from pathlib import Path
import tempfile


def thumbnail(frame):
    scale = min(1, 256 / max(frame.width, frame.height))
    w, h = max(1, round(frame.width * scale)), max(1, round(frame.height * scale))
    plane = frame.reformat(width=w, height=h, format="gray").planes[0]
    raw = bytes(plane)
    return w, h, b"".join(raw[i*plane.line_size:i*plane.line_size+w] for i in range(h))


def change(previous, current):
    w, h, pixels = current
    # Compare luma only for selection. Always deliver the original color JPEG.
    cells = set()
    count = 0
    for i, (a, b) in enumerate(zip(previous[2], pixels)):
        if abs(a-b) >= 24:
            cells.add((i % w // 8, i // w // 8))
            count += 1
    if count < max(8, w*h // 1800) or len(cells) < 2:
        return 0, set()
    return count, cells


def extract(source, directory, destination, seconds, fps, record):
    import av
    decoder = av.CodecContext.create("mjpeg", "r")
    total = captured = 0
    first_size = None
    selected = []
    recent = deque(maxlen=5)
    timebase = fps or 1000

    with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
        staging = Path(tmp) / "frames"
        staging.mkdir()

        def sampled():
            nonlocal total, captured, first_size
            previous = last_kept = None
            for index, jpeg in source:
                if index >= seconds * timebase or (not captured and index):
                    raise ValueError("Unexpected video timeline.")
                frame = decoder.decode(av.Packet(jpeg))[0]
                if first_size is None:
                    first_size = frame.width, frame.height
                if first_size != (frame.width, frame.height):
                    raise ValueError("Monitor size changed while sampling.")
                total += len(jpeg)
                captured += 1
                ms = round(index * 1000 / timebase)
                current = thumbnail(frame)
                keep = previous is None
                score = float("inf")
                if not keep:
                    score, changed = change(previous, current)
                    # Suppress recurring changes in the same small patch (caret, spinner).
                    animated = set.union(*recent) if recent else set()
                    repeated = (len(recent) >= 3 and len(changed) <= 12 and
                                changed <= animated and any(changed == prior for prior in recent))
                    recent.append(changed)
                    cumulative, _ = change(last_kept, current)
                    keep = bool(cumulative and not repeated)
                    score = max(score, cumulative)
                if keep:
                    path = staging / f"{ms:06d}.jpg"
                    path.write_bytes(jpeg)
                    selected.append((ms, path, score))
                    last_kept = current
                    if len(selected) > 24:
                        # Always keep the initial and latest states. Prefer salient, spaced changes.
                        drop = min(range(1, len(selected)-1), key=lambda i:
                            selected[i][2] * min(1000, selected[i+1][0]-selected[i-1][0]))
                        selected.pop(drop)[1].unlink()
                previous = current
                yield index, jpeg
            if not captured:
                raise EOFError("No desktop frames received.")

        if destination is None:
            for _ in sampled():
                pass
            result = dict(ok=True, seconds=seconds, adaptive=fps is None, fps=fps or round(captured/seconds, 2),
                          capturedFrames=captured, jpegBytes=total, width=first_size[0], height=first_size[1])
        else:
            result = record(sampled(), destination, seconds, fps)
        frames = [{"ms": ms, "file": path.name} for ms, path, _ in selected]
        (staging / "index.json").write_text(json.dumps(frames, indent=2), encoding="utf-8")
        staging.rename(directory)
        return {**result, "keyframes": frames, "directory": str(directory)}
