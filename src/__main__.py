"""Entry point, run by the ./lightcycles script. With no arguments it opens the
launcher menu; `./lightcycles host|join ...` runs a command directly."""

import argparse
import asyncio
import os
import secrets
import select
import subprocess
import sys
import tempfile

from . import names, protocol
from .bots import DIFFICULTIES
from .server import GameServer

TOKEN_ENV = "LIGHTCYCLES_HOST_TOKEN"
PARENT_ENV = "LIGHTCYCLES_PARENT_PID"
START_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "lightcycles")


NAME_HELP = ("your rider's name, from the Iliad (default: a random one): "
             + ", ".join(names.ILIAD_NAMES))


def iliad_name(text):
    """argparse type for --name: a name from the Iliad list, any capitalization."""
    name = names.canonical(text)
    if name is None:
        raise argparse.ArgumentTypeError(
            f"{text!r} isn't on the list. Pick one of: {', '.join(names.ILIAD_NAMES)}")
    return name


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        return launcher()
    code, message = run(argv)
    if message:
        print(message, file=sys.stderr if code else sys.stdout)
    return code


def launcher():
    """Show the menu, run what it picks, and come back to it afterwards."""
    from . import menu as ui
    from .server import lan_ip
    menu = ui.Menu(ui.load_settings(), my_ip=lan_ip())
    while True:
        argv = ui.choose(menu)
        if argv is None:
            return 0
        ui.save_settings(menu)
        try:
            code, message = run(argv)
        except KeyboardInterrupt:
            code, message = 0, None
        if argv[0] in ("check", "bench"):
            try:
                input("\nPress Enter to go back to the menu...")
            except (EOFError, KeyboardInterrupt):
                return 0
        menu.message = (message, bool(code)) if message else None


def run(argv):
    """Run one command line. Returns (exit code, message to show or None)."""
    p = argparse.ArgumentParser(prog="lightcycles",
                                description="4-player LAN light-cycle game for the terminal. "
                                            "Run with no arguments for the menu.")
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("host", help="host a game on this machine (and play in it)")
    h.add_argument("--name", type=iliad_name, default=None, help=NAME_HELP)
    h.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)
    h.add_argument("--width", type=int, default=None,
                   help="force the arena width (default: auto-fit to players' screens)")
    h.add_argument("--height", type=int, default=None,
                   help="force the arena height (default: auto-fit to players' screens)")
    h.add_argument("--glyphs", choices=("auto", "unicode", "console", "ascii"), default="auto",
                   help="character set for drawing (default: auto-detect)")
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
    j.add_argument("--name", type=iliad_name, default=None, help=NAME_HELP)
    j.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)
    j.add_argument("--spectate", action="store_true", help="watch instead of playing")
    j.add_argument("--glyphs", choices=("auto", "unicode", "console", "ascii"), default="auto",
                   help="character set for drawing (default: auto-detect)")

    c = sub.add_parser("check", help="check this terminal: size, characters, colors, network")
    c.add_argument("--port", type=int, default=protocol.DEFAULT_PORT)

    b = sub.add_parser("bench", help="measure how fast this machine runs the bots")
    b.add_argument("--width", type=int, default=110)
    b.add_argument("--height", type=int, default=40)

    args = p.parse_args(argv)
    if getattr(args, "name", "") is None:
        args.name = names.pick_name([])

    if args.cmd == "check":
        from .tools import check
        check(args.port)
        return 0, None
    if args.cmd == "bench":
        from .tools import bench
        bench(args.width, args.height)
        return 0, None

    if args.cmd == "join":
        from .client import play
        reason = play(args.host, args.port, args.name, spectate=args.spectate,
                      glyph_set=args.glyphs)
        return 0, reason

    if args.width is not None and not 20 <= args.width <= 300:
        p.error("--width must be between 20 and 300")
    if args.height is not None and not 12 <= args.height <= 150:
        p.error("--height must be between 12 and 150")

    if args.headless or args.demo:
        # When launched by `host`, these tell the server who the host is and
        # which process to follow: it exits if that process goes away.
        token = os.environ.get(TOKEN_ENV) or None
        parent = int(os.environ.get(PARENT_ENV, "0")) or None
        server = GameServer(port=args.port, width=args.width, height=args.height,
                            demo=args.demo, target=args.rounds, host_token=token,
                            vanish=not args.keep_trails, pickups=not args.no_pickup)
        server.parent_pid = parent
        if parent is not None:
            server.ready = ReadySignal()
        else:
            size = (f"{args.width or 'auto'}x{args.height or 'auto'}")
            print(f"Light Cycles server on {server.ip}:{args.port} (arena {size}). "
                  f"Ctrl-C to stop.")
        try:
            asyncio.run(server.serve())
        except KeyboardInterrupt:
            pass
        except OSError as e:
            return 1, f"Could not start server: {e}"
        return 0, None

    # Host: run the server as a separate process, then play in this one.
    # Keeping them apart means the host's screen drawing can never delay the
    # game's ticks for everyone else (Python runs one thread at a time).
    token = secrets.token_hex(16)
    server, err = start_server_process(args, token)
    if server is None:
        return 1, f"Could not start server on port {args.port}: {err}"
    from .client import play
    try:
        reason = play("127.0.0.1", args.port, args.name, spectate=args.spectate,
                      token=token, glyph_set=args.glyphs)
    finally:
        server.terminate()
        try:
            server.wait(3)
        except subprocess.TimeoutExpired:
            server.kill()
    return 0, reason


def start_server_process(args, token):
    """Start `host --headless` as a child process and wait until it listens.

    Returns (Popen, None) on success or (None, error message).
    """
    # Started through the ./lightcycles script, so `ps aux | grep lightcycles`
    # shows it running next to the game.
    cmd = [sys.executable, START_SCRIPT, "host", "--headless",
           "--port", str(args.port), "--rounds", str(args.rounds)]
    if args.width:
        cmd += ["--width", str(args.width)]
    if args.height:
        cmd += ["--height", str(args.height)]
    if args.keep_trails:
        cmd.append("--keep-trails")
    if args.no_pickup:
        cmd.append("--no-pickup")
    env = dict(os.environ)
    env[TOKEN_ENV] = token
    env[PARENT_ENV] = str(os.getpid())
    errlog = tempfile.TemporaryFile(mode="w+")
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=errlog, text=True,
                            start_new_session=True)   # Ctrl-C goes to us, not it
    # The child prints READY once it is listening, or exits with an error.
    # (Probing the port isn't enough: another game might already be on it.)
    ready, _, _ = select.select([proc.stdout], [], [], 10)
    line = proc.stdout.readline().strip() if ready else ""
    if line == "READY":
        return proc, None
    proc.kill()
    proc.wait()
    errlog.seek(0)
    lines = [l for l in errlog.read().strip().splitlines() if l.strip()]
    msg = lines[-1] if lines else "server did not start in time"
    return None, msg.replace("Could not start server: ", "")


class ReadySignal:
    """Stands in for threading.Event: tells the parent `host` we're listening."""

    def set(self):
        print("READY", flush=True)


if __name__ == "__main__":
    sys.exit(main())
