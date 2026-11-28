"""Command line entry point: python3 -m lightcycles host|join ..."""

import argparse
import asyncio
import getpass
import secrets
import sys
import threading

from . import protocol
from .bots import DIFFICULTIES
from .server import GameServer


def default_name():
    try:
        return getpass.getuser()[:16]
    except Exception:
        return "player"


def main(argv=None):
    p = argparse.ArgumentParser(prog="lightcycles",
                                description="4-player LAN light-cycle game for the terminal")
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("host", help="host a game on this machine (and play in it)")
    h.add_argument("--name", default=default_name())
    h.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)
    h.add_argument("--width", type=int, default=76, help="arena width (default 76)")
    h.add_argument("--height", type=int, default=34, help="arena height (default 34)")
    h.add_argument("--rounds", type=int, default=5, help="round wins needed (default 5)")
    h.add_argument("--headless", action="store_true",
                   help="run a dedicated server with no UI (first player to join is host)")
    h.add_argument("--demo", choices=DIFFICULTIES, metavar="DIFFICULTY",
                   help="headless: fill all slots with bots and loop matches forever")
    h.add_argument("--spectate", action="store_true", help="host without taking a slot")
    h.add_argument("--keep-trails", action="store_true",
                   help="crashed riders' trails stay on the field (toggle in lobby with t)")
    h.add_argument("--no-pickup", action="store_true",
                   help="no boost pickup on the field (toggle in lobby with p)")

    j = sub.add_parser("join", help="join a game hosted on the LAN")
    j.add_argument("host", help="host IP address or hostname")
    j.add_argument("--name", default=default_name())
    j.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)
    j.add_argument("--spectate", action="store_true", help="watch instead of playing")

    args = p.parse_args(argv)

    if args.cmd == "join":
        from .client import play
        reason = play(args.host, args.port, args.name, spectate=args.spectate)
        if reason:
            print(reason)
        return 0

    if not (20 <= args.width <= 300 and 12 <= args.height <= 150):
        p.error("arena must be between 20x12 and 300x150")

    if args.headless or args.demo:
        server = GameServer(port=args.port, width=args.width, height=args.height,
                            demo=args.demo, target=args.rounds,
                            vanish=not args.keep_trails, pickups=not args.no_pickup)
        print(f"Light Cycles server on {server.ip}:{args.port} "
              f"({args.width}x{args.height}). Ctrl-C to stop.")
        try:
            asyncio.run(server.serve())
        except KeyboardInterrupt:
            pass
        except OSError as e:
            print(f"Could not start server: {e}", file=sys.stderr)
            return 1
        return 0

    token = secrets.token_hex(16)
    server = GameServer(port=args.port, width=args.width, height=args.height,
                        host_token=token, target=args.rounds,
                        vanish=not args.keep_trails, pickups=not args.no_pickup)
    server.ready = threading.Event()
    errors = []

    def run_server():
        try:
            asyncio.run(server.serve())
        except Exception as e:  # report bind failures to the main thread
            errors.append(e)
            server.ready.set()

    threading.Thread(target=run_server, daemon=True).start()
    server.ready.wait(5)
    if errors:
        print(f"Could not start server on port {args.port}: {errors[0]}", file=sys.stderr)
        return 1

    from .client import play
    reason = play("127.0.0.1", args.port, args.name, spectate=args.spectate, token=token)
    if reason:
        print(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
