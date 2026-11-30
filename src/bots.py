"""Bot policies. Each bot looks at a game.Round and steers one Cycle."""

import random
import time
from collections import deque

from .game import DIRS, OPPOSITE

DIFFICULTIES = ("easy", "medium", "hard")

# Bot names: characters from the Iliad, spelled as in Richmond Lattimore's
# translation (Achilleus, Hektor, Aias, Patroklos, ...).
ILIAD_NAMES = (
    # Achaians
    "Achilleus", "Agamemnon", "Menelaos", "Odysseus", "Aias", "Diomedes",
    "Nestor", "Patroklos",
    # Trojans
    "Hektor", "Priam", "Paris", "Helen", "Andromache", "Hekabe", "Aineias",
    "Sarpedon",
    # Gods
    "Zeus", "Hera", "Athene", "Apollo", "Aphrodite", "Ares", "Poseidon",
    "Thetis",
)


def pick_name(taken):
    """A random Iliad name not in `taken` (compared case-insensitively)."""
    taken = {t.strip().casefold() for t in taken}
    free = [n for n in ILIAD_NAMES if n.casefold() not in taken]
    if free:
        return random.choice(free)
    # Every name is in use (not possible with 4 slots, but be safe).
    base = random.choice(ILIAD_NAMES)
    i = 2
    while f"{base}{i}".casefold() in taken:
        i += 1
    return f"{base}{i}"

# A hard bot that takes longer than this per move searches less deeply from
# then on, so slow machines (old Chromebooks) keep a steady 20 Hz tick.
THINK_BUDGET_S = 0.008


def _candidates(rnd, c):
    """Non-reversing directions with straight first: [(dir, nx, ny, safe)]."""
    order = [c.dir] + [d for d in DIRS if d not in (c.dir, OPPOSITE[c.dir])]
    out = []
    for d in order:
        dx, dy = DIRS[d]
        nx, ny = c.x + dx, c.y + dy
        out.append((d, nx, ny, rnd.free(nx, ny)))
    return out


def _head_risk(rnd, c, x, y):
    """True if another live head could also move into (x, y) next."""
    for o in rnd.cycles.values():
        if o.id != c.id and o.alive and abs(o.x - x) + abs(o.y - y) == 1:
            return True
    return False


def flood_area(rnd, sx, sy, cap):
    """Count free cells reachable from (sx, sy), which is treated as filled."""
    w, h, grid = rnd.w, rnd.h, rnd.grid
    seen = {sy * w + sx}
    q = deque([(sx, sy)])
    n = 0
    while q and n < cap:
        x, y = q.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < w and 0 <= ny < h:
                i = ny * w + nx
                if i not in seen and grid[i] == 0:
                    seen.add(i)
                    n += 1
                    q.append((nx, ny))
    return n


def _pickup_bonus(rnd, c, nx, ny, bonus):
    """Reward stepping toward the boost pickup when the meter is low."""
    p = rnd.pickup
    if p is None or c.boost > 60:
        return 0
    before = abs(p[0] - c.x) + abs(p[1] - c.y)
    after = abs(p[0] - nx) + abs(p[1] - ny)
    return bonus if after < before and before <= 30 else 0


class Bot:
    def __init__(self, difficulty="medium", rng=None):
        self.difficulty = difficulty if difficulty in DIFFICULTIES else "medium"
        self.rng = rng or random.Random()
        self.depth = None        # BFS depth limit for the hard bot (None = whole board)
        self.last_ms = 0.0

    def act(self, rnd, c):
        """Decide and apply direction/boost for cycle c (call before step)."""
        if not c.alive:
            return
        t0 = time.perf_counter()
        d, boost = getattr(self, "_" + self.difficulty)(rnd, c)
        took = time.perf_counter() - t0
        self.last_ms = took * 1000
        if self.difficulty == "hard" and took > THINK_BUDGET_S:
            self.depth = 40 if self.depth is None else max(12, int(self.depth * 0.75))
        c.set_direction(d)
        if boost:
            c.request_boost(rnd.tick, ticks=2)

    # --- policies -----------------------------------------------------
    def _easy(self, rnd, c):
        cands = _candidates(rnd, c)
        safe = [d for d, _, _, ok in cands if ok]
        if not safe:
            return c.dir, False
        straight_ok = cands[0][3]
        if straight_ok and self.rng.random() > 0.05:
            return c.dir, False
        return self.rng.choice(safe), False

    def _medium(self, rnd, c):
        best, best_score = c.dir, -1
        for d, nx, ny, ok in _candidates(rnd, c):
            if not ok:
                continue
            score = flood_area(rnd, nx, ny, 400)
            if score > 100:
                score += _pickup_bonus(rnd, c, nx, ny, 30)
            if _head_risk(rnd, c, nx, ny):
                score //= 4
            score += self.rng.random() * 3   # break ties / avoid mirror play
            if d == c.dir:
                score += 4                    # ...but don't zigzag in open space
            if score > best_score:
                best, best_score = d, score
        return best, False

    def _hard(self, rnd, c):
        w = rnd.w
        opponents = [o for o in rnd.cycles.values() if o.id != c.id and o.alive]
        opp_dist, _ = bfs_grid(rnd, [o.y * w + o.x for o in opponents], self.depth)
        best, best_score, best_area, best_sep = c.dir, None, 0, True
        for d, nx, ny, ok in _candidates(rnd, c):
            if not ok:
                continue
            my, seen = bfs_grid(rnd, [ny * w + nx], self.depth)
            area = len(seen)
            territory = 0
            separated = True
            for i in seen:
                dd = my[i]
                od = opp_dist[i]
                if od >= 0:
                    separated = False
                    if dd + 1 < od:
                        territory += 1
                else:
                    territory += 1
            if separated:
                # Alone in a region: fill it efficiently by hugging walls.
                walls = sum(1 for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
                            if not rnd.free(nx + dx, ny + dy))
                score = area * 10 + walls * 3
            else:
                score = territory * 10 + area
                if area > 150:
                    score += _pickup_bonus(rnd, c, nx, ny, 60)
                if area < 40:
                    score = area * 10   # don't enter a pocket to win territory
                if _head_risk(rnd, c, nx, ny):
                    score //= 6
            score += self.rng.random() * 5
            if d == c.dir:
                score += 6
            if best_score is None or score > best_score:
                best, best_score, best_area, best_sep = d, score, area, separated
        near = min((abs(o.x - c.x) + abs(o.y - c.y) for o in opponents), default=99)
        boost = (not best_sep and c.boost > 40 and best_area > 150 and 3 < near < 12)
        return best, boost


def bfs_grid(rnd, starts, max_depth=None):
    """BFS over free cells from start indexes.

    Returns (dist, seen): dist is a list indexed by cell (-1 = unreached) and
    seen lists every reached cell. Start cells get distance 0 even though they
    are occupied.
    """
    w, h, grid = rnd.w, rnd.h, rnd.grid
    n = w * h
    dist = [-1] * n
    frontier = []
    for i in starts:
        if 0 <= i < n and dist[i] < 0:
            dist[i] = 0
            frontier.append(i)
    seen = list(frontier)
    d = 0
    while frontier and (max_depth is None or d < max_depth):
        d += 1
        nxt = []
        for i in frontier:
            x = i % w
            if x + 1 < w:
                j = i + 1
                if dist[j] < 0 and not grid[j]:
                    dist[j] = d; nxt.append(j)
            if x > 0:
                j = i - 1
                if dist[j] < 0 and not grid[j]:
                    dist[j] = d; nxt.append(j)
            j = i + w
            if j < n and dist[j] < 0 and not grid[j]:
                dist[j] = d; nxt.append(j)
            j = i - w
            if j >= 0 and dist[j] < 0 and not grid[j]:
                dist[j] = d; nxt.append(j)
        seen.extend(nxt)
        frontier = nxt
    return dist, seen
