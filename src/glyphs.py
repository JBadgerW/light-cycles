"""Character sets for different terminals.

* unicode: desktop terminal emulators with full Unicode fonts.
* console: the bare Linux text console (TERM=linux), whose font holds only
  ~512 glyphs. Sticks to box-drawing lines, the full block and Latin-1.
* ascii:   anything else, or a terminal that isn't using UTF-8.
"""

import locale
import os

UNICODE = {
    "trail": {"LR": "─", "UD": "│", "DR": "┌", "DL": "┐", "UR": "└", "UL": "┘"},
    "head": "█",
    "pickup": "◆",
    "wall": ("╔", "═", "╗", "║", "╚", "╝"),
    "bar": ("▮", "▯"),
    "dead": "✖",
    "boosting": "»",
    "sep": "·",
    "ellipsis": "…",
    "rule": "─",
    "send": "→",
    "recv": "←",
    "you": "◀ you",
    "choice": ("◂", "▸"),
    "pointer": "▸",
    "keys": ("↑↓", "←→"),
    "title": [
        "╦  ╦╔═╗╦ ╦╔╦╗  ╔═╗╦ ╦╔═╗╦  ╔═╗╔═╗",
        "║  ║║ ╦╠═╣ ║   ║  ╚╦╝║  ║  ║╣ ╚═╗",
        "╩═╝╩╚═╝╩ ╩ ╩   ╚═╝ ╩ ╚═╝╩═╝╚═╝╚═╝",
    ],
}

CONSOLE = dict(UNICODE)
CONSOLE.update({
    "pickup": "*",
    "wall": ("┌", "─", "┐", "│", "└", "┘"),
    "bar": ("█", "-"),
    "dead": "x",
    "sep": "|",
    "ellipsis": "...",
    "send": ">",
    "recv": "<",
    "you": "<- you",
    "choice": ("<", ">"),
    "pointer": ">",
    "keys": ("Up/Down", "Left/Right"),
    "title": [
        " _    ___ ___ _  _ _____    _____   _____ _    ___ ___ ",
        "| |  |_ _/ __| || |_   _|  / __\\ \\ / / __| |  | __/ __|",
        "| |__ | | (_ | __ | | |   | (__ \\ V / (__| |__| _|\\__ \\",
        "|____|___\\___|_||_| |_|    \\___| |_| \\___|____|___|___/",
    ],
})

ASCII = dict(CONSOLE)
ASCII.update({
    "trail": {"LR": "-", "UD": "|", "DR": "+", "DL": "+", "UR": "+", "UL": "+"},
    "head": "@",
    "wall": ("+", "-", "+", "|", "+", "+"),
    "bar": ("#", "."),
    "boosting": ">",
    "rule": "-",
})

SETS = {"unicode": UNICODE, "console": CONSOLE, "ascii": ASCII}


def detect():
    enc = (locale.getpreferredencoding(False) or "").lower().replace("-", "")
    if "utf8" not in enc:
        return "ascii"
    if os.environ.get("TERM", "") == "linux":
        return "console"
    return "unicode"


def get(name="auto"):
    if name in (None, "auto"):
        name = detect()
    return name, SETS[name]
