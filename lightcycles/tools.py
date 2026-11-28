"""`check` and `bench` commands: quick diagnostics to run on the real hardware."""

import locale
import os
import platform
import random
import shutil
import socket
import statistics
import sys
import time

from . import glyphs, protocol
from .bots import Bot
from .game import NORMAL_PERIOD, Round, TICK_HZ
from .server import arena_for, lan_ip


def check(port=protocol.DEFAULT_PORT):
    locale.setlocale(locale.LC_ALL, "")
    cols, rows = shutil.get_terminal_size((0, 0))
    name, _ = glyphs.get("auto")
    print("Light Cycles terminal check")
    print("---------------------------")
    print(f"python     {sys.version.split()[0]}  ({platform.system()} {platform.release()})")
    print(f"TERM       {os.environ.get('TERM', '(unset)')}")
    print(f"encoding   {locale.getpreferredencoding(False)}")
    if cols and rows:
        print(f"terminal   {cols} columns x {rows} rows")
    else:
        print("terminal   unknown size (not running in a terminal?)")
    if cols and rows:
        w, h = arena_for([(cols, rows)])
        panel = cols - 2 - w >= 41
        print(f"arena      {w}x{h} would fit"
              + (" with the info panel beside it" if panel else " (info panel via the i key)"))
    print(f"hostname   {socket.gethostname()}")
    print(f"LAN IP     {lan_ip()}")
    try:
        import curses
        curses.setupterm()
        print(f"colors     {curses.tigetnum('colors')}")
    except Exception as e:  # not fatal; just informative
        print(f"colors     unknown ({e})")
    s = socket.socket()
    try:
        s.bind(("0.0.0.0", port))
        print(f"port {port}  free (this machine can host)")
    except OSError as e:
        print(f"port {port}  NOT available: {e}")
    finally:
        s.close()
    print()
    print(f"Auto-detected character set: {name}")
    print("Check which lines below look right (no boxes, blanks or '?'):")
    for set_name, G in glyphs.SETS.items():
        t = G["trail"]
        sample = (t["DR"] + t["LR"] * 3 + t["DL"] + " " + t["UD"] + " " + t["UR"] + t["LR"]
                  + t["UL"] + " " + G["head"] + " " + G["pickup"] + " "
                  + "".join(G["wall"]) + " " + G["bar"][0] * 3 + G["bar"][1] * 2 + " "
                  + G["dead"] + G["boosting"] + G["sep"] + " " + G["send"] + G["recv"])
        print(f"  {set_name:<8} {sample}")
    print()
    print("If the auto-detected set looks wrong, pick another with --glyphs NAME")
    print("on `host` or `join`.")


def bench(width=110, height=40, seconds=10.0):
    """Simulate bot-only rounds and report how long each bot takes per move."""
    print(f"Bot benchmark on a {width}x{height} arena (about {seconds:.0f}s)")
    budget_ms = 1000 / TICK_HZ
    results = {}
    for diff in ("easy", "medium", "hard"):
        times = []
        deadline = time.perf_counter() + seconds / 3
        seed = 0
        bots = []
        while time.perf_counter() < deadline:
            r = Round(width, height, [(i, str(i)) for i in range(1, 5)])
            bots = {i: Bot(diff, random.Random(seed + i)) for i in range(1, 5)}
            seed += 10
            while not r.over and time.perf_counter() < deadline:
                for cid, bot in bots.items():
                    c = r.cycles[cid]
                    if c.alive and r.will_move(c):
                        bot.act(r, c)
                        times.append(bot.last_ms)
                r.step()
        depth = min((b.depth for b in bots.values() if b.depth), default=None)
        results[diff] = (statistics.mean(times), max(times), depth)
        avg, worst, _ = results[diff]
        extra = f"  (search depth reduced to {depth})" if depth else ""
        print(f"  {diff:<7} avg {avg:6.2f} ms   worst {worst:6.2f} ms per move{extra}")
    # all 4 bots can move on the same tick (every NORMAL_PERIOD ticks)
    hard4 = 4 * results["hard"][0]
    print()
    print(f"Each tick has a {budget_ms:.0f} ms budget; bots move every {NORMAL_PERIOD} ticks.")
    print(f"Four hard bots need about {hard4:.1f} ms on their move tick.")
    if hard4 < budget_ms * 0.5:
        print("Verdict: this machine can host 4 hard bots comfortably.")
    elif hard4 < budget_ms:
        print("Verdict: OK, but leave some headroom: prefer medium bots on this host.")
    else:
        print("Verdict: too slow for 4 hard bots here; use easy/medium bots on this host.")
