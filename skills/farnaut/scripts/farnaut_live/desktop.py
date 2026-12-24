"""Per-goal window grants and foreground input for the Live controller."""
import re

POINTER = {"click": ("x", "y"), "double_click": ("x", "y"), "right_click": ("x", "y"),
           "move": ("x", "y"), "scroll": ("x", "y", "amount"), "drag": ("x", "y", "toX", "toY")}
KEYBOARD = {"keys": ("combo",), "type": ("text",)}
CHORD = re.compile(r"(?:ctrl\+)?(?:shift\+)?(?:tab|enter|esc|space|backspace|delete|home|end|"
                   r"pageup|pagedown|up|down|left|right|[a-z0-9])", re.ASCII)


CAPABILITIES = ("pointer", "keyboard", "windows", "layout", "arrange", "paste")
PLACEMENTS = ("left", "right", "fill")


def arrange(client, window, region, operation):
    """Use only the pinned numeric window identity and the original physical crop."""
    if operation not in PLACEMENTS or not region or len(region) != 4:
        raise ValueError("Missing placement or capture region")
    x, y, w, h = region
    if any(type(i) is not int for i in region) or w <= 0 or h <= 0:
        raise ValueError("Invalid capture region")
    if operation == "right":
        x += w // 2
        w -= w // 2
    elif operation == "left":
        w //= 2
    if w < 1:
        raise ValueError("Not enough space")
    handle, pid = int(window["hwnd"],16), int(window["pid"])
    script = f"""$ErrorActionPreference='Stop'
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices;
public class Placement {{
[DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr v);
[DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
[DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h,int cmd);
[DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x,int y,int w,int h,uint flags);
}}'
[void][Placement]::SetThreadDpiAwarenessContext([IntPtr](-4))
$handle=[IntPtr]({handle})
[uint32]$owner=0
[void][Placement]::GetWindowThreadProcessId($handle,[ref]$owner)
if ($owner -ne {pid}) {{throw 'Window changed'}}
[void][Placement]::ShowWindowAsync($handle,9)
Start-Sleep -Milliseconds 100
[void][Placement]::GetWindowThreadProcessId($handle,[ref]$owner)
if ($owner -ne {pid}) {{throw 'Window changed'}}
if (![Placement]::SetWindowPos($handle,[IntPtr]::Zero,{x},{y},{w},{h},0x4010)) {{throw 'Placement failed'}}"""
    result = client.powershell(script, timeout=5)
    if result["timedOut"] or result["exitCode"]:
        raise ValueError("Placement not confirmed")
    return dict(x=x, y=y, w=w, h=h)


def handles(hwnd):
    values = [hwnd] if isinstance(hwnd, str) else [] if hwnd is None else hwnd
    if (not isinstance(values, (tuple, list)) or len(values) > 8 or
            any(not isinstance(h, str) or not re.fullmatch(r"0x[0-9a-fA-F]{1,16}", h)
                or not int(h, 16) for h in values) or len({int(h, 16) for h in values}) != len(values)):
        raise ValueError("Use up to eight distinct Windows handles.")
    return tuple(values)


def permissions(allow, hwnd, apps=(), when=None):
    if (not isinstance(allow, (tuple, list)) or any(a not in CAPABILITIES for a in allow)
            or len(set(allow)) != len(allow)):
        raise ValueError("Choose each supported capability once per goal.")
    if "arrange" in allow and "windows" not in allow:
        raise ValueError("Use arrange with windows.")
    if "paste" in allow and "keyboard" not in allow:
        raise ValueError("Use paste with keyboard.")
    targets = handles(hwnd)
    if (not isinstance(apps, (list, tuple)) or len(apps) > 8 or any(not isinstance(a, str)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", a) for a in apps)):
        raise ValueError("Choose up to eight process names without paths.")
    if bool(allow) != bool(targets or apps) or ((apps or len(targets)>1) and "windows" not in allow):
        raise ValueError("Use --hwnd for input. Multiple windows or --app require --allow windows.")
    if when is not None and (not isinstance(when, str) or not when.strip()
                             or not when.isprintable() or len(when) > 160):
        raise ValueError("Choose a single visible condition of 1..160 characters.")
    return tuple(allow)


def window_tools(allow):
    def tool(name, description, **fields):
        return {"type": "function", "name": name, "strict": True, "description": description,
                "parameters": {"type": "object", "properties": fields, "required": list(fields),
                               "additionalProperties": False}}

    target = {"type": "integer", "minimum": 1, "maximum": 16}
    if "windows" in allow:
        yield tool("windows", "Refresh authorized window IDs, titles and foreground.")
        yield tool("focus", "Switch only for input to a different window. All visible windows can be read without focus.", id=target)
    if "arrange" in allow:
        yield tool("arrange", "Place a window in the shared view. Use left and right for side-by-side.",
                   id=target, position={"type": "string", "enum": list(PLACEMENTS)})
    if "layout" in allow:
        yield tool("layout", "Get structural hints for the authorized foreground. Verify in the image.")


def operations(allow):
    return {**(POINTER if "pointer" in allow else {}), **(KEYBOARD if "keyboard" in allow else {})}


def input_tool(allow):
    def obj(properties):
        return {"type": "object", "properties": properties, "required": list(properties),
                "additionalProperties": False}

    variants = []
    for op, fields in operations(allow).items():
        fields = {f: {"type": "string" if f in ("combo", "text") else "integer"} for f in fields}
        if op == "type":
            fields["text"]["description"] = "1..512 printable characters. No line breaks or tabs."
        variants.append(obj({"type": {"type": "string", "enum": [op]}, **fields}))
    hints = ["Batch 1-6 predictable steps in the authorized foreground.",
             "Stop at the next visual decision. Verify the automatic image."]
    if "pointer" in allow:
        hints.append("Use overview pixels from top left. Never click to switch windows. "
                     "Scroll by 1..10 notches (+ up, - down).")
    if "keyboard" in allow:
        hints.append("Use keys for ctrl+a, tab or enter. Use type for literal text on one line.")
    return {"type": "function", "name": "desktop_input", "strict": True,
            "description": " ".join(hints),
            "parameters": obj({"steps": {"type": "array", "minItems":1, "maxItems":6,
                                         "items": {"anyOf": variants}}})}


def detail_bounds(x, y, size, region):
    """Map a thumbnail pixel center to a native crop contained in the original view."""
    iw, ih = size
    if type(x) is not int or type(y) is not int or not (0 <= x < iw and 0 <= y < ih):
        raise ValueError("Outside the overview")
    left, top, width, height = region
    w, h = min(width, 224), min(height, 224)
    dx = (2*x+1)*width//(2*iw)
    dy = (2*y+1)*height//(2*ih)
    return [left + max(0, min(width-w, dx-w//2)), top + max(0, min(height-h, dy-h//2)), w, h]


def translate(steps, size, region, allow):
    """Validate the whole batch before dispatch. Never forward caller-supplied extra fields."""
    if (not isinstance(steps, list) or not 1 <= len(steps) <= 6 or not isinstance(size, list)
            or len(size) != 2 or any(type(v) is not int or not 1 <= v <= 960 for v in size)):
        raise ValueError("Invalid batch or snapshot size")
    x0, y0, width, height = region
    iw, ih = size

    def point(x, y):
        if type(x) is not int or type(y) is not int or not (0 <= x < iw and 0 <= y < ih):
            raise ValueError("Outside the shared image")
        return x0 + (2*x+1)*width//(2*iw), y0 + (2*y+1)*height//(2*ih)

    allowed = operations(allow)
    actions = []
    for step in steps:
        op = step.get("type") if isinstance(step, dict) else None
        if not isinstance(op, str) or op not in allowed or set(step) != {"type", *allowed[op]}:
            raise ValueError("Unsupported action")
        if op == "keys":
            combo = step["combo"]
            if not isinstance(combo, str) or not CHORD.fullmatch(combo.lower()):
                raise ValueError("Invalid key chord")
            actions.append(dict(type="keys", combo=combo.lower().split("+")))
        elif op == "type":
            text = step["text"]
            if not isinstance(text, str) or not 1 <= len(text) <= 512 or not text.isprintable():
                raise ValueError("Expected short single-line text")
            action = dict(type="type", text=text)
            if "paste" in allow and not text.isascii():
                action["useClipboard"] = True
            actions.append(action)
        else:
            x, y = point(step["x"], step["y"])
            if op == "drag":
                tx, ty = point(step["toX"], step["toY"])
                actions.append(dict(type="drag", fromX=x, fromY=y, toX=tx, toY=ty))
            elif op == "scroll":
                n = step["amount"]
                if type(n) is not int or not 1 <= abs(n) <= 10:
                    raise ValueError("Invalid scroll amount")
                actions.append(dict(type="scroll", x=x, y=y, amount=n))
            elif op == "move":
                actions.append(dict(type="move", x=x, y=y))
            else:
                actions.append(dict(type="click", x=x, y=y, count=2 if op == "double_click" else 1,
                                    button="right" if op == "right_click" else "left"))
    return actions


class Windows:
    """Pin explicit handles to PIDs. An application grant covers only new windows."""
    def __init__(self, hwnd, apps):
        self.requested = handles(hwnd)
        self.apps = {name.lower().removesuffix(".exe") for name in apps}
        self.previous = set()
        self.bound = {}
        self.last = {}

    @staticmethod
    def rows(client):
        return {int(w["hwnd"], 16): w for w in client.request("window/list", timeout=3)["windows"]}

    def bind(self, client):
        rows = self.rows(client)
        self.previous = set(rows)
        for handle in self.requested:
            key = int(handle, 16)
            if key not in rows:
                raise ValueError("Authorized window unavailable")
            self.bound[key] = rows[key]["pid"]
        self.last = {k: rows[k] for k in self.bound}
        return self.active(self.last)

    def refresh(self, client):
        rows = self.rows(client)
        for key, row in rows.items():
            if (len(self.bound) < 16 and key not in self.previous and key not in self.bound
                    and row.get("processName", "").lower().removesuffix(".exe") in self.apps):
                self.bound[key] = row["pid"]
        self.last = {k:w for k,w in rows.items() if k in self.bound and self.bound[k] == w["pid"]}
        return self.last

    def outside_target(self, current, actions):
        """Only reject an entire batch before dispatch. Never redirect input automatically."""
        def inside(rect, x, y):
            return (rect["x"] <= x < rect["x"] + rect["w"] and
                    rect["y"] <= y < rect["y"] + rect["h"])

        if not current.get("rect"):
            return None
        for action in actions:
            if action["type"] in ("type","keys"):
                continue
            points = ([(action["fromX"],action["fromY"]), (action["toX"],action["toY"])]
                      if action["type"] == "drag" else [(action["x"],action["y"])])
            for x,y in points:
                if inside(current["rect"], x,y):
                    continue
                candidates = [i for i,k in enumerate(self.bound, 1)
                              if self.last.get(k,{}).get("rect") and inside(self.last[k]["rect"],x,y)]
                return candidates[0] if len(candidates) == 1 else 0
        return None

    def summary(self):
        """Use the last authorized observation without an extra round trip or window titles."""
        ids = [(i, self.last[k]) for i,k in enumerate(self.bound, 1) if k in self.last]
        ids.sort(key=lambda pair: not pair[1].get("isActive"))
        return {"lastFocus": next((i for i,row in ids if row.get("isActive")), None),
                "targets": [[i, row.get("processName", "")[:32]] for i,row in ids[:4]],
                **({"more":len(ids)-4} if len(ids)>4 else {})}

    def active(self, rows):
        return next((row for k,row in rows.items()
                     if row.get("isActive") and self.bound.get(k) == row["pid"]), None)

    def list(self, rows):
        return [{"id":i, "app":rows[k].get("processName", "")[:64],
                 "title":rows[k].get("title", "")[:80], "active":rows[k]["isActive"]}
                for i,k in enumerate(self.bound, 1) if k in rows]
