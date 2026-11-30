"""The launcher: a full-screen menu shown when you run ./lightcycles.

The main screen asks only for what everyone needs; typing "oo" opens an
Options pop-up with everything else. The menu hands back the equivalent
argument list, so it and the command line always behave identically. The
last choices are remembered in ~/.config/lightcycles/launcher.json.
"""

import curses
import json
import locale
import os
import time

from . import glyphs, names, protocol
from .bots import DIFFICULTIES
from .client import TITLE_PAIR, WALL_PAIR, center, draw_box, init_colors, safe_addstr

ERROR_PAIR = 8
MODES = ("join", "host")
MODE_LABELS = {"join": "Join a game", "host": "Host a game"}
ARENAS = (("auto", "Auto-fit to screens"), ("40x16", "Small (40 x 16)"),
          ("70x28", "Medium (70 x 28)"), ("110x40", "Large (110 x 40)"))
LABEL_W = 22
BOX_MAX_W = 74
MIN_COLS = 60
MAIN_ROWS = 5           # the most fields a main screen has (hosting, play here).
                        # The box is always this tall, so nothing jumps around.
OPTIONS_W = 60
OPTIONS_LABEL_W = 16
OO_WINDOW = 1.0         # seconds between the two o's of "oo"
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


class NameField(ChoiceField):
    """Pick a name from the Iliad list. Typing a letter jumps to the next name
    that starts with it, so nobody has to step through all of them."""

    def __init__(self, key, label, value=None, help=""):
        options = [(n, n) for n in names.ILIAD_NAMES]
        super().__init__(key, label, options, names.canonical(value) or names.pick_name([]),
                         help=help)

    def handle(self, key):
        if isinstance(key, str) and key.isalpha():
            n = len(self.options)
            for step in range(1, n + 1):
                i = (self.index + step) % n
                if self.options[i][0].casefold().startswith(key.casefold()):
                    self.index = i
                    break
            return True
        return super().handle(key)


class Tabs:
    label = ""
    help = "Left/Right switches between joining and hosting."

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
    """A row you press Enter on. `action` is None for the main Start button."""

    def __init__(self, label="", help="Press Enter to start.", action=None):
        self.label, self.help, self.action = label, help, action

    def on_focus(self):
        pass

    def handle(self, key):
        return False


# --- the menu -----------------------------------------------------------------

class Menu:
    def __init__(self, saved=None, my_ip=None, clock=time.monotonic):
        s = dict(saved or {})
        self.my_ip = my_ip
        self.clock = clock
        self.mode = s.get("mode") if s.get("mode") in MODES else "join"
        self.message = None           # (text, is_error)
        self.launch = None            # the argv chosen by the last "start"
        self.options_open = False
        self.back_to = None           # where focus returns when Options closes
        self.last_o = None            # (time, focus, index) of a first "o"
        self.tabs = Tabs(self)
        self.button = Button()
        self.done = Button("Done", "Back to the main screen (Esc or oo works too).", "done")
        self.tools = [
            Button("Check terminal", "Shows the terminal size, colors and characters, and "
                   "whether the port is free.", "check"),
            Button("Bot speed test", "Times the bots on this machine for about 10 seconds.",
                   "bench"),
        ]
        self.demo_button = Button("Start bot demo server", "Bots play match after match, "
                                  "forever. Join it as a spectator to watch.", "demo")
        guess = ""
        if my_ip and not my_ip.startswith("127."):
            guess = my_ip.rsplit(".", 1)[0] + "."      # same network, last part blank
        self.f = {
            "name": NameField("name", "Your name", s.get("name"),
                              help="Riders are named from the Iliad. Type a letter to jump to it."),
            "ip": IPField("ip", "Host's IP address", s.get("ip") or guess,
                          help="Digits move on by themselves; . or Right skips ahead, Backspace goes back."),
            "port": NumberField("port", "Port", s.get("port", protocol.DEFAULT_PORT), 1, 65535,
                                help=f"Network port. Leave it at {protocol.DEFAULT_PORT} unless the host changed it."),
            "role": ChoiceField("role", "Play as", (("rider", "Rider"), ("spectator", "Spectator")),
                                s.get("role"),
                                help="Spectators watch without taking one of the 4 slots."),
            "server": ChoiceField("server", "Run", (
                ("play", "Play on this machine"),
                ("headless", "Dedicated server, no game")), s.get("server"),
                help="A dedicated server makes the first player who joins the lobby host."),
            "demo": ChoiceField("demo", "Demo bots", [(d, d.capitalize()) for d in DIFFICULTIES],
                                s.get("demo", "hard"),
                                help="How well the bots in the demo play."),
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
                help="Auto picks Unicode, then Console, then ASCII. Change it if you see boxes."),
        }
        self.focus = self.f["ip"] if self.mode == "join" else self.tabs
        self.focus.on_focus()

    @property
    def G(self):
        """Draw the menu itself in the chosen character set, as a preview."""
        return glyphs.get(self.f["glyphs"].value)[1]

    # what is on screen

    def fields(self):
        """The main screen's fields: only the few everyone needs."""
        f = self.f
        if self.mode == "join":
            return [f["ip"], f["name"], f["role"], f["port"]]
        out = [f["server"]]
        if f["server"].value == "play":
            out += [f["name"], f["role"]]
        return out + [f["rounds"], f["port"]]

    def option_sections(self):
        """The Options screen (type oo): everything else, in titled groups."""
        f = self.f
        return [("Display", [f["glyphs"]]),
                ("When hosting", [f["trails"], f["pickup"], f["arena"]]),
                ("Tools", self.tools + [f["demo"], self.demo_button])]

    def items(self):
        if self.options_open:
            return [i for _, group in self.option_sections() for i in group] + [self.done]
        return [self.tabs] + self.fields() + [self.button]

    def intro(self):
        if self.mode == "join":
            return "Connect to a game someone is hosting on this network."
        return f"Host a game here. Others join with your IP address: {self.my_ip or '?'}"

    def button_label(self):
        if self.mode == "host":
            return {"play": "Start hosting", "headless": "Start server"}[self.f["server"].value]
        return "Join game"

    # turning the form into a command line

    def argv(self, action=None):
        f = self.f
        port = [] if f["port"].value == protocol.DEFAULT_PORT else ["--port", str(f["port"].value)]
        g = [] if f["glyphs"].value == "auto" else ["--glyphs", f["glyphs"].value]
        spec = ["--spectate"] if f["role"].value == "spectator" else []
        if action == "check":
            return ["check"] + port
        if action == "bench":
            return ["bench"]
        if action is None and self.mode == "join":
            return ["join", f["ip"].value or "HOST", "--name", f["name"].value] + spec + port + g
        out = ["host"]
        server = f["server"].value
        if action == "demo":
            out += ["--demo", f["demo"].value]
        elif server == "play":
            out += ["--name", f["name"].value] + spec
        else:
            out.append("--headless")
        if f["rounds"].value not in (5, None):
            out += ["--rounds", str(f["rounds"].value)]
        if f["trails"].value == "keep":
            out.append("--keep-trails")
        if f["pickup"].value == "off":
            out.append("--no-pickup")
        if f["arena"].value != "auto":
            w, h = f["arena"].value.split("x")
            out += ["--width", w, "--height", h]
        out += port
        if action is None and server == "play":
            out += g
        return out

    def first_error(self, fields):
        """Error message for the first bad field (and focus it), or None."""
        for field in fields:
            err = field.error()
            if err:
                if field not in self.items():         # it's on the other screen
                    self.options_open = not self.options_open
                self.set_focus(field)
                return err
        return None

    def settings(self):
        out = {"mode": self.mode}
        for k, field in self.f.items():
            out[k] = field.value if k != "ip" else ".".join(field.octets)
        return out

    # the Options screen

    def open_options(self):
        self.back_to = self.focus
        self.options_open = True
        self.message = None
        self.set_focus(self.items()[0])

    def close_options(self):
        self.options_open = False
        self.message = None
        self.set_focus(self.back_to if self.back_to in self.items() else self.tabs)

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

    def start(self, action, fields):
        err = self.first_error(fields)
        if err:
            self.message = (err, True)
            return None
        self.launch = self.argv(action)
        return "start"

    def on_key(self, key):
        """Handle one key. Returns "start" (see self.launch), "quit" or None."""
        if key in ("o", "O"):
            # "oo" opens or closes Options. The first "o" may already have
            # done something (jumped to Odysseus in the name list): undo it.
            now = self.clock()
            if self.last_o and now - self.last_o[0] <= OO_WINDOW:
                _, item, index = self.last_o
                if index is not None:
                    item.index = index
                self.last_o = None
                self.close_options() if self.options_open else self.open_options()
                return None
            self.last_o = (now, self.focus, getattr(self.focus, "index", None))
        else:
            self.last_o = None
        if key in ENTER:
            if not self.options_open:
                return self.start(None, self.fields())
            action = getattr(self.focus, "action", None)
            if action in ("check", "bench"):
                return self.start(action, [self.f["port"]])
            if action == "demo":
                return self.start(action, [self.f["port"], self.f["rounds"]])
            self.close_options()
            return None
        if key == 27:
            if self.options_open:
                self.close_options()
                return None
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


def options_height(menu):
    rows = sum(1 + len(group) + 1 for _, group in menu.option_sections())
    return rows + 1 + 4               # Done, borders and a blank row top and bottom


def draw(win, menu):
    win.erase()
    rows, cols = win.getmaxyx()
    G = menu.G
    A = attrs()
    fields = menu.fields()
    box_h = MAIN_ROWS + 6
    body = 2 + box_h + 3                    # tabs + gap + box + help/status/footer
    need = max(body, options_height(menu) + 3)
    if cols < MIN_COLS or rows < need:
        center(win, rows // 2 - 1, "Make this window bigger for the menu", curses.A_BOLD)
        center(win, rows // 2, f"(it needs {max(cols, MIN_COLS)} x {max(rows, need)}, "
                               f"this is {cols} x {rows}).")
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
    safe_addstr(win, y + 1, bx + 2, fit(menu.intro(), bw - 4, G), curses.A_DIM)
    fy = y + 3
    for i, field in enumerate(fields):
        draw_row(win, fy + i, bx + 2, LABEL_W, field, menu, G, A)
    by = fy + MAIN_ROWS + 1
    battr = curses.A_BOLD | (curses.A_REVERSE | curses.color_pair(TITLE_PAIR)
                             if menu.focus is menu.button else 0)
    center(win, by, f"[  {menu.button_label()}  ]", battr, x0=bx, width=bw)
    y += box_h

    if menu.options_open:
        draw_options(win, menu, G, A)
    center(win, y, fit(menu.focus.help, cols - 4, G), curses.A_DIM)
    if menu.message:
        text, is_err = menu.message
        attr = curses.color_pair(ERROR_PAIR if is_err else 2) | curses.A_BOLD
        center(win, y + 1, fit(text, cols - 4, G), attr)
    ud, lr = G["keys"]
    keys = ("Enter select   Esc or oo back" if menu.options_open
            else "Enter start   oo options   Esc quit")
    if len(keys) + len(ud + lr) + 18 <= cols - 2:
        keys = f"{ud} move   {lr} change   " + keys
    center(win, y + 2, keys, curses.A_DIM)


def draw_row(win, row, x, label_w, item, menu, G, A):
    """One line of a form: a pointer, the label, then the value or a button."""
    focused = item is menu.focus
    if focused:
        safe_addstr(win, row, x, G["pointer"], A["focus"])
    if isinstance(item, Button):
        attr = curses.A_BOLD | (curses.A_REVERSE | curses.color_pair(TITLE_PAIR) if focused else 0)
        safe_addstr(win, row, x + 2, f"[ {item.label} ]", attr)
        return
    safe_addstr(win, row, x + 2, item.label, curses.A_BOLD if focused else 0)
    x += 2 + label_w
    for text, kind in item.cells(G, focused):
        attr = A["focus"] if kind == "frame" and focused else A[kind]
        safe_addstr(win, row, x, text, attr)
        x += len(text)


def draw_options(win, menu, G, A):
    """The Options pop-up, drawn over the middle of the main screen."""
    rows, cols = win.getmaxyx()
    h = options_height(menu)
    w = min(cols - 2, OPTIONS_W)
    x0 = (cols - w) // 2
    y0 = max(0, (rows - 3 - h) // 2)
    for r in range(h):
        safe_addstr(win, y0 + r, x0, " " * w)
    draw_box(win, y0, x0, h, w, G, curses.color_pair(TITLE_PAIR), title=" Options ")
    y = y0 + 2
    for heading, group in menu.option_sections():
        safe_addstr(win, y, x0 + 3, heading, curses.color_pair(TITLE_PAIR))
        y += 1
        for item in group:
            draw_row(win, y, x0 + 3, OPTIONS_LABEL_W, item, menu, G, A)
            y += 1
        y += 1
    battr = curses.A_BOLD | (curses.A_REVERSE | curses.color_pair(TITLE_PAIR)
                             if menu.focus is menu.done else 0)
    center(win, y, "[  Done  ]", battr, x0=x0, width=w)


def draw_tabs(win, y, cols, menu, A):
    parts = [f" {MODE_LABELS[m]} " if m != menu.mode else f"[{MODE_LABELS[m]}]" for m in MODES]
    total = sum(len(p) for p in parts) + 4 * (len(parts) - 1)
    x = max(0, (cols - total) // 2)
    for m, text in zip(MODES, parts):
        if m == menu.mode:
            attr = curses.color_pair(TITLE_PAIR) | curses.A_BOLD
            if menu.focus is menu.tabs:
                attr |= curses.A_REVERSE
        else:
            attr = curses.A_DIM
        safe_addstr(win, y, x, text, attr)
        x += len(text) + 4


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
            return menu.launch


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
