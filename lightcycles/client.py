"""Curses client: connects to a server, draws the lobby and arena, sends input."""

import curses
import locale
import queue
import socket
import threading
import time

from . import protocol
from .game import BOOST_MAX, DIRS, OPPOSITE

COLOR_NAMES = {1: "cyan", 2: "yellow", 3: "magenta", 4: "green"}
CURSES_COLORS = {1: curses.COLOR_CYAN, 2: curses.COLOR_YELLOW,
                 3: curses.COLOR_MAGENTA, 4: curses.COLOR_GREEN}
WALL_PAIR = 5
TITLE_PAIR = 6
PICKUP_PAIR = 7
PICKUP = "◆"

# sides a trail cell connects to -> box-drawing glyph
GLYPHS = {
    frozenset("LR"): "─", frozenset("UD"): "│",
    frozenset("DR"): "┌", frozenset("DL"): "┐",
    frozenset("UR"): "└", frozenset("UL"): "┘",
}
HEAD = "█"

KEYMAP = {
    curses.KEY_UP: "U", curses.KEY_DOWN: "D", curses.KEY_LEFT: "L", curses.KEY_RIGHT: "R",
    ord("w"): "U", ord("s"): "D", ord("a"): "L", ord("d"): "R",
    ord("W"): "U", ord("S"): "D", ord("A"): "L", ord("D"): "R",
}

TITLE = [
    "╦  ╦╔═╗╦ ╦╔╦╗  ╔═╗╦ ╦╔═╗╦  ╔═╗╔═╗",
    "║  ║║ ╦╠═╣ ║   ║  ╚╦╝║  ║  ║╣ ╚═╗",
    "╩═╝╩╚═╝╩ ╩ ╩   ╚═╝ ╩ ╚═╝╩═╝╚═╝╚═╝",
]


def direction_between(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    for d, v in DIRS.items():
        if v == (dx, dy):
            return d
    return None


def trail_glyph(came_in, going_out):
    """came_in: direction travelled to reach the cell; going_out: direction leaving."""
    if came_in is None:
        came_in = going_out
    if going_out is None:
        going_out = came_in
    if came_in is None:
        return HEAD
    return GLYPHS.get(frozenset((OPPOSITE[came_in], going_out)), "+")


class Net:
    """Socket wrapper: background reader thread, thread-safe send."""

    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(None)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.inbox = queue.Queue()
        self.lock = threading.Lock()
        self.closed = False
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        buf = protocol.LineBuffer()
        try:
            while True:
                data = self.sock.recv(65536)
                if not data:
                    break
                for msg in buf.feed(data):
                    self.inbox.put(msg)
        except (OSError, ValueError):
            pass
        self.inbox.put({"t": "_closed"})

    def send(self, msg):
        if self.closed:
            return
        try:
            with self.lock:
                self.sock.sendall(protocol.encode(msg))
        except OSError:
            self.closed = True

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
    def __init__(self, net, name, spectate=False, token=None):
        self.net = net
        self.name = name
        self.spectate = spectate
        self.token = token
        self.me = None
        self.slot = None
        self.lobby = None
        self.mode = "connecting"     # connecting | lobby | game
        self.w = self.h = 0
        self.cycles = {}
        self.cells = {}              # (x, y) -> (owner, glyph)
        self.scores = {}
        self.target = 5
        self.countdown = None
        self.pickup = None           # (x, y) of the boost pickup, if any
        self.flash = None            # (text, until) small HUD notice
        self.banner = None           # (text, until_time, color_id)
        self.quit_reason = None
        self.dirty = True

    # --- network messages ---------------------------------------------
    def start(self):
        hello = {"t": "hello", "name": self.name, "spectate": self.spectate}
        if self.token:
            hello["token"] = self.token
        self.net.send(hello)

    def handle(self, msg):
        t = msg["t"]
        self.dirty = True
        if t == "welcome":
            self.me = msg["you"]
            self.slot = msg.get("slot")
            self.w, self.h = msg["w"], msg["h"]
            self.mode = "lobby"
        elif t == "role":
            self.slot = msg.get("slot")
        elif t == "lobby":
            self.lobby = msg
            self.target = msg.get("target", self.target)
            if msg["state"] == "lobby":
                self.mode = "lobby"
                self.countdown = None
        elif t in ("round_start", "snapshot"):
            self.load_round(msg)
            self.mode = "game"
            self.banner = None
            self.countdown = None
        elif t == "countdown":
            self.countdown = msg["n"]
            if msg["n"] == 0:
                self.banner = ("GO!", time.monotonic() + 0.7, None)
                self.countdown = None
        elif t == "tick":
            self.apply_tick(msg)
        elif t == "round_end":
            self.scores = {int(k): v for k, v in msg["scores"].items()}
            w = msg.get("winner")
            text = f"{msg['name']} wins the round!" if w else "Draw — everybody crashed!"
            self.banner = (text, time.monotonic() + 3.0, w)
        elif t == "match_end":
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
                self.cells[p] = (cv.id, trail_glyph(came, out))

    def apply_tick(self, msg):
        for cid, x, y in msg["moves"]:
            cv = self.cycles.get(cid)
            if cv is None:
                continue
            prev = cv.trail[-1]
            d = direction_between(prev, (x, y))
            came = direction_between(cv.trail[-2], prev) if len(cv.trail) > 1 else None
            self.cells[prev] = (cid, trail_glyph(came, d))
            cv.trail.append((x, y))
            self.cells[(x, y)] = (cid, HEAD)
        for cid in msg["deaths"]:
            if cid in self.cycles:
                self.cycles[cid].alive = False
        cleared = set(msg.get("cleared", []))
        if cleared:
            self.cells = {p: v for p, v in self.cells.items() if v[0] not in cleared}
            for cid in cleared:
                if cid in self.cycles:
                    self.cycles[cid].trail = []
        p = msg.get("pickup")
        self.pickup = tuple(p) if p else None
        for cid in msg.get("picked", []):
            cv = self.cycles.get(cid)
            who = "You" if cid == self.slot else (cv.name if cv else "?")
            self.flash = (f"⚡ {who} grabbed the boost!", time.monotonic() + 1.5)
        for k, (b, on) in msg.get("boost", {}).items():
            cv = self.cycles.get(int(k))
            if cv:
                cv.boost, cv.boosting = b, on

    # --- input --------------------------------------------------------
    def is_host(self):
        return self.lobby is not None and self.lobby.get("host") == self.me

    def on_key(self, key):
        if key in (ord("q"), ord("Q")):
            self.quit_reason = "You left the game."
            return
        if self.mode == "game":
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


# --- drawing --------------------------------------------------------------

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


def center(win, y, text, attr=0):
    _, w = win.getmaxyx()
    safe_addstr(win, y, max(0, (w - len(text)) // 2), text, attr)


def draw_lobby(win, cl):
    win.erase()
    lob = cl.lobby
    title_attr = curses.color_pair(TITLE_PAIR) | curses.A_BOLD
    for i, line in enumerate(TITLE):
        center(win, 1 + i, line, title_attr)
    if lob is None:
        center(win, 6, "Connecting…")
        return
    row = 5
    if lob["state"] == "playing":
        center(win, row, "A match is in progress — you'll join the next one.", curses.A_DIM)
    row += 2
    center(win, row, "─── RIDERS ───", curses.A_BOLD)
    row += 1
    for s in lob["slots"]:
        sid = s["id"]
        if s["kind"] == "human":
            who = s["name"]
        elif s["kind"] == "bot":
            who = f"[bot · {s['difficulty']}]"
        else:
            who = "· empty ·"
        mark = "  ◀ you" if sid == cl.slot else ""
        line = f" {sid}  {COLOR_NAMES[sid]:<8} {who:<22}{mark}"
        attr = curses.color_pair(sid) | (curses.A_BOLD if s["kind"] != "empty" else curses.A_DIM)
        safe_addstr(win, row, max(0, (win.getmaxyx()[1] - 44) // 2), line, attr)
        row += 1
    row += 1
    center(win, row, f"First to {lob['target']} round wins takes the match   ·   "
                     f"spectators: {lob['spectators']}")
    row += 1
    onoff = lambda v: "ON " if v else "OFF"
    center(win, row, f"Trails vanish on crash: {onoff(lob.get('vanish'))}   ·   "
                     f"Boost pickup: {onoff(lob.get('pickups'))}")
    row += 2
    if cl.slot is None:
        center(win, row, "You are spectating.", curses.A_DIM)
        row += 1
    if cl.is_host():
        center(win, row, f"Players join with:  python3 -m lightcycles join {lob['ip']}"
                         + ("" if lob["port"] == protocol.DEFAULT_PORT else f" --port {lob['port']}"),
               curses.A_BOLD)
        row += 2
        for line in ("[b] fill empty slots with bots    [1-4] cycle a slot: empty/easy/medium/hard",
                     "[t] vanishing trails  [p] boost pickup  [+/-] rounds to win",
                     "[Enter] start match    [q] quit"):
            center(win, row, line)
            row += 1
    else:
        center(win, row, "Waiting for the host to start…   [q] quit", curses.A_DIM)
        row += 1
    row += 1
    center(win, row, "Controls: arrows / WASD to steer · SPACE (hold) to boost · grab ◆ to refill", curses.A_DIM)


def needed_size(cl):
    return cl.h + 4, cl.w + 2


def draw_game(win, cl):
    win.erase()
    rows, cols = win.getmaxyx()
    need_r, need_c = needed_size(cl)
    if rows < need_r or cols < need_c:
        center(win, rows // 2 - 1, "Terminal too small!", curses.A_BOLD)
        center(win, rows // 2, f"Need {need_c}×{need_r}, have {cols}×{rows}. Please enlarge it.")
        return
    ox = (cols - need_c) // 2
    oy = 1
    # header
    me = f"you are {COLOR_NAMES[cl.slot]}" if cl.slot in cl.cycles else "spectating"
    safe_addstr(win, 0, ox, f" LIGHT CYCLES · first to {cl.target} · {me}",
                curses.color_pair(TITLE_PAIR) | curses.A_BOLD)
    # border
    wall = curses.color_pair(WALL_PAIR)
    safe_addstr(win, oy, ox, "╔" + "═" * cl.w + "╗", wall)
    for y in range(cl.h):
        safe_addstr(win, oy + 1 + y, ox, "║", wall)
        safe_addstr(win, oy + 1 + y, ox + cl.w + 1, "║", wall)
    safe_addstr(win, oy + cl.h + 1, ox, "╚" + "═" * cl.w + "╝", wall)
    # trails
    for (x, y), (cid, glyph) in cl.cells.items():
        cv = cl.cycles.get(cid)
        attr = curses.color_pair(cid)
        if cv and not cv.alive:
            attr |= curses.A_DIM
        elif glyph == HEAD:
            attr |= curses.A_BOLD
        safe_addstr(win, oy + 1 + y, ox + 1 + x, glyph, attr)
    if cl.pickup:
        px, py = cl.pickup
        safe_addstr(win, oy + 1 + py, ox + 1 + px, PICKUP,
                    curses.color_pair(PICKUP_PAIR) | curses.A_BOLD)
    # HUD
    hud_y = oy + cl.h + 2
    x = ox
    for cid in sorted(cl.cycles):
        cv = cl.cycles[cid]
        bar_len = 5
        filled = int(round(bar_len * cv.boost / BOOST_MAX))
        bar = "▮" * filled + "▯" * (bar_len - filled)
        status = "✖" if not cv.alive else ("»" if cv.boosting else " ")
        text = f"{cv.name[:7]:<7}{cl.scores.get(cid, 0):>2} {bar}{status}"
        attr = curses.color_pair(cid) | (curses.A_DIM if not cv.alive else curses.A_BOLD)
        if cid == cl.slot:
            attr |= curses.A_UNDERLINE
        safe_addstr(win, hud_y, x, text, attr)
        x += len(text) + 1
    if cl.flash and time.monotonic() < cl.flash[1]:
        text = cl.flash[0]
        safe_addstr(win, 0, ox + need_c - len(text) - 1, text, curses.A_BOLD)
    # overlays
    mid_y = oy + 1 + cl.h // 2
    if cl.countdown:
        center(win, mid_y, f"  {cl.countdown}  ", curses.A_BOLD | curses.A_REVERSE)
        if cl.slot in cl.cycles:
            center(win, mid_y + 2, f" You are {COLOR_NAMES[cl.slot].upper()} ",
                   curses.color_pair(cl.slot) | curses.A_BOLD | curses.A_REVERSE)
    if cl.banner and time.monotonic() < cl.banner[1]:
        text, _, color = cl.banner
        attr = curses.A_BOLD | curses.A_REVERSE
        if color:
            attr |= curses.color_pair(color)
        center(win, mid_y, f"  {text}  ", attr)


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
    curses.curs_set(0)
    stdscr.nodelay(True)
    stdscr.keypad(True)
    init_colors()
    cl.start()
    last_draw = 0.0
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
                cl.dirty = True
                continue
            cl.on_key(key)
        now = time.monotonic()
        if cl.flash and now >= cl.flash[1]:
            cl.flash = None
            cl.dirty = True
        if cl.banner and now >= cl.banner[1]:
            cl.banner = None
            cl.dirty = True
        if cl.dirty and now - last_draw >= 1 / 60:
            if cl.mode == "game":
                draw_game(stdscr, cl)
            else:
                draw_lobby(stdscr, cl)
            stdscr.refresh()
            cl.dirty = False
            last_draw = now
        time.sleep(0.005)


def play(host, port, name, spectate=False, token=None):
    locale.setlocale(locale.LC_ALL, "")
    try:
        net = Net(host, port)
    except OSError as e:
        return f"Could not connect to {host}:{port} — {e}"
    cl = Client(net, name, spectate=spectate, token=token)
    try:
        curses.wrapper(run_ui, cl)
    except KeyboardInterrupt:
        cl.quit_reason = "Interrupted."
    finally:
        net.close()
    return cl.quit_reason
