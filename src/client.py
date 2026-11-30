"""Curses client: connects to a server, draws the lobby and arena, sends input.

The info panel (Tab to switch views, i for full screen) shows what is going
on underneath the game: addresses, ping, traffic, the raw messages, and
per-rider stats.
"""

import collections
import curses
import locale
import platform
import queue
import socket
import threading
import time

from . import glyphs, names, protocol
from .game import BOOST_MAX, DIRS, OPPOSITE

COLOR_NAMES = {1: "cyan", 2: "yellow", 3: "magenta", 4: "green"}
CURSES_COLORS = {1: curses.COLOR_CYAN, 2: curses.COLOR_YELLOW,
                 3: curses.COLOR_MAGENTA, 4: curses.COLOR_GREEN}
WALL_PAIR = 5
TITLE_PAIR = 6
PICKUP_PAIR = 7
PANEL_W = 40
LOBBY_MIN_W = 80

KEYMAP = {
    curses.KEY_UP: "U", curses.KEY_DOWN: "D", curses.KEY_LEFT: "L", curses.KEY_RIGHT: "R",
    ord("w"): "U", ord("s"): "D", ord("a"): "L", ord("d"): "R",
    ord("W"): "U", ord("S"): "D", ord("A"): "L", ord("D"): "R",
}

VIEWS = ("network", "traffic", "packets", "stats")
# The info panel is redrawn at most this often. Text that changes faster than
# this can't be read anyway, and every redraw of a scrolling feed rewrites
# most of the panel, which is slow on the Linux text console.
PANEL_INTERVAL = 0.25
GGG_WINDOW = 1.5      # seconds in which the host types "ggg" to fast-forward bots
PACKET_FILTERS = ("all", "no ticks", "sent only")
NOISY = {"tick", "ping", "pong", "net"}


def direction_between(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    for d, v in DIRS.items():
        if v == (dx, dy):
            return d
    return None


def trail_glyph(came_in, going_out, G):
    """came_in: direction travelled to reach the cell; going_out: direction leaving."""
    if came_in is None:
        came_in = going_out
    if going_out is None:
        going_out = came_in
    if came_in is None:
        return G["head"]
    sides = "".join(sorted((OPPOSITE[came_in], going_out)))
    key = {"LR": "LR", "DU": "UD", "DR": "DR", "DL": "DL", "RU": "UR", "LU": "UL"}.get(sides)
    return G["trail"].get(key, "+")


def fmt_bytes(n):
    if n is None:
        return "-"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_ms(v):
    return "-" if v is None else (f"{v:.1f} ms" if v < 100 else f"{v:.0f} ms")


def fmt_dur(s):
    s = int(s)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


class Net:
    """Socket wrapper: background reader thread, thread-safe send, and the
    counters / packet log / ping measurements shown in the info panel."""

    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(None)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.local = self.sock.getsockname()[:2]
        self.remote = self.sock.getpeername()[:2]
        self.inbox = queue.Queue()
        self.lock = threading.Lock()
        self.closed = False
        self.rx_bytes = self.rx_msgs = self.tx_bytes = self.tx_msgs = 0
        self.log = collections.deque(maxlen=500)   # (time, "send"/"recv", type, text)
        self._ping_sent = {}
        self._ping_id = 0
        self.rtt = None
        self.jitter = None
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        buf = b""
        try:
            while True:
                data = self.sock.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self.rx_bytes += len(line) + 1
                    self.rx_msgs += 1
                    msg = protocol.decode(line)
                    if msg is None:
                        continue
                    if msg["t"] == "pong":
                        self._on_pong(msg)
                    self.log.append((time.time(), "recv", msg["t"],
                                     line.decode("utf-8", "replace")))
                    self.inbox.put(msg)
        except (OSError, ValueError):
            pass
        self.inbox.put({"t": "_closed"})

    def _on_pong(self, msg):
        sent = self._ping_sent.pop(msg.get("id"), None)
        if sent is None:
            return
        rtt = (time.perf_counter() - sent) * 1000
        if self.rtt is not None:
            dev = abs(rtt - self.rtt)
            self.jitter = dev if self.jitter is None else 0.8 * self.jitter + 0.2 * dev
        self.rtt = rtt

    def ping(self):
        self._ping_id += 1
        self._ping_sent[self._ping_id] = time.perf_counter()
        if len(self._ping_sent) > 10:   # forget pings that were never answered
            self._ping_sent.pop(min(self._ping_sent))
        msg = {"t": "ping", "id": self._ping_id}
        if self.rtt is not None:
            msg["rtt"] = round(self.rtt, 2)   # tell the server what we measured
        self.send(msg)

    def send(self, msg):
        if self.closed:
            return
        data = protocol.encode(msg)
        try:
            with self.lock:
                self.sock.sendall(data)
            self.tx_bytes += len(data)
            self.tx_msgs += 1
            self.log.append((time.time(), "send", msg["t"],
                             data.decode("utf-8").rstrip("\n")))
        except OSError:
            self.closed = True

    def log_snapshot(self):
        """Copy the packet log; the reader thread may append meanwhile."""
        for _ in range(5):
            try:
                return list(self.log)
            except RuntimeError:
                continue
        return []

    def close(self):
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class CycleView:
    def __init__(self, d):
        self.id = d["id"]
        self.name = d.get("name", "")
        self.alive = d.get("alive", True)
        self.boost = d.get("boost", BOOST_MAX)
        self.boosting = d.get("boosting", False)
        self.trail = [tuple(p) for p in d.get("trail", [])]
        self.start_dir = d.get("dir")


class Client:
    def __init__(self, net, name, spectate=False, token=None, glyph_set="auto"):
        self.net = net
        self.name = name
        self.spectate = spectate
        self.token = token
        self.glyph_name, self.G = glyphs.get(glyph_set)
        self.me = None
        self.slot = None
        self.seen_as = None
        self.lobby = None
        self.mode = "connecting"     # connecting | lobby | game
        self.w = self.h = 0
        self.cycles = {}
        self.cells = {}              # (x, y) -> (owner, glyph)
        self.scores = {}
        self.target = 5
        self.countdown = None
        self.pickup = None           # (x, y) of the boost pickup, if any
        self.flash = None            # (text, until) small header notice
        self.notice = None           # lobby notice, e.g. why your name changed
        self.speed = 1               # server tick multiplier ("ggg" fast-forward)
        self.g_presses = []          # times of recent "g" presses (host only)
        self.banner = None           # (text, until_time, color_id)
        self.quit_reason = None
        # Drawing state. Most frames only touch the few cells that changed;
        # `full` asks for the whole screen to be redrawn instead.
        self.full = True
        self.dirty = False           # header/HUD need a refresh
        self.dirty_cells = set()     # arena cells to redraw
        self.panel_due = True        # info panel content changed
        self.layout = None           # set by draw_game_full
        # info panel
        self.netinfo = None
        self.stats = {}
        self.view = 0
        self.info_full = False
        self.packet_filter = 0
        self.frozen_log = None
        self.rates = (0.0, 0.0, 0.0, 0.0)   # rx B/s, rx msg/s, tx B/s, tx msg/s
        self._rate_mark = None

    # --- network messages ---------------------------------------------
    def start(self, term):
        hello = {"t": "hello", "name": self.name, "spectate": self.spectate,
                 "hostname": socket.gethostname(),
                 "system": f"{platform.system()} {platform.release()}",
                 "term": list(term)}
        if self.token:
            hello["token"] = self.token
        self.net.send(hello)

    def handle(self, msg):
        t = msg["t"]
        if VIEWS[self.view] == "packets" or t in ("pong", "net"):
            self.panel_due = True
        if t == "pong":
            return
        if t == "welcome":
            self.me = msg["you"]
            self.slot = msg.get("slot")
            self.w, self.h = msg["w"], msg["h"]
            self.seen_as = msg.get("seen_as")
            given = msg.get("name") or self.name
            if given != self.name:
                why = ("is already taken" if names.canonical(self.name)
                       else "isn't a name from the Iliad")
                self.notice = f"{self.name} {why}, so you are {given}."
            self.name = given
            self.mode = "lobby"
            self.full = True
        elif t == "role":
            self.slot = msg.get("slot")
            self.full = True
        elif t == "lobby":
            self.lobby = msg
            self.target = msg.get("target", self.target)
            if msg["state"] == "lobby":
                self.mode = "lobby"
                self.countdown = None
            if self.mode != "game":
                self.full = True
        elif t in ("round_start", "snapshot"):
            self.load_round(msg)
            self.mode = "game"
            self.notice = None
            self.speed = 1
            self.banner = None
            self.countdown = None
            self.stats = {}
            self.full = True
        elif t == "countdown":
            self.full = True
            self.countdown = msg["n"]
            if msg["n"] == 0:
                self.banner = ("GO!", time.monotonic() + 0.7, None)
                self.countdown = None
        elif t == "tick":
            self.apply_tick(msg)
        elif t == "speed":
            self.speed = msg.get("x", 1)
            self.flash = (f"Go! Go! Go! Bots at {self.speed}x speed",
                          time.monotonic() + 2.5)
            self.dirty = True
        elif t == "net":
            self.netinfo = msg
            if "stats" in msg:
                self.stats = msg["stats"]
        elif t == "round_end":
            self.full = True
            self.scores = {int(k): v for k, v in msg["scores"].items()}
            self.stats = msg.get("stats", self.stats)
            w = msg.get("winner")
            text = f"{msg['name']} wins the round!" if w else "Draw - everybody crashed!"
            self.banner = (text, time.monotonic() + 3.0, w)
        elif t == "match_end":
            self.full = True
            self.scores = {int(k): v for k, v in msg["scores"].items()}
            self.banner = (f"*** {msg['name']} WINS THE MATCH ***",
                           time.monotonic() + 6.0, msg.get("winner"))
        elif t == "_closed":
            self.quit_reason = "Connection to the host was closed."

    def load_round(self, msg):
        self.w, self.h = msg["w"], msg["h"]
        self.scores = {int(k): v for k, v in msg.get("scores", {}).items()}
        self.target = msg.get("target", self.target)
        self.cycles = {}
        self.cells = {}
        self.pickup = tuple(msg["pickup"]) if msg.get("pickup") else None
        for d in msg["cycles"]:
            cv = CycleView(d)
            self.cycles[cv.id] = cv
            trail = cv.trail
            for i, p in enumerate(trail):
                came = direction_between(trail[i - 1], p) if i > 0 else None
                out = direction_between(p, trail[i + 1]) if i + 1 < len(trail) else None
                if i == 0 and out is None:
                    out = cv.start_dir
                self.cells[p] = (cv.id, trail_glyph(came, out, self.G))

    def apply_tick(self, msg):
        self.dirty = True
        dc = self.dirty_cells
        for cid, x, y in msg["moves"]:
            cv = self.cycles.get(cid)
            if cv is None:
                continue
            prev = cv.trail[-1]
            d = direction_between(prev, (x, y))
            came = direction_between(cv.trail[-2], prev) if len(cv.trail) > 1 else None
            self.cells[prev] = (cid, trail_glyph(came, d, self.G))
            cv.trail.append((x, y))
            self.cells[(x, y)] = (cid, self.G["head"])
            dc.add(prev)
            dc.add((x, y))
        cleared = set(msg.get("cleared", []))
        for cid in msg["deaths"]:
            if cid in self.cycles:
                self.cycles[cid].alive = False
                if cid not in cleared:
                    self.full = True     # its whole trail is redrawn dimmed
        for k, cause in msg.get("causes", {}).items():
            cv = self.cycles.get(int(k))
            who = "You" if int(k) == self.slot else (cv.name if cv else "?")
            self.flash = (f"{who} {self.describe_cause(cause)}", time.monotonic() + 2.0)
        if cleared:
            dc.update(p for p, v in self.cells.items() if v[0] in cleared)
            self.cells = {p: v for p, v in self.cells.items() if v[0] not in cleared}
            for cid in cleared:
                if cid in self.cycles:
                    self.cycles[cid].trail = []
        p = msg.get("pickup")
        p = tuple(p) if p else None
        if p != self.pickup:
            if self.pickup:
                dc.add(self.pickup)
            if p:
                dc.add(p)
            self.pickup = p
        for cid in msg.get("picked", []):
            cv = self.cycles.get(cid)
            who = "You" if cid == self.slot else (cv.name if cv else "?")
            self.flash = (f"{who} grabbed the boost!", time.monotonic() + 1.5)
        for k, (b, on) in msg.get("boost", {}).items():
            cv = self.cycles.get(int(k))
            if cv:
                cv.boost, cv.boosting = b, on

    def describe_cause(self, cause):
        if cause == "wall":
            return "hit the wall"
        if cause == "head-on":
            return "crashed head-on"
        if cause == "own":
            return "hit their own trail"
        if cause == "left":
            return "disconnected"
        if cause and cause.startswith("trail:"):
            oid = int(cause.split(":")[1])
            cv = self.cycles.get(oid)
            other = "your" if oid == self.slot else (f"{cv.name}'s" if cv else "a")
            return f"hit {other} trail"
        return "crashed"

    def tick_rates(self):
        """Recompute this client's traffic rates (call about once a second)."""
        now = time.monotonic()
        counts = (self.net.rx_bytes, self.net.rx_msgs, self.net.tx_bytes, self.net.tx_msgs)
        if self._rate_mark is not None:
            t0, c0 = self._rate_mark
            dt = max(1e-6, now - t0)
            self.rates = tuple((a - b) / dt for a, b in zip(counts, c0))
        self._rate_mark = (now, counts)
        self.panel_due = True

    # --- input --------------------------------------------------------
    def is_host(self):
        return self.lobby is not None and self.lobby.get("host") == self.me

    def only_bots_left(self):
        """Every rider still alive is a bot (judged from the lobby's slot list)."""
        if self.mode != "game" or not self.lobby:
            return False
        kinds = {s["id"]: s["kind"] for s in self.lobby.get("slots", [])}
        alive = [cid for cid, cv in self.cycles.items() if cv.alive]
        return bool(alive) and all(kinds.get(cid) == "bot" for cid in alive)

    def can_fast_forward(self):
        return self.is_host() and self.speed == 1 and self.only_bots_left()

    def on_g(self):
        """Three g's within GGG_WINDOW seconds asks the server to speed up."""
        now = time.monotonic()
        self.g_presses = [t for t in self.g_presses if now - t <= GGG_WINDOW] + [now]
        if len(self.g_presses) >= 3:
            self.g_presses = []
            if self.can_fast_forward():
                self.net.send({"t": "speedup"})

    def on_key(self, key):
        if key in (9, curses.KEY_BTAB, ord("i"), ord("I"), ord("f"), ord("F"),
                   ord("z"), ord("Z")):
            self.full = True
        if key in (ord("q"), ord("Q")):
            self.quit_reason = "You left the game."
            return
        if key == 9:   # Tab
            self.view = (self.view + 1) % len(VIEWS)
            return
        if key == curses.KEY_BTAB:
            self.view = (self.view - 1) % len(VIEWS)
            return
        if key in (ord("i"), ord("I")):
            self.info_full = not self.info_full
            return
        if VIEWS[self.view] == "packets":
            if key in (ord("f"), ord("F")):
                self.packet_filter = (self.packet_filter + 1) % len(PACKET_FILTERS)
                return
            if key in (ord("z"), ord("Z")):
                self.frozen_log = None if self.frozen_log is not None else self.net.log_snapshot()
                return
        if self.mode == "game":
            if key in (ord("g"), ord("G")):
                self.on_g()
                return
            if self.slot is None:
                return
            if key in KEYMAP:
                self.net.send({"t": "input", "dir": KEYMAP[key]})
            elif key == ord(" "):
                self.net.send({"t": "boost"})
            return
        if self.mode == "lobby" and self.is_host() and self.lobby["state"] == "lobby":
            if key in (ord("b"), ord("B")):
                self.net.send({"t": "fill_bots", "difficulty": "medium"})
            elif ord("1") <= key <= ord("4"):
                self.net.send({"t": "cycle_slot", "slot": key - ord("0")})
            elif key in (ord("t"), ord("T")):
                self.net.send({"t": "toggle", "setting": "vanish"})
            elif key in (ord("p"), ord("P")):
                self.net.send({"t": "toggle", "setting": "pickups"})
            elif key in (ord("+"), ord("=")):
                self.net.send({"t": "set_target", "n": self.target + 1})
            elif key in (ord("-"), ord("_")):
                self.net.send({"t": "set_target", "n": self.target - 1})
            elif key in (10, 13, curses.KEY_ENTER):
                self.net.send({"t": "start"})


# --- drawing primitives -----------------------------------------------------

def safe_addstr(win, y, x, text, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    if x < 0:
        text = text[-x:]
        x = 0
    text = text[: max(0, w - x)]
    if y == h - 1 and x + len(text) >= w:
        text = text[: w - x - 1]
    if text:
        try:
            win.addstr(y, x, text, attr)
        except curses.error:
            pass


def center(win, y, text, attr=0, x0=0, width=None):
    if width is None:
        width = win.getmaxyx()[1] - x0
    safe_addstr(win, y, x0 + max(0, (width - len(text)) // 2), text, attr)


def draw_box(win, y, x, h, w, G, attr=0, title=None):
    tl, hz, tr, vt, bl, br = G["wall"]
    safe_addstr(win, y, x, tl + hz * (w - 2) + tr, attr)
    for r in range(1, h - 1):
        safe_addstr(win, y + r, x, vt, attr)
        safe_addstr(win, y + r, x + w - 1, vt, attr)
    safe_addstr(win, y + h - 1, x, bl + hz * (w - 2) + br, attr)
    if title:
        safe_addstr(win, y, x + 2, title[: w - 4], attr | curses.A_BOLD)


# --- info panel ---------------------------------------------------------------

def slot_attr(slot):
    return curses.color_pair(slot) if slot else 0


def net_lines(cl, width):
    B = curses.A_BOLD
    out = []
    ni = cl.netinfo
    if ni:
        s = ni["server"]
        out.append(("SERVER", B))
        out.append((f" {s['ip']}:{s['port']}  {s['hostname']}", 0))
        out.append((f" up {fmt_dur(s['up_s'])}  tick {s['tick_hz']}/{s['target_hz']} Hz", 0))
    out.append(("THIS CLIENT", B))
    lip, lport = cl.net.local
    loop = "  (loopback)" if str(lip).startswith("127.") else ""
    out.append((f" local  {lip}:{lport}{loop}", 0))
    if cl.seen_as:
        out.append((f" server sees {cl.seen_as[0]}:{cl.seen_as[1]}", 0))
    out.append((f" ping {fmt_ms(cl.net.rtt)}  jitter {fmt_ms(cl.net.jitter)}", 0))
    if not ni:
        out.append(("waiting for the first report" + cl.G["ellipsis"], curses.A_DIM))
        return out
    out.append(("CONNECTIONS", B))
    conns = sorted(ni["conns"], key=lambda c: (c["slot"] is None, c["slot"] or 0, c["id"]))
    for c in conns:
        label = str(c["slot"]) if c["slot"] else "S"
        tags = (" host" if c["host"] else "") + (" (you)" if c["id"] == cl.me else "")
        attr = slot_attr(c["slot"]) | B
        out.append((f"{label} {c['name'][:12]}{tags}", attr))
        out.append((f"   {c['ip']}:{c['port']}", slot_attr(c["slot"])))
        out.append((f"   mac {c['mac']}", slot_attr(c["slot"])))
        out.append((f"   ping {fmt_ms(c['rtt'])}  {c['hostname'][:18]}", slot_attr(c["slot"])))
    return out


def traffic_lines(cl, width):
    B = curses.A_BOLD
    n = cl.net
    rxb, rxm, txb, txm = cl.rates
    avg_in = n.rx_bytes / n.rx_msgs if n.rx_msgs else 0
    avg_out = n.tx_bytes / n.tx_msgs if n.tx_msgs else 0
    row = lambda label, a, b: (f" {label:<10}{a:>12}{b:>12}", 0)
    out = [("THIS CLIENT", B),
           (f" {'':<10}{'received':>12}{'sent':>12}", curses.A_DIM),
           row("msgs/s", f"{rxm:.1f}", f"{txm:.1f}"),
           row("bytes/s", fmt_bytes(rxb), fmt_bytes(txb)),
           row("avg msg", fmt_bytes(avg_in), fmt_bytes(avg_out)),
           row("total", fmt_bytes(n.rx_bytes), fmt_bytes(n.tx_bytes)),
           row("messages", str(n.rx_msgs), str(n.tx_msgs)),
           ("", 0)]
    ni = cl.netinfo
    if ni:
        out.append(("SERVER, PER CONNECTION (per second)", B))
        out.append((f" {'':<12}{'to them':>11}{'from them':>11}", curses.A_DIM))
        conns = sorted(ni["conns"], key=lambda c: (c["slot"] is None, c["slot"] or 0))
        for c in conns:
            label = str(c["slot"]) if c["slot"] else "S"
            r = c["rates"]
            out.append((f" {label} {c['name'][:10]:<10}{fmt_bytes(r[0]):>11}{fmt_bytes(r[2]):>11}",
                        slot_attr(c["slot"])))
        s = ni["server"]
        budget = 1000 / s["target_hz"]
        out.append(("", 0))
        out.append((f" server: {s['tick_ms']:.1f} ms work per {budget:.0f} ms tick", 0))
    return out


def packet_lines(cl, width, height):
    G = cl.G
    log = cl.frozen_log if cl.frozen_log is not None else cl.net.log_snapshot()
    flt = PACKET_FILTERS[cl.packet_filter]
    if flt == "no ticks":
        log = [e for e in log if e[2] not in NOISY]
    elif flt == "sent only":
        log = [e for e in log if e[1] == "send"]
    state = "FROZEN" if cl.frozen_log is not None else "live"
    header = (f"[f] filter: {flt}   [z] {state}", curses.A_DIM)
    # Wide screens show one message per line; the narrow side panel wraps
    # each message onto up to 3 lines so the interesting part stays visible.
    max_lines = 1 if width >= 100 else 3
    entries = []
    budget = max(0, height - 1)
    for ts, direction, mtype, text in reversed(log):
        if budget <= 0:
            break
        arrow = G["send"] if direction == "send" else G["recv"]
        stamp = time.strftime("%S", time.localtime(ts)) + f".{int(ts * 10) % 10}"
        line = f"{stamp} {arrow} {text}"
        chunks = [line[i:i + width] for i in range(0, len(line), width)] or [""]
        if len(chunks) > max_lines:
            chunks = chunks[:max_lines]
            chunks[-1] = chunks[-1][: width - len(G["ellipsis"])] + G["ellipsis"]
        chunks = chunks[-budget:]
        attr = curses.A_BOLD if direction == "send" else (curses.A_DIM if mtype in NOISY else 0)
        entries.append([(c, attr) for c in chunks])
        budget -= len(chunks)
    out = [header]
    for e in reversed(entries):
        out.extend(e)
    return out


def stats_lines(cl, width):
    B = curses.A_BOLD
    if not cl.stats:
        return [("Stats appear once a round starts.", curses.A_DIM)]
    out = [("THIS ROUND", B),
           (f" {'rider':<10}{'dist':>5}{'turns':>6}{'boost':>6}{'pick':>5}{'time':>6}", curses.A_DIM)]
    for k in sorted(cl.stats, key=int):
        st = cl.stats[k]
        cid = int(k)
        cv = cl.cycles.get(cid)
        name = cv.name if cv else k
        out.append((f" {name[:10]:<10}{st['dist']:>5}{st['turns']:>6}{st['boost_s']:>5.1f}s"
                    f"{st['pickups']:>5}{st['time_s']:>5.0f}s", slot_attr(cid) | B))
        status = cl.describe_cause(st["cause"]) if st["cause"] else "still riding"
        out.append((f"   {status}", slot_attr(cid)))
    out.append(("", 0))
    out.append((" dist = cells ridden, time = seconds alive", curses.A_DIM))
    return out


def draw_panel(win, cl, y, x, h, w):
    view = VIEWS[cl.view]
    draw_box(win, y, x, h, w, cl.G, curses.color_pair(WALL_PAIR),
             title=f" {view.upper()} {cl.G['sep']} Tab: next {cl.G['sep']} "
                   f"i: {'back' if cl.info_full else 'full'} ")
    iw, ih = w - 2, h - 2
    if view == "network":
        lines = net_lines(cl, iw)
    elif view == "traffic":
        lines = traffic_lines(cl, iw)
    elif view == "packets":
        lines = packet_lines(cl, iw, ih)
    else:
        lines = stats_lines(cl, iw)
    # Pad every row so the panel can be redrawn in place without erasing
    # the screen; curses then only sends the characters that changed.
    for i in range(ih):
        text, attr = lines[i] if i < len(lines) else ("", 0)
        safe_addstr(win, y + 1 + i, x + 1, text[:iw].ljust(iw), attr)


def draw_full_info(win, cl):
    win.erase()
    rows, cols = win.getmaxyx()
    draw_panel(win, cl, 0, 0, rows - 1, cols)
    safe_addstr(win, rows - 1, 1, "[i] back   [Tab] next view   [q] quit", curses.A_DIM)


# --- screens --------------------------------------------------------------------

def draw_lobby(win, cl):
    win.erase()
    rows, cols = win.getmaxyx()
    G = cl.G
    show_panel = cols >= LOBBY_MIN_W + PANEL_W + 1 and rows >= 16
    lw = cols - (PANEL_W + 2 if show_panel else 0)
    if show_panel:
        draw_panel(win, cl, 0, lw + 1, rows - 1, PANEL_W)
    title_attr = curses.color_pair(TITLE_PAIR) | curses.A_BOLD
    for i, line in enumerate(G["title"]):
        center(win, 1 + i, line, title_attr, 0, lw)
    lob = cl.lobby
    row = 2 + len(G["title"])
    if lob is None:
        center(win, row + 1, "Connecting" + G["ellipsis"], 0, 0, lw)
        return
    if lob["state"] == "playing":
        center(win, row, "A match is in progress - you'll join the next one.",
               curses.A_DIM, 0, lw)
    elif cl.notice:
        center(win, row, cl.notice, curses.color_pair(2) | curses.A_BOLD, 0, lw)
    row += 2
    center(win, row, f"Others join with this IP address:  {lob['ip']}"
           + ("" if lob["port"] == protocol.DEFAULT_PORT else f"   (port {lob['port']})"),
           curses.A_BOLD, 0, lw)
    row += 2
    center(win, row, f"{G['rule'] * 3} RIDERS {G['rule'] * 3}", curses.A_BOLD, 0, lw)
    row += 1
    for s in lob["slots"]:
        sid = s["id"]
        if s["kind"] == "human":
            who = s["name"]
        elif s["kind"] == "bot":
            who = f"[bot {G['sep']} {s['difficulty']}]"
        else:
            who = f"{G['sep']} empty {G['sep']}"
        term = f"{s['term'][0]}x{s['term'][1]}" if s.get("term") else ""
        mark = "  " + G["you"] if sid == cl.slot else ""
        line = f" {sid}  {COLOR_NAMES[sid]:<8} {who:<20}{term:>8}{mark}"
        attr = curses.color_pair(sid) | (curses.A_BOLD if s["kind"] != "empty" else curses.A_DIM)
        safe_addstr(win, row, max(0, (lw - 50) // 2), line, attr)
        row += 1
    row += 1
    aw, ah = lob.get("arena", (0, 0))
    fit = "auto-fit to the smallest screen" if lob.get("auto") else "fixed by host"
    center(win, row, f"Arena {aw}x{ah} ({fit})   {G['sep']}   spectators: {lob['spectators']}",
           0, 0, lw)
    row += 1
    onoff = lambda v: "ON " if v else "OFF"
    center(win, row, f"First to {lob['target']}   {G['sep']}   vanishing trails: "
                     f"{onoff(lob.get('vanish'))}  {G['sep']}  boost pickup: "
                     f"{onoff(lob.get('pickups'))}", 0, 0, lw)
    row += 2
    if cl.slot is None:
        center(win, row, "You are spectating.", curses.A_DIM, 0, lw)
        row += 1
    if cl.is_host():
        for line in ("[b] fill empty slots with bots   [1-4] slot: empty/easy/medium/hard",
                     "[t] vanishing trails   [p] boost pickup   [+/-] rounds to win",
                     "[Enter] start match   [q] quit"):
            center(win, row, line, 0, 0, lw)
            row += 1
    else:
        center(win, row, "Waiting for the host to start" + G["ellipsis"] + "   [q] quit",
               curses.A_DIM, 0, lw)
        row += 1
    row += 1
    center(win, row, f"Steer: arrows/WASD {G['sep']} boost: SPACE {G['sep']} grab "
                     f"{G['pickup']} to refill", curses.A_DIM, 0, lw)
    row += 1
    center(win, row, "[Tab] info views   [i] full-screen info", curses.A_DIM, 0, lw)


def game_layout(win, cl):
    rows, cols = win.getmaxyx()
    bw, bh = cl.w + 2, cl.h + 2
    if rows < cl.h + 4 or cols < bw:
        return {"small": True, "rows": rows, "cols": cols, "bw": bw, "need_r": cl.h + 4}
    show_panel = cols >= bw + 1 + PANEL_W
    total_w = bw + (1 + PANEL_W if show_panel else 0)
    return {"small": False, "ox": (cols - total_w) // 2, "oy": 1, "bw": bw, "bh": bh,
            "panel": show_panel}


def cell_look(cl, x, y):
    """Glyph and attribute for one arena cell."""
    G = cl.G
    hit = cl.cells.get((x, y))
    if hit:
        cid, glyph = hit
        cv = cl.cycles.get(cid)
        attr = curses.color_pair(cid)
        if cv and not cv.alive:
            attr |= curses.A_DIM
        elif glyph == G["head"]:
            attr |= curses.A_BOLD
        return glyph, attr
    if cl.pickup == (x, y):
        return G["pickup"], curses.color_pair(PICKUP_PAIR) | curses.A_BOLD
    return " ", 0


def draw_header(win, cl, L):
    G = cl.G
    ox, bw = L["ox"], L["bw"]
    me = f"you are {COLOR_NAMES[cl.slot]}" if cl.slot in cl.cycles else "spectating"
    title = f" LIGHT CYCLES {G['sep']} first to {cl.target} {G['sep']} {me}"
    safe_addstr(win, 0, ox, title.ljust(bw), curses.color_pair(TITLE_PAIR) | curses.A_BOLD)
    if cl.flash and time.monotonic() < cl.flash[1]:
        text = cl.flash[0][: max(0, bw - 46)]
        safe_addstr(win, 0, ox + bw - len(text) - 1, text, curses.A_BOLD)
    elif cl.can_fast_forward():
        text = "[ggg] Go! Go! Go!"
        if len(text) > bw - len(title) - 2:
            text = "[ggg]"       # narrow arena: just the key hint
        safe_addstr(win, 0, ox + bw - len(text) - 1, text,
                    curses.color_pair(TITLE_PAIR) | curses.A_BOLD)


HUD_NAME_MAX = 10   # fits every bot name ("Andromache")
HUD_NAME_MIN = 5
HUD_ENTRY_EXTRA = 10  # score (2) + space + boost bar (5) + status + gap


def hud_name_width(names, avail):
    """Name column width: as long as the longest name, if the row has room."""
    if not names:
        return HUD_NAME_MIN
    fit = avail // len(names) - HUD_ENTRY_EXTRA
    want = min(HUD_NAME_MAX, max(len(n) for n in names))
    return max(HUD_NAME_MIN, min(want, fit))


def draw_hud(win, cl, L):
    G = cl.G
    ox, bw = L["ox"], L["bw"]
    hud_y = L["oy"] + L["bh"]
    safe_addstr(win, hud_y, ox, " " * bw)
    x = ox
    full, empty = G["bar"]
    avail = bw if L["panel"] else bw - 8   # leave room for "[i]nfo"
    nw = hud_name_width([cv.name for cv in cl.cycles.values()], avail)
    for cid in sorted(cl.cycles):
        cv = cl.cycles[cid]
        bar_len = 5
        if cv.alive:
            filled = int(round(bar_len * cv.boost / BOOST_MAX))
            bar = full * filled + empty * (bar_len - filled)
            status = G["boosting"] if cv.boosting else " "
        else:
            bar, status = " " * bar_len, " "   # dead riders lose their meter entirely
        text = f"{cv.name[:nw]:<{nw}}{cl.scores.get(cid, 0):>2} {bar}{status}"
        attr = curses.color_pair(cid) | (curses.A_DIM if not cv.alive else curses.A_BOLD)
        if cid == cl.slot:
            attr |= curses.A_UNDERLINE
        safe_addstr(win, hud_y, x, text, attr)
        x += len(text) + 1
    if not L["panel"]:
        safe_addstr(win, hud_y, ox + bw - 7, "[i]nfo", curses.A_DIM)


def draw_overlays(win, cl, L):
    ox, bw = L["ox"], L["bw"]
    mid_y = L["oy"] + 1 + cl.h // 2
    if cl.countdown:
        center(win, mid_y, f"  {cl.countdown}  ", curses.A_BOLD | curses.A_REVERSE, ox, bw)
        if cl.slot in cl.cycles:
            center(win, mid_y + 2, f" You are {COLOR_NAMES[cl.slot].upper()} ",
                   curses.color_pair(cl.slot) | curses.A_BOLD | curses.A_REVERSE, ox, bw)
    if cl.banner and time.monotonic() < cl.banner[1]:
        text, _, color = cl.banner
        attr = curses.A_BOLD | curses.A_REVERSE
        if color:
            attr |= curses.color_pair(color)
        center(win, mid_y, f"  {text}  ", attr, ox, bw)


def draw_game_full(win, cl):
    """Redraw everything. Used when the round starts, the layout changes,
    or an overlay disappears."""
    win.erase()
    L = cl.layout = game_layout(win, cl)
    if L["small"]:
        rows = L["rows"]
        center(win, rows // 2 - 1, "Terminal too small!", curses.A_BOLD)
        center(win, rows // 2, f"Need {L['bw']}x{L['need_r']}, have {L['cols']}x{rows}.")
        center(win, rows // 2 + 1, "Press i for the info screen.", curses.A_DIM)
        return
    ox, oy = L["ox"], L["oy"]
    draw_header(win, cl, L)
    draw_box(win, oy, ox, L["bh"], L["bw"], cl.G, curses.color_pair(WALL_PAIR))
    if L["panel"]:
        draw_panel(win, cl, oy, ox + L["bw"] + 1, L["bh"], PANEL_W)
    for (x, y) in cl.cells:
        glyph, attr = cell_look(cl, x, y)
        safe_addstr(win, oy + 1 + y, ox + 1 + x, glyph, attr)
    if cl.pickup:
        glyph, attr = cell_look(cl, *cl.pickup)
        safe_addstr(win, oy + 1 + cl.pickup[1], ox + 1 + cl.pickup[0], glyph, attr)
    draw_hud(win, cl, L)
    draw_overlays(win, cl, L)


def draw_game_update(win, cl, with_panel):
    """Redraw only what changed since the last frame: a handful of arena
    cells per tick, the header and HUD lines, and (when due) the panel."""
    L = cl.layout
    if L is None or L["small"]:
        return
    ox, oy = L["ox"], L["oy"]
    for (x, y) in cl.dirty_cells:
        glyph, attr = cell_look(cl, x, y)
        safe_addstr(win, oy + 1 + y, ox + 1 + x, glyph, attr)
    draw_header(win, cl, L)
    draw_hud(win, cl, L)
    if with_panel and L["panel"]:
        draw_panel(win, cl, oy, ox + L["bw"] + 1, L["bh"], PANEL_W)
    draw_overlays(win, cl, L)


def init_colors():
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    for cid, col in CURSES_COLORS.items():
        curses.init_pair(cid, col, bg)
    curses.init_pair(WALL_PAIR, curses.COLOR_BLUE, bg)
    curses.init_pair(TITLE_PAIR, curses.COLOR_CYAN, bg)
    curses.init_pair(PICKUP_PAIR, curses.COLOR_WHITE, bg)


def run_ui(stdscr, cl):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.nodelay(True)
    stdscr.keypad(True)
    init_colors()
    rows, cols = stdscr.getmaxyx()
    cl.start((cols, rows))
    last_panel = 0.0
    next_second = time.monotonic()
    while cl.quit_reason is None:
        # drain network
        try:
            while True:
                cl.handle(cl.net.inbox.get_nowait())
        except queue.Empty:
            pass
        # keys
        while True:
            key = stdscr.getch()
            if key == -1:
                break
            if key == curses.KEY_RESIZE:
                rows, cols = stdscr.getmaxyx()
                cl.net.send({"t": "term", "cols": cols, "rows": rows})
                cl.full = True
                continue
            cl.on_key(key)
        now = time.monotonic()
        if now >= next_second:
            next_second = now + 1.0
            cl.net.ping()
            cl.tick_rates()
        if cl.flash and now >= cl.flash[1]:
            cl.flash = None
            cl.dirty = True
        if cl.banner and now >= cl.banner[1]:
            cl.banner = None
            cl.full = True
        if cl.frozen_log is not None and VIEWS[cl.view] == "packets":
            cl.panel_due = False     # frozen: nothing new to show
        panel_ready = cl.panel_due and now - last_panel >= PANEL_INTERVAL
        drew = False
        if cl.info_full or cl.mode != "game":
            # Lobby and full-screen info are simple screens: redraw them whole,
            # but limit panel-only changes to PANEL_INTERVAL.
            if cl.full or panel_ready:
                if cl.info_full:
                    draw_full_info(stdscr, cl)
                else:
                    draw_lobby(stdscr, cl)
                drew = True
                cl.layout = None
                last_panel = now
                cl.panel_due = False
        elif cl.full:
            draw_game_full(stdscr, cl)
            drew = True
            last_panel = now
            cl.panel_due = False
        elif cl.dirty or cl.dirty_cells or panel_ready:
            draw_game_update(stdscr, cl, panel_ready)
            drew = True
            if panel_ready:
                last_panel = now
                cl.panel_due = False
        if drew:
            stdscr.refresh()
            cl.full = cl.dirty = False
            cl.dirty_cells.clear()
        time.sleep(0.005)


def play(host, port, name, spectate=False, token=None, glyph_set="auto"):
    locale.setlocale(locale.LC_ALL, "")
    try:
        net = Net(host, port)
    except OSError as e:
        return f"Could not connect to {host}:{port} - {e}"
    cl = Client(net, name, spectate=spectate, token=token, glyph_set=glyph_set)
    try:
        curses.wrapper(run_ui, cl)
    except KeyboardInterrupt:
        cl.quit_reason = "Interrupted."
    finally:
        net.close()
    return cl.quit_reason
