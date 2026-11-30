"""Rider names: characters from the Iliad, spelled as in Richmond Lattimore's
translation (Achilleus, Hektor, Aias, Patroklos, ...).

Players pick their name from this list and bots get one too. A fixed list
keeps names short, readable and classroom-friendly.
"""

import random

SIDES = (
    ("Achaian", ("Achilleus", "Agamemnon", "Menelaos", "Odysseus", "Aias", "Diomedes",
                 "Nestor", "Patroklos")),
    ("Trojan", ("Hektor", "Priam", "Paris", "Helen", "Andromache", "Hekabe", "Aineias",
                "Sarpedon")),
    ("immortal", ("Zeus", "Hera", "Athene", "Apollo", "Aphrodite", "Ares", "Poseidon",
                  "Thetis")),
)

ILIAD_NAMES = tuple(n for _, names in SIDES for n in names)
SIDE_OF = {n: side for side, names in SIDES for n in names}
_BY_KEY = {n.casefold(): n for n in ILIAD_NAMES}


def canonical(name):
    """The list's spelling of `name` (any capitalization), or None if it isn't on it."""
    return _BY_KEY.get(str(name or "").strip().casefold())


def pick_name(taken):
    """A random Iliad name not in `taken` (compared case-insensitively)."""
    taken = {t.strip().casefold() for t in taken}
    free = [n for n in ILIAD_NAMES if n.casefold() not in taken]
    if free:
        return random.choice(free)
    # Every name is in use (only possible with lots of spectators): add a number.
    base = random.choice(ILIAD_NAMES)
    i = 2
    while f"{base}{i}".casefold() in taken:
        i += 1
    return f"{base}{i}"
