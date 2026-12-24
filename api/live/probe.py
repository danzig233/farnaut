"""Development-only browser harness. Use farnaut live for normal operation."""
import argparse
from pathlib import Path
import sys
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills/farnaut/scripts"))
from farnaut_live.probe import Action, api_key, server

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Enable OpenAI and microphone on Connect")
    mode.add_argument("--save-key", action="store_true", help="Store a replacement key in the OS vault and exit")
    parser.add_argument("--region", nargs=4, type=int, metavar=("X", "Y", "W", "H"),
                        help="Use only this paired Farnaut desktop region (physical pixels)")
    parser.add_argument("--action", action="append", nargs=3, metavar=("HWND", "BUTTON", "MARKER"),
                        help="Repeat to allow multiple buttons. Each may be clicked once.")
    args = parser.parse_args()
    if args.action and not args.live:
        parser.error("--action requires --live")
    if args.region and min(args.region[2:]) < 1:
        parser.error("Region dimensions must be positive.")
    try:
        key = api_key(args.save_key) if args.live or args.save_key else None
    except ImportError:
        parser.error("Install keyring or set OPENAI_API_KEY for --live.")
    except Exception:
        parser.error("Cannot access the OS vault. Check the interactive terminal and keyring service.")
    if args.save_key:
        print("Saved in the OS vault. OPENAI_API_KEY takes precedence if set.")
        sys.exit(0)
    if args.live and not key:
        parser.error("Set OPENAI_API_KEY or use --save-key first.")
    action = None
    if args.action:
        from farnaut import Client
        try:
            client = Client()
            for header in ("X-Farnaut-Task", "X-Clawdos-Task"):
                client.headers.pop(header, None)
            action = Action(client, *args.action[0], *args.action[1:])
        except (ValueError, StopIteration, requests.RequestException):
            parser.error("Check Farnaut pairing and the exact window handle from farnaut windows.")
    with server(key, args.region, action) as app:
        print(f"http://{app.host}/", "OpenAI · billed" if key else "Offline · loopback", flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
