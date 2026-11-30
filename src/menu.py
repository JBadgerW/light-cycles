"""The launcher: a full-screen menu shown when you run ./lightcycles.

It collects the same options as the command line (`host`, `join`, `check`,
`bench`) and hands back the equivalent argument list, so the menu and the
command line always behave identically. The last choices are remembered in
~/.config/lightcycles/launcher.json.
"""

import curses
import json
import locale
import os
import shlex

from . import glyphs, protocol
from .bots import DIFFICULTIES
from .client import TITLE_PAIR, WALL_PAIR, center, draw_box, init_colors, safe_addstr

ERROR_PAIR = 8
MODES = ("join", "host", "check", "bench")
MODE_LABELS = {"join": "Join a game", "host": "Host a game",
               "check": "Check terminal", "bench": "Bot speed test"}
ARENAS = (("auto", "Auto-fit to screens"), ("40x16", "Small (40 x 16)"),
          ("70x28", "Medium (70 x 28)"), ("110x40", "Large (110 x 40)"))
LABEL_W = 22
BOX_MAX_W = 74
MIN_COLS = 60
SHORT_LABELS = {"join": "Join", "host": "Host", "check": "Check", "bench": "Speed test"}
NAME_MAX = 16
BACKSPACE = (curses.KEY_BACKSPACE, 127, 8)
ENTER = (curses.KEY_ENTER, 10, 13)


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "lightcycles", "launcher.json")


# --- fields -------------------------------------------------------------------

class TextField:
    def __init__(self, key, label, value="", max_len=NAME_MAX, help=""):
        self.key, self.label, self.help = key, label, help
        self.max_len = max_len
        self.text = str(value)[:max_len]
        self.pos = len(self.text)

    def allowed(self, ch):
        return ch.isprintable()

    def on_focus(self):
        self.pos = len(self.text)

    def handle(self, key):
        if isinstance(key, str):
            if len(key) == 1 and self.allowed(key):
                if len(self.text) < self.max_len:
                    self.text = self.text[:self.pos] + key + self.text[self.pos:]
                    self.pos += 1
                return True
            return False
        if key in BACKSPACE:
            if self.pos:
                self.text = self.text[:self.pos - 1] + self.text[self.pos:]
                self.pos -= 1
        elif key == curses.KEY_DC:
            self.text = self.text[:self.pos] + self.text[self.pos + 1:]
        elif key == curses.KEY_LEFT:
            self.pos = max(0, self.pos - 1)
        elif key == curses.KEY_RIGHT:
            self.pos = min(len(self.text), self.pos + 1)
        elif key in (curses.KEY_HOME, 1):        # Home, Ctrl-A
            self.pos = 0
        elif key in (curses.KEY_END, 5):         # End, Ctrl-E
            self.pos = len(self.text)
        elif key == 21:                          # Ctrl-U: clear
            self.text, self.pos = "", 0
        else:
            return False
        return True

    @property
    def value(self):
        return self.text.strip()

    def error(self):
        return None if self.value else f"{self.label} can't be empty."

    def cells(self, G, focused):
        """[(text, attr-kind)] for the value area: kinds are plain/dim/cursor."""
        pad = self.text.ljust(self.max_len)
        out = [("[", "frame")]
        if focused:
            out += [(pad[:self.pos], "plain"), (pad[self.pos], "cursor"), (pad[self.pos + 1:], "plain")]
        else:
            out.append((pad, "plain"))
        out.append(("]", "frame"))
        return out


class NumberField(TextField):
    def __init__(self, key, label, value, lo, hi, help=""):
        value = value if str(value).isdigit() else ""
        super().__init__(key, label, value, max_len=len(str(hi)), help=help)
        self.lo, self.hi = lo, hi

    def allowed(self, ch):
        return ch.isdigit()

    @property
    def value(self):
        return int(self.text) if self.text.isdigit() else None

    def error(self):
        v = self.value
        if v is None or not self.lo <= v <= self.hi:
            return f"{self.label} must be a number from {self.lo} to {self.hi}."
        return None


class IPField:
    """Four boxes for the parts of an IPv4 address, like 192.168.1.20.

    Digits fill the current part and move on by themselves once it is full;
    `.`, space or Right moves on early. A part you arrive at is "selected":
    the next digit replaces it rather than adding to it.
    """

    def __init__(self, key, label, value="", help=""):
        self.key, self.label, self.help = key, label, help
        parts = str(value).split(".")
        if len(parts) != 4 or not all(p == "" or (p.isdigit() and int(p) <= 255) for p in parts):
            parts = [""] * 4
        self.octets = [str(int(p)) if p else "" for p in parts]
        self.idx = 0
        self.fresh = True       # the current part is selected: typing replaces it
        self.auto = False       # just moved on by itself: swallow one "."

    def on_focus(self):
        empty = [i for i, o in enumerate(self.octets) if not o]
        self.idx = empty[0] if empty else 3
        self.fresh, self.auto = True, False

    def move(self, i):
        self.idx = max(0, min(3, i))
        self.fresh = True

    def handle(self, key):
        auto, self.auto = self.auto, False
        if isinstance(key, str):
            if key.isdigit() and len(key) == 1:
                return self.digit(key)
            if key in ". ":
                if not auto and self.octets[self.idx] and self.idx < 3:
                    self.move(self.idx + 1)
                return True
            return False
        cur = self.octets[self.idx]
        if key == curses.KEY_LEFT:
            if self.idx == 0:
                return False
            self.move(self.idx - 1)
        elif key == curses.KEY_RIGHT:
            if self.idx == 3:
                return False
            self.move(self.idx + 1)
        elif key == curses.KEY_HOME:
            self.move(0)
        elif key == curses.KEY_END:
            self.move(3)
        elif key in BACKSPACE:
            if cur and self.fresh:
                self.octets[self.idx] = ""
            elif cur:
                self.octets[self.idx] = cur[:-1]
            elif self.idx > 0:
                self.idx -= 1
                self.octets[self.idx] = self.octets[self.idx][:-1]
            self.fresh = False
        elif key in (curses.KEY_DC, 21):         # Delete, Ctrl-U: clear this part
            self.octets[self.idx] = ""
            self.fresh = False
        else:
            return False
        return True

    def digit(self, d):
        cur = self.octets[self.idx]
        if self.fresh or cur == "0":
            new = d
        elif len(cur) < 3 and int(cur + d) <= 255:
            new = cur + d
        elif self.idx < 3:              # this part is full: carry on in the next
            self.move(self.idx + 1)
            return self.digit(d)
        else:
            return True
        self.octets[self.idx] = new
        self.fresh = False
        if (len(new) == 3 or int(new) * 10 > 255) and self.idx < 3:
            self.move(self.idx + 1)
            self.auto = True
        return True

    @property
    def value(self):
        return ".".join(self.octets) if all(self.octets) else None

    def error(self):
        if self.value is None:
            return "Type all four parts of the host's IP address (it's shown in their lobby)."
        return None

    def cells(self, G, focused):
        out = []
        for i, o in enumerate(self.octets):
            if i:
                out.append((".", "frame"))
            out.append(("[", "frame"))
            out.append((o.rjust(3), "cursor" if focused and i == self.idx else "plain"))
            out.append(("]", "frame"))
        return out


class ChoiceField:
    def __init__(self, key, label, options, value=None, help=""):
        self.key, self.label, self.help = key, label, help
        self.options = list(options)
        keys = [k for k, _ in self.options]
        self.index = keys.index(value) if value in keys else 0

    def on_focus(self):
        pass

    def handle(self, key):
        if key in (curses.KEY_RIGHT, " "):
            self.index = (self.index + 1) % len(self.options)
        elif key == curses.KEY_LEFT:
            self.index = (self.index - 1) % len(self.options)
        else:
            return False
        return True

    @property
    def value(self):
        return self.options[self.index][0]

    def error(self):
        return None

    def cells(self, G, focused):
        lt, rt = G["choice"]
        arrow = "focus" if focused else "dim"
        return [(lt + " ", arrow), (self.options[self.index][1], "plain"), (" " + rt, arrow)]


class Tabs:
    label = ""
    help = "Left/Right picks what to do."

    def __init__(self, menu):
        self.menu = menu

    def on_focus(self):
        pass

    def handle(self, key):
        step = {curses.KEY_RIGHT: 1, curses.KEY_LEFT: -1}.get(key)
        if step is None:
            return False
        self.menu.mode = MODES[(MODES.index(self.menu.mode) + step) % len(MODES)]
        self.menu.message = None
        return True


class Button:
    label = ""
    help = "Press Enter to start."

    def __init__(self, menu):
        self.menu = menu

    def on_focus(self):
        pass

    def handle(self, key):
        return False


# --- the menu -----------------------------------------------------------------

class Menu:
    def __init__(self, saved=None, my_ip=None, default_name="player"):
        s = dict(saved or {})
        self.my_ip = my_ip
        self.mode = s.get("mode") if s.get("mode") in MODES else "join"
        self.message = None           # (text, is_error)
        self.tabs = Tabs(self)
        self.button = Button(self)
        guess = ""
        if my_ip and not my_ip.startswith("127."):
            guess = my_ip.rsplit(".", 1)[0] + "."      # same network, last part blank
        self.f = {
            "name": TextField("name", "Your name", s.get("name") or default_name,
                              help="Shown on the scoreboard (up to 16 characters)."),
            "ip": IPField("ip", "Host's IP address", s.get("ip") or guess,
                          help="Digits move on by themselves; . or Right skips ahead, Backspace goes back."),
            "port": NumberField("port", "Port", s.get("port", protocol.DEFAULT_PORT), 1, 65535,
                                help=f"Network port. Leave it at {protocol.DEFAULT_PORT} unless the host changed it."),
            "role": ChoiceField("role", "Play as", (("rider", "Rider"), ("spectator", "Spectator")),
                                s.get("role"),
                                help="Spectators watch without taking one of the 4 slots."),
            "server": ChoiceField("server", "Run", (
                ("play", "Play on this machine"),
                ("headless", "Dedicated server, no game"),
                ("demo", "Bot demo, loops forever")), s.get("server"),
                help="A dedicated server makes the first player who joins the lobby host."),
            "demo": ChoiceField("demo", "Demo bots", [(d, d.capitalize()) for d in DIFFICULTIES],
                                s.get("demo", "hard"),
                                help="Four bots of this level play match after match. Join as a spectator to watch."),
            "rounds": NumberField("rounds", "Round wins for match", s.get("rounds", 5), 1, 25,
                                  help="The first rider to win this many rounds takes the match."),
            "trails": ChoiceField("trails", "Trails", (("vanish", "Vanish on crash"), ("keep", "Stay on the field")),
                                  s.get("trails"),
                                  help="Vanishing trails open the arena back up when a rider crashes. Lobby key: t"),
            "pickup": ChoiceField("pickup", "Boost pickup", (("on", "On"), ("off", "Off")), s.get("pickup"),
                                  help="One boost pickup on the field at a time refills your meter. Lobby key: p"),
            "arena": ChoiceField("arena", "Arena size", ARENAS, s.get("arena"),
                                 help="Auto-fit sizes the arena to the smallest player's screen each round."),
            "glyphs": ChoiceField("glyphs", "Characters", (
                ("auto", f"Auto ({glyphs.detect()})"), ("unicode", "Unicode"),
                ("console", "Console"), ("ascii", "ASCII")), s.get("glyphs"),
                help="Pick Console or ASCII if the arena shows boxes or question marks."),
        }
        self.focus = self.f["ip"] if self.mode == "join" else self.tabs
        self.focus.on_focus()

    @property
    def G(self):
        """Draw the menu itself in the chosen character set, as a preview."""
        return glyphs.get(self.f["glyphs"].value)[1]

    # what is on screen

    def fields(self):
        f, m = self.f, self.mode
        if m == "join":
            return [f["ip"], f["name"], f["role"], f["port"], f["glyphs"]]
        if m == "host":
            play = f["server"].value == "play"
            out = [f["server"]]
            if f["server"].value == "demo":
                out.append(f["demo"])
            if play:
                out += [f["name"], f["role"]]
            out += [f["rounds"], f["trails"], f["pickup"], f["arena"], f["port"]]
            if play:
                out.append(f["glyphs"])
            return out
        if m == "check":
            return [f["port"]]
        return []

    def items(self):
        return [self.tabs] + self.fields() + [self.button]

    def intro(self):
        ip = self.my_ip or "this machine's IP"
        return {
            "join": "Connect to a game someone is hosting on this network.",
            "host": f"Host a game here. Others join with your IP address: {ip}",
            "check": "Shows the terminal size, colors and characters, and whether the port is free.",
            "bench": "Times the bots on this machine for about 10 seconds.",
        }[self.mode]

    def button_label(self):
        if self.mode == "host":
            return {"play": "Start hosting", "headless": "Start server",
                    "demo": "Start demo server"}[self.f["server"].value]
        return {"join": "Join game", "check": "Run check", "bench": "Run speed test"}[self.mode]

    # turning the form into a command line

    def argv(self):
        f, m = self.f, self.mode
        port = [] if f["port"].value == protocol.DEFAULT_PORT else ["--port", str(f["port"].value)]
        g = [] if f["glyphs"].value == "auto" else ["--glyphs", f["glyphs"].value]
        spec = ["--spectate"] if f["role"].value == "spectator" else []
        if m == "join":
            return ["join", f["ip"].value or "HOST", "--name", f["name"].value] + spec + port + g
        if m == "check":
            return ["check"] + port
        if m == "bench":
            return ["bench"]
        server = f["server"].value
        out = ["host"]
        if server == "play":
            out += ["--name", f["name"].value] + spec
        elif server == "headless":
            out.append("--headless")
        else:
            out += ["--demo", f["demo"].value]
        if f["rounds"].value != 5:
            out += ["--rounds", str(f["rounds"].value)]
        if f["trails"].value == "keep":
            out.append("--keep-trails")
        if f["pickup"].value == "off":
            out.append("--no-pickup")
        if f["arena"].value != "auto":
            w, h = f["arena"].value.split("x")
            out += ["--width", w, "--height", h]
        out += port
        if server == "play":
            out += g
        return out

    def command_line(self):
        return "./lightcycles " + shlex.join(self.argv())

    def validate(self):
        """Error message for the first bad field (and focus it), or None."""
        for field in self.fields():
            err = field.error()
            if err:
                self.set_focus(field)
                return err
        return None

    def settings(self):
        out = {"mode": self.mode}
        for k, field in self.f.items():
            out[k] = field.value if k != "ip" else ".".join(field.octets)
        return out

    # keys

    def set_focus(self, item):
        self.focus = item
        item.on_focus()

    def move_focus(self, step, wrap=False):
        items = self.items()
        i = (items.index(self.focus) if self.focus in items else 0) + step
        if wrap:
            i %= len(items)
        self.set_focus(items[max(0, min(len(items) - 1, i))])

    def on_key(self, key):
        """Handle one key. Returns "start", "quit" or None."""
        if key in ENTER:
            err = self.validate()
            if err:
                self.message = (err, True)
                return None
            return "start"
        if key == 27:
            return "quit"
        if key == curses.KEY_UP:
            self.move_focus(-1)
        elif key == curses.KEY_DOWN:
            self.move_focus(1)
        elif key == curses.KEY_BTAB:
            self.move_focus(-1, wrap=True)
        elif key == 9:                      # Tab
            self.move_focus(1, wrap=True)
        elif self.focus.handle(key):
            if self.message and self.message[1]:
                self.message = None
        if self.focus not in self.items():          # e.g. hidden by a choice
            self.set_focus(self.tabs)
        return None


# --- drawing ------------------------------------------------------------------

def attrs():
    return {
        "plain": 0,
        "dim": curses.A_DIM,
        "frame": curses.color_pair(WALL_PAIR),
        "focus": curses.color_pair(TITLE_PAIR) | curses.A_BOLD,
        "cursor": curses.A_REVERSE,
    }


def draw(win, menu):
    win.erase()
    rows, cols = win.getmaxyx()
    G = menu.G
    A = attrs()
    fields = menu.fields()
    box_h = len(fields) + 6
    body = 2 + box_h + 4                    # tabs + gap + box + help/command/status/footer
    if cols < MIN_COLS or rows < body:
        center(win, rows // 2 - 1, "Make this window bigger for the menu", curses.A_BOLD)
        center(win, rows // 2, f"(it needs {max(cols, MIN_COLS)} x {max(rows, body)}, "
                               f"this is {cols} x {rows}).")
        center(win, rows // 2 + 2, "Or use the command line: ./lightcycles --help", curses.A_DIM)
        return
    title = G["title"]
    if rows >= body + len(title) + 3:
        title_h = len(title) + 2
    elif rows >= body + 3:
        title = ["L I G H T   C Y C L E S"]
        title_h = 3
    else:
        title, title_h = [], 0
    y = max(0, (rows - body - title_h) // 2)

    if title:
        for i, line in enumerate(title):
            center(win, y + i, line, curses.color_pair(TITLE_PAIR) | curses.A_BOLD)
        draw_trails(win, y + len(title), cols, max(len(l) for l in title), G)
        y += title_h

    draw_tabs(win, y, cols, menu, A)
    y += 2

    bw = min(cols - 2, BOX_MAX_W)
    bx = (cols - bw) // 2
    draw_box(win, y, bx, box_h, bw, G, curses.color_pair(WALL_PAIR))
    inner = bw - 4
    safe_addstr(win, y + 1, bx + 2, fit(menu.intro(), inner, G), curses.A_DIM)
    fy = y + 3
    for i, field in enumerate(fields):
        focused = field is menu.focus
        row = fy + i
        if focused:
            safe_addstr(win, row, bx + 2, G["pointer"], A["focus"])
        safe_addstr(win, row, bx + 4, field.label, curses.A_BOLD if focused else 0)
        x = bx + 4 + LABEL_W
        for text, kind in field.cells(G, focused):
            attr = A[kind]
            if kind == "frame" and focused:
                attr = A["focus"]
            safe_addstr(win, row, x, text, attr)
            x += len(text)
    by = fy + len(fields) + (1 if fields else 0)
    label = f"  {menu.button_label()}  "
    battr = curses.A_BOLD | (curses.A_REVERSE | curses.color_pair(TITLE_PAIR)
                             if menu.focus is menu.button else 0)
    center(win, by, f"[{label}]", battr, x0=bx, width=bw)
    y += box_h

    center(win, y, fit(menu.focus.help, cols - 4, G), curses.A_DIM)
    center(win, y + 1, fit("Same as: " + menu.command_line(), cols - 4, G), curses.A_DIM)
    if menu.message:
        text, is_err = menu.message
        attr = curses.color_pair(ERROR_PAIR if is_err else 2) | curses.A_BOLD
        center(win, y + 2, fit(text, cols - 4, G), attr)
    ud, lr = G["keys"]
    center(win, y + 3, f"{ud} move   {lr} change   Enter start   Esc quit", curses.A_DIM)


def draw_tabs(win, y, cols, menu, A):
    for labels in (MODE_LABELS, SHORT_LABELS):
        parts = [f" {labels[m]} " if m != menu.mode else f"[{labels[m]}]" for m in MODES]
        total = sum(len(p) for p in parts) + 2 * (len(parts) - 1)
        if total <= cols:
            break
    x = max(0, (cols - total) // 2)
    for m, text in zip(MODES, parts):
        if m == menu.mode:
            attr = curses.color_pair(TITLE_PAIR) | curses.A_BOLD
            if menu.focus is menu.tabs:
                attr |= curses.A_REVERSE
        else:
            attr = curses.A_DIM
        safe_addstr(win, y, x, text, attr)
        x += len(text) + 2


def draw_trails(win, y, cols, width, G):
    """Four light-cycle trails, one in each rider's color, under the title."""
    seg = max(2, width // 4)
    x = (cols - seg * 4) // 2
    for slot in range(1, 5):
        safe_addstr(win, y, x, G["trail"]["LR"] * (seg - 1) + G["head"], curses.color_pair(slot))
        x += seg


def fit(text, width, G):
    if len(text) <= width:
        return text
    e = G["ellipsis"]
    return text[: max(0, width - len(e))] + e


def run(stdscr, menu):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.keypad(True)
    init_colors()
    bg = -1
    try:
        curses.use_default_colors()
    except curses.error:
        bg = curses.COLOR_BLACK
    curses.init_pair(ERROR_PAIR, curses.COLOR_RED, bg)
    while True:
        draw(stdscr, menu)
        stdscr.refresh()
        try:
            key = stdscr.get_wch()
        except curses.error:
            continue
        if key == curses.KEY_RESIZE:
            continue
        if isinstance(key, str) and len(key) == 1 and ord(key) < 32:
            key = ord(key)        # control characters come through as numbers
        action = menu.on_key(key)
        if action == "quit":
            return None
        if action == "start":
            return menu.argv()


def choose(menu):
    """Show the menu; returns the chosen argv, or None to quit."""
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    try:
        return curses.wrapper(run, menu)
    except KeyboardInterrupt:
        return None


def load_settings():
    try:
        with open(config_path()) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(menu):
    path = config_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump(menu.settings(), fh, indent=1)
    except OSError:
        pass
