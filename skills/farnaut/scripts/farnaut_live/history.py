"""Transient, per-goal JPEG history. All calls hold the capture condition."""
import base64
from collections import deque


class History:
    def __init__(self):
        self.frames = deque()
        self.bytes = 0
        self.calls = 0

    def clear(self):
        self.frames.clear()
        self.bytes = 0

    def trim(self, now):
        while self.frames and (now-self.frames[0][0] > 6 or len(self.frames) > 36 or self.bytes > 4*1024*1024):
            self.bytes -= len(self.frames.popleft()[1])

    def add(self, stamp, frame):
        self.trim(stamp)
        if (len(frame) > 1024*1024 or not frame.startswith(b"\xff\xd8")
                or self.frames and stamp-self.frames[-1][0] < .16):
            return
        self.frames.append((stamp, frame))
        self.bytes += len(frame)
        self.trim(stamp)

    def sample(self, now, seconds):
        self.trim(now)
        available = [(t,b) for t,b in self.frames if .1 <= now-t <= seconds]
        # Include the newest historical sample. Never manufacture missing frames.
        picks = sorted({round((len(available)-1)*i/2) for i in range(3)}) if available else []
        return [{"agoMs":round((now-available[i][0])*1000),
                 "jpeg":base64.b64encode(available[i][1]).decode("ascii")} for i in picks]
