"""Pure light-cycle rules engine: no networking, no curses."""

import random

DIRS = {"U": (0, -1), "D": (0, 1), "L": (-1, 0), "R": (1, 0)}
OPPOSITE = {"U": "D", "D": "U", "L": "R", "R": "L"}

TICK_HZ = 20          # server ticks per second
NORMAL_PERIOD = 2     # a normal cycle moves every Nth tick; boosting moves every tick
BOOST_MAX = 100.0
BOOST_DRAIN = 4.0     # per tick while boosting
BOOST_REGEN = 0.5     # per tick while not boosting
BOOST_HOLD_TICKS = 10  # one boost request keeps boosting this many ticks
MAX_QUEUED_TURNS = 2

NUM_SLOTS = 4

PICKUP_FIRST_TICK = 1 * TICK_HZ   # first pickup appears 1s into the round
PICKUP_RESPAWN = 2 * TICK_HZ      # next one appears 2s after a grab
PICKUP_MIN_HEAD_DIST = 4          # never spawn right in front of a rider


class Cycle:
    def __init__(self, cid, x, y, direction, name=""):
        self.id = cid
        self.name = name
        self.x = x
        self.y = y
        self.dir = direction
        self.alive = True
        self.boost = BOOST_MAX
        self.boost_until = -1     # tick number until which boost is requested
        self.boosting = False     # whether boost was active on the last tick
        self.queue = []
        self.trail = [(x, y)]
        # per-round statistics
        self.dist = 0
        self.turns = 0
        self.boost_ticks = 0
        self.pickups = 0
        self.cause = None         # wall | head-on | own | trail:<id> | left
        self.died_tick = None

    def queue_turn(self, d):
        if d not in DIRS:
            return
        last = self.queue[-1] if self.queue else self.dir
        if d == last or d == OPPOSITE[last]:
            return
        if len(self.queue) < MAX_QUEUED_TURNS:
            self.queue.append(d)

    def set_direction(self, d):
        """Replace any queued turns with a single direction (used by bots)."""
        if d in DIRS and d != OPPOSITE[self.dir]:
            self.queue = [] if d == self.dir else [d]

    def request_boost(self, now, ticks=BOOST_HOLD_TICKS):
        self.boost_until = max(self.boost_until, now + ticks)

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "x": self.x, "y": self.y,
            "dir": self.dir, "alive": self.alive,
            "boost": round(self.boost), "boosting": self.boosting,
            "trail": [list(p) for p in self.trail],
        }

    def stats(self, now):
        end = self.died_tick if self.died_tick is not None else now
        return {
            "dist": self.dist, "turns": self.turns,
            "boost_s": round(self.boost_ticks / TICK_HZ, 1),
            "pickups": self.pickups, "time_s": round(end / TICK_HZ, 1),
            "cause": self.cause,
        }


def start_positions(w, h):
    """Four starts near the corners, each heading clockwise along the wall."""
    mx, my = max(2, w // 6), max(2, h // 6)
    return [
        (mx, my, "R"),                  # top-left, heading right
        (w - 1 - mx, my, "D"),          # top-right, heading down
        (w - 1 - mx, h - 1 - my, "L"),  # bottom-right, heading left
        (mx, h - 1 - my, "U"),          # bottom-left, heading up
    ]


class Round:
    def __init__(self, w, h, players, vanish=False, pickups=False, rng=None):
        """players: iterable of (slot_id 1-4, name).

        vanish: a crashed cycle's trail is removed from the arena.
        pickups: one boost pickup at a time; riding over it refills the meter.
        """
        self.w = w
        self.h = h
        self.grid = bytearray(w * h)
        self.tick = 0
        self.cycles = {}
        self._pending_deaths = []
        self.vanish = vanish
        self.pickups = pickups
        self.rng = rng or random.Random()
        self.pickup = None                 # (x, y) or None
        self.pickup_due = PICKUP_FIRST_TICK if pickups else None
        self.cleared = []                  # ids whose trails vanished on the last step
        self.picked = []                   # ids that grabbed the pickup on the last step
        self.causes = {}                   # id -> crash cause, for deaths on the last step
        starts = start_positions(w, h)
        for cid, name in players:
            x, y, d = starts[cid - 1]
            c = Cycle(cid, x, y, d, name)
            self.cycles[cid] = c
            self.grid[y * w + x] = cid

    # --- grid helpers -------------------------------------------------
    def in_bounds(self, x, y):
        return 0 <= x < self.w and 0 <= y < self.h

    def free(self, x, y):
        return self.in_bounds(x, y) and self.grid[y * self.w + x] == 0

    def alive(self):
        return [c for c in self.cycles.values() if c.alive]

    @property
    def over(self):
        return len(self.alive()) <= 1

    def winner(self):
        alive = self.alive()
        return alive[0].id if len(alive) == 1 else None

    def boost_active(self, c, tick=None):
        t = self.tick + 1 if tick is None else tick
        return t <= c.boost_until and c.boost > 0

    def will_move(self, c):
        """Whether cycle c will move on the next step()."""
        nxt = self.tick + 1
        return c.alive and (self.boost_active(c, nxt) or nxt % NORMAL_PERIOD == 0)

    # --- simulation ---------------------------------------------------
    def _die(self, c, cause):
        c.alive = False
        c.boosting = False
        c.cause = cause
        c.died_tick = self.tick
        self.causes[c.id] = cause

    def kill(self, cid, cause="left"):
        c = self.cycles.get(cid)
        if c and c.alive:
            self._die(c, cause)
            self.causes.pop(cid, None)   # reported with the next step
            self._pending_deaths.append(cid)
            return True
        return False

    def clear_trail(self, cid):
        c = self.cycles[cid]
        for x, y in c.trail:
            i = y * self.w + x
            if self.grid[i] == cid:
                self.grid[i] = 0
        c.trail = []

    def spawn_pickup(self):
        heads = [(c.x, c.y) for c in self.alive()]
        for _ in range(300):
            x, y = self.rng.randrange(self.w), self.rng.randrange(self.h)
            if self.free(x, y) and all(abs(x - hx) + abs(y - hy) >= PICKUP_MIN_HEAD_DIST
                                       for hx, hy in heads):
                self.pickup = (x, y)
                return True
        return False

    def step(self):
        """Advance one tick. Returns (moves [(id,x,y)], deaths [id]).

        Also sets self.cleared / self.picked / self.pickup for this tick.
        """
        self.tick += 1
        self.cleared = []
        self.picked = []
        self.causes = {cid: self.cycles[cid].cause for cid in self._pending_deaths}
        t = self.tick
        movers = []
        for c in self.cycles.values():
            if not c.alive:
                continue
            boosting = self.boost_active(c, t)
            c.boosting = boosting
            if boosting:
                c.boost_ticks += 1
                c.boost = max(0.0, c.boost - BOOST_DRAIN)
            else:
                c.boost = min(BOOST_MAX, c.boost + BOOST_REGEN)
            if boosting or t % NORMAL_PERIOD == 0:
                if c.queue:
                    c.dir = c.queue.pop(0)
                    c.turns += 1
                dx, dy = DIRS[c.dir]
                movers.append((c, c.x + dx, c.y + dy))

        counts = {}
        for _, nx, ny in movers:
            counts[(nx, ny)] = counts.get((nx, ny), 0) + 1

        moves, deaths = [], self._pending_deaths
        self._pending_deaths = []
        survivors = []
        for c, nx, ny in movers:
            if not self.in_bounds(nx, ny):
                cause = "wall"
            elif self.grid[ny * self.w + nx]:
                owner = self.grid[ny * self.w + nx]
                cause = "own" if owner == c.id else f"trail:{owner}"
            elif counts[(nx, ny)] > 1:
                cause = "head-on"
            else:
                cause = None
            if cause:
                self._die(c, cause)
                deaths.append(c.id)
            else:
                survivors.append((c, nx, ny))
        for c, nx, ny in survivors:
            c.x, c.y = nx, ny
            c.trail.append((nx, ny))
            c.dist += 1
            self.grid[ny * self.w + nx] = c.id
            moves.append((c.id, nx, ny))
            if self.pickup == (nx, ny):
                c.boost = BOOST_MAX
                c.pickups += 1
                self.picked.append(c.id)
                self.pickup = None
                self.pickup_due = t + PICKUP_RESPAWN
        if self.vanish:
            for cid in deaths:
                self.clear_trail(cid)
                self.cleared.append(cid)
        if self.pickups and self.pickup is None and t >= self.pickup_due:
            if not self.spawn_pickup():
                self.pickup_due = t + PICKUP_RESPAWN
        return moves, deaths

    def stats(self):
        return {str(c.id): c.stats(self.tick) for c in self.cycles.values()}

    def snapshot(self):
        return {
            "w": self.w, "h": self.h, "tick": self.tick,
            "cycles": [c.to_dict() for c in self.cycles.values()],
            "pickup": list(self.pickup) if self.pickup else None,
            "vanish": self.vanish, "pickups": self.pickups,
        }
