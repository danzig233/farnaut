"""Acknowledge observations only after successful local delivery of their artifacts."""
import base64
import hashlib
import json
import re
import time
from pathlib import Path


def digest(data):
    return hashlib.sha256(data).hexdigest()


def baseline(cache, folder):
    try:
        if time.time() - cache.stat().st_mtime > 90:
            return {}
        value = json.loads(cache.read_text(encoding="utf-8"))
        files = value.get("files", {})
        if len(files) > 12:
            return {}
        for name, checksum in files.items():
            if not re.fullmatch(r"[a-z]+-[0-9a-f]{16}\.(png|jpg)", name):
                return {}
            if digest((folder / name).read_bytes()) != checksum:
                return {}
        return value
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def observe(client, opts, config, write_private):
    mode = "layout" if opts.layout else "visual" if opts.visual is not None else "ocr" if opts.ocr else "text"
    if opts.hwnd is not None and (mode != "text" or not re.fullmatch(r"0[xX][0-9a-fA-F]{8,16}", opts.hwnd)):
        raise ValueError("Use --hwnd with a handle from farnaut windows for text or --web observation.")
    if opts.ocr and not opts.region:
        raise ValueError("For local OCR choose --region X Y W H.")
    if (opts.region or opts.monitor is not None) and mode not in ("visual", "ocr"):
        raise ValueError("Use --region or --monitor with --visual, or --region with --ocr.")
    if opts.out and mode not in ("visual", "layout"):
        raise ValueError("Use --out DIRECTORY with --visual or --layout.")
    if opts.quality is not None and mode != "visual" or opts.maxSide is not None and mode not in ("layout", "visual"):
        raise ValueError("Use --quality for visual overviews and --max-side for visual or layout.")
    if mode in ("visual", "ocr") and opts.find:
        raise ValueError("Use --find for text observation or layout.")
    if opts.visual and not re.fullmatch("@[0-9]+", opts.visual):
        raise ValueError("Use --visual with an optional @reference from observe.")
    if opts.session is not None:
        if not opts.session.strip():
            raise ValueError("Choose a nonempty session name.")
        client.session = opts.session
    if mode == "text" and not opts.web and not client.session and not opts.full and opts.hwnd is None:
        return client.request("agent/observe", params={"limit": opts.limit, "find": opts.find}, timeout=6)

    data = dict(mode=mode, find=opts.find, limit=opts.limit, web=opts.web, target=opts.visual or None,
                quality=opts.quality, maxSide=opts.maxSide)
    if opts.region:
        data["area"] = dict(zip(("x", "y", "width", "height"), opts.region))
    elif opts.monitor is not None:
        data["area"] = {"monitor": opts.monitor}
    folder = (opts.out or Path.cwd()).resolve()
    if mode in ("visual", "layout"):
        folder.mkdir(parents=True, exist_ok=True)
    old = {}
    cache = None
    if client.session and mode != "ocr":
        kind = "visual" if mode == "visual" else "controls"
        key = digest(json.dumps([client.base, client.ca, client.session, kind]).encode())
        data["session"] = key
        cache = config / "observations" / key
        if not opts.full and mode != "layout":
            old = baseline(cache, folder)
            data["since"] = old.get("id")

    if opts.hwnd is not None:
        data["hwnd"] = opts.hwnd
        result = client.request("agent/observe/window", data, timeout=12)
        if not result.get("windowBound") or result.get("hwnd", "").lower() != opts.hwnd.lower():
            raise ValueError("Window identity not confirmed. Check farnaut windows before retrying.")
    else:
        result = client.request("agent/observe", data, timeout=12)
    files = old.get("files", {}) if result.get("delta") else {}
    for image in result.get("images", []):
        raw = base64.b64decode(image.pop("data"), validate=True)
        kind = image["kind"]
        if kind not in ("overview", "detail", "change", "layout"):
            raise ValueError("Unexpected image kind.")
        suffix = "png" if image["format"] == "png" else "jpg"
        checksum = digest(raw)
        name = f"{kind}-{checksum[:16]}.{suffix}"
        destination = folder / name
        try:
            with destination.open("xb") as out:
                out.write(raw)
        except FileExistsError:
            if digest(destination.read_bytes()) != checksum:
                raise ValueError("Local image changed. Select another --out folder.")
        image.update(saved_to=str(destination), bytes=len(raw))
        if mode == "visual":
            files[name] = checksum
    token = result.pop("baseline", None)
    if cache:
        try:
            cache.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
            if token:
                write_private(cache, json.dumps({"id": token, "files": files}))
            else:
                cache.unlink(missing_ok=True)
        except OSError:
            pass
    return result
