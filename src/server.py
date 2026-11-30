"""Authoritative asyncio game server: lobby, match flow, tick loop, bots.

Besides running the game, the server measures and reports network facts for
teaching: every connection's address and port, MAC address (from the host's
ARP table), ping, and traffic counters. These go out once a second in a
"net" message.
"""

import asyncio
import os
import socket
import time

from . import protocol
from .bots import Bot, DIFFICULTIES
from .names import canonical, pick_name
from .game import NUM_SLOTS, Round, TICK_HZ

COUNTDOWN_SECS = 3
ROUND_END_PAUSE = 3.0
MATCH_END_PAUSE = 6.0
NET_REPORT_SECS = 1.0
FAST_FORWARD = 4          # "ggg": tick rate multiplier once only bots are left

# Auto-fit: the arena is sized to the smallest player's terminal.
DEFAULT_W, DEFAULT_H = 76, 34     # used when no terminal sizes are known
MIN_W, MIN_H = 30, 14
MAX_W, MAX_H = 110, 40            # keeps rounds from dragging on huge screens
PANEL_W = 40                      # info panel width beside the arena (client)
MIN_W_WITH_PANEL = 50             # below this the panel is dropped instead


def lan_ip():
    """Best guess at this machine's LAN address (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def arp_table(path="/proc/net/arp"):
    """IP -> MAC from the kernel's ARP cache (Linux only; {} elsewhere)."""
    table = {}
    try:
        with open(path) as f:
            next(f, None)
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[3] != "00:00:00:00:00:00":
                    table[parts[0]] = parts[3]
    except OSError:
        pass
    return table


def arena_for(terms, forced_w=None, forced_h=None):
    """Pick the arena size that fits every (cols, rows) terminal in `terms`."""
    if not terms:
        w, h = DEFAULT_W, DEFAULT_H
    else:
        ws, hs = [], []
        for cols, rows in terms:
            with_panel = cols - 2 - (PANEL_W + 1)
            ws.append(with_panel if with_panel >= MIN_W_WITH_PANEL else cols - 2)
            hs.append(rows - 4)
        w = max(MIN_W, min(MAX_W, min(ws)))
        h = max(MIN_H, min(MAX_H, min(hs)))
    return forced_w or w, forced_h or h


class Conn:
    _next = 1

    def __init__(self, writer):
        self.cid = Conn._next
        Conn._next += 1
        self.writer = writer
        self.name = "?"
        self.wants_play = True
        self.slot = None
        self.closed = False
        peer = writer.get_extra_info("peername") or ("?", 0)
        self.ip, self.port = peer[0], peer[1]
        self.hostname = ""
        self.system = ""
        self.term = None          # (cols, rows)
        self.rtt = None           # ms, as measured and reported by the client
        self.jitter = None
        self.connected_at = time.monotonic()
        self.tx_bytes = self.tx_msgs = self.rx_bytes = self.rx_msgs = 0
        self._last = (0, 0, 0, 0)  # counters at the previous report
        self.rates = (0.0, 0.0, 0.0, 0.0)  # tx_B/s, tx_msg/s, rx_B/s, rx_msg/s

    def write(self, data):
        if self.closed or self.writer.is_closing():
            return
        try:
            self.writer.write(data)
            self.tx_bytes += len(data)
            self.tx_msgs += 1
        except (ConnectionError, RuntimeError):
            self.closed = True

    def send(self, msg):
        self.write(protocol.encode(msg))

    def update_rates(self, dt):
        now = (self.tx_bytes, self.tx_msgs, self.rx_bytes, self.rx_msgs)
        self.rates = tuple(round((a - b) / dt, 1) for a, b in zip(now, self._last))
        self._last = now


class Slot:
    def __init__(self, sid):
        self.id = sid
        self.kind = "empty"   # empty | human | bot
        self.conn = None
        self.difficulty = "medium"
        self.bot = None
        self.bot_name = ""
        self.left = False     # human disconnected mid-match

    @property
    def name(self):
        if self.kind == "human":
            return self.conn.name if self.conn else "(left)"
        if self.kind == "bot":
            return self.bot_name
        return ""

    def make_bot(self, difficulty, name):
        self.kind = "bot"
        self.bot_name = name
        self.conn = None
        self.left = False
        self.difficulty = difficulty
        self.bot = Bot(difficulty)

    def clear(self):
        self.kind = "empty"
        self.conn = None
        self.bot = None
        self.left = False


class GameServer:
    def __init__(self, port=protocol.DEFAULT_PORT, width=None, height=None,
                 host_token=None, demo=None, target=5, bind="0.0.0.0",
                 vanish=True, pickups=True):
        self.port = port
        self.bind = bind
        self.forced_w, self.forced_h = width, height   # None = auto-fit
        self.w, self.h = width or DEFAULT_W, height or DEFAULT_H
        self.host_token = host_token
        self.demo = demo                  # bot difficulty for demo mode, or None
        self.target = target
        self.vanish = vanish      # crashed riders' trails disappear
        self.pickups = pickups    # one boost pickup on the field at a time
        self.slots = [Slot(i + 1) for i in range(NUM_SLOTS)]
        self.conns = []
        self.host = None
        self.state = "lobby"
        self.round = None
        self.scores = {}
        self.match_task = None
        self.ip = lan_ip()
        self.hostname = socket.gethostname()
        self.started_at = time.monotonic()
        self.tick_ms = 0.0        # average compute time per tick
        self.tick_hz = 0.0        # measured tick rate
        self.speed = 1            # FAST_FORWARD after the host's "ggg"
        self._ticks_since_report = 0
        self.ready = None   # threading.Event set once listening (optional)
        self.parent_pid = None  # exit when this process goes away (host mode)

    # --- messaging ----------------------------------------------------
    def broadcast(self, msg):
        data = protocol.encode(msg)
        for c in list(self.conns):
            c.write(data)

    def planned_arena(self):
        terms = [s.conn.term for s in self.slots
                 if s.kind == "human" and s.conn and s.conn.term]
        return arena_for(terms, self.forced_w, self.forced_h)

    def lobby_msg(self):
        aw, ah = self.planned_arena()
        return {
            "t": "lobby",
            "state": self.state,
            "slots": [{"id": s.id, "kind": s.kind, "name": s.name,
                       "difficulty": s.difficulty,
                       "term": list(s.conn.term) if s.conn and s.conn.term else None}
                      for s in self.slots],
            "target": self.target,
            "vanish": self.vanish,
            "pickups": self.pickups,
            "arena": [aw, ah], "auto": self.forced_w is None,
            "spectators": sum(1 for c in self.conns if c.slot is None),
            "host": self.host.cid if self.host else None,
            "ip": self.ip, "port": self.port,
            "scores": {str(k): v for k, v in self.scores.items()},
        }

    def send_lobby(self):
        self.broadcast(self.lobby_msg())

    def net_msg(self):
        arp = arp_table()
        now = time.monotonic()
        conns = []
        for c in self.conns:
            if c.ip.startswith("127.") or c.ip in (self.ip, "::1"):
                mac = "this machine"
            else:
                # No ARP entry means the packets came through a router, so
                # the host never learns the sender's hardware address.
                mac = arp.get(c.ip, "not on local subnet")
            conns.append({
                "id": c.cid, "name": c.name, "slot": c.slot,
                "ip": c.ip, "port": c.port, "mac": mac,
                "hostname": c.hostname, "system": c.system,
                "term": list(c.term) if c.term else None,
                "rtt": c.rtt, "jitter": c.jitter,
                "up_s": int(now - c.connected_at),
                "tx": [c.tx_bytes, c.tx_msgs], "rx": [c.rx_bytes, c.rx_msgs],
                "rates": list(c.rates),
                "host": c is self.host,
            })
        msg = {
            "t": "net",
            "server": {"ip": self.ip, "port": self.port, "hostname": self.hostname,
                       "up_s": int(now - self.started_at),
                       "tick_hz": round(self.tick_hz, 1), "target_hz": TICK_HZ * self.speed,
                       "tick_ms": round(self.tick_ms, 2)},
            "conns": conns,
        }
        if self.round is not None:
            msg["stats"] = self.round.stats()
        return msg

    async def net_loop(self):
        last = time.monotonic()
        while True:
            await asyncio.sleep(NET_REPORT_SECS)
            now = time.monotonic()
            dt = max(1e-6, now - last)
            last = now
            self.tick_hz = self._ticks_since_report / dt
            self._ticks_since_report = 0
            for c in self.conns:
                c.update_rates(dt)
            if self.conns:
                self.broadcast(self.net_msg())

    def only_bots_left(self):
        """True mid-round when every rider still alive is a bot."""
        if self.state != "playing" or self.round is None or self.round.over:
            return False
        alive = [c for c in self.round.cycles.values() if c.alive]
        return bool(alive) and all(self.slots[c.id - 1].bot is not None for c in alive)

    # --- slots --------------------------------------------------------
    def names_in_use(self, exclude=None):
        """Every connected player's name plus every other bot's name."""
        names = [c.name for c in self.conns]
        names += [s.bot_name for s in self.slots
                  if s.kind == "bot" and s is not exclude]
        return names

    def make_bot(self, slot, difficulty):
        """Put a bot in `slot`. A bot changing difficulty keeps its name."""
        name = slot.bot_name if slot.kind == "bot" else ""
        if not name or name.casefold() in {
                n.casefold() for n in self.names_in_use(exclude=slot)}:
            name = pick_name(self.names_in_use(exclude=slot))
        slot.make_bot(difficulty, name)

    def rename_clashing_bots(self, conn):
        """A newly connected player keeps their name; a bot using it is renamed."""
        for s in self.slots:
            if s.kind == "bot" and s.bot_name.casefold() == conn.name.casefold():
                s.bot_name = pick_name(self.names_in_use(exclude=s))

    def assign_slot(self, conn):
        if not conn.wants_play or conn.slot is not None:
            return
        target = None
        for s in self.slots:
            if s.kind == "empty":
                target = s
                break
        if target is None and self.state == "lobby":
            for s in self.slots:
                if s.kind == "bot":
                    target = s
                    break
        if target is None:
            return
        target.kind = "human"
        target.conn = conn
        target.bot = None
        target.left = False
        conn.slot = target.id
        conn.send({"t": "role", "slot": target.id})

    def pick_host(self):
        if self.host and not self.host.closed:
            return
        self.host = None
        if self.host_token is None:
            for c in self.conns:
                if c.slot is not None:
                    self.host = c
                    return

    # --- connection handling ------------------------------------------
    async def handle(self, reader, writer):
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        conn = Conn(writer)
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=10)
            hello = protocol.decode(line) if line else None
            if not hello or hello.get("t") != "hello":
                return
            conn.rx_bytes += len(line)
            conn.rx_msgs += 1
            # Names come from the Iliad list. One that isn't on it, or that
            # another player already has, is swapped for a free one.
            name = canonical(hello.get("name"))
            if name is None or name.casefold() in {c.name.casefold() for c in self.conns}:
                name = pick_name(self.names_in_use())
            conn.name = name
            conn.wants_play = not hello.get("spectate")
            conn.hostname = str(hello.get("hostname") or "")[:32]
            conn.system = str(hello.get("system") or "")[:40]
            self.set_term(conn, hello.get("term"))
            self.conns.append(conn)
            self.rename_clashing_bots(conn)
            if self.host_token and hello.get("token") == self.host_token:
                self.host = conn
            self.assign_slot(conn)
            self.pick_host()
            conn.send({"t": "welcome", "you": conn.cid, "slot": conn.slot, "name": conn.name,
                       "w": self.w, "h": self.h,
                       "seen_as": [conn.ip, conn.port]})
            self.send_lobby()
            if self.state == "playing" and self.round is not None:
                conn.send({"t": "snapshot", **self.round.snapshot(),
                           "scores": self.score_list(), "target": self.target})
            while True:
                line = await reader.readline()
                if not line:
                    break
                conn.rx_bytes += len(line)
                conn.rx_msgs += 1
                try:
                    msg = protocol.decode(line)
                except ValueError:
                    continue
                if msg:
                    self.on_message(conn, msg)
        except (asyncio.TimeoutError, ConnectionError, ValueError):
            pass
        finally:
            self.drop(conn)
            try:
                writer.close()
            except Exception:
                pass

    def set_term(self, conn, term):
        if (isinstance(term, list) and len(term) == 2
                and all(isinstance(v, int) and 0 < v < 1000 for v in term)):
            conn.term = (term[0], term[1])

    def drop(self, conn):
        conn.closed = True
        if conn not in self.conns:
            return
        self.conns.remove(conn)
        if conn.slot is not None:
            s = self.slots[conn.slot - 1]
            if s.conn is conn:
                if self.state == "playing":
                    s.left = True
                    s.conn = None
                    if self.round and s.id in self.round.cycles:
                        self.round.kill(s.id)
                else:
                    s.clear()
        if self.host is conn:
            self.host = None
            self.pick_host()
        self.send_lobby()

    def on_message(self, conn, msg):
        t = msg.get("t")
        if t == "ping":
            conn.send({"t": "pong", "id": msg.get("id")})
            rtt = msg.get("rtt")
            if isinstance(rtt, (int, float)) and 0 <= rtt < 60000:
                if conn.rtt is not None:
                    dev = abs(rtt - conn.rtt)
                    conn.jitter = round(dev if conn.jitter is None
                                        else 0.8 * conn.jitter + 0.2 * dev, 2)
                conn.rtt = round(float(rtt), 2)
            return
        if t == "term":
            old = conn.term
            self.set_term(conn, [msg.get("cols"), msg.get("rows")])
            if conn.term != old and self.state == "lobby":
                self.send_lobby()
            return
        if t == "input":
            if self.state == "playing" and self.round and conn.slot:
                c = self.round.cycles.get(conn.slot)
                if c and c.alive:
                    c.queue_turn(msg.get("dir"))
            return
        if t == "boost":
            if self.state == "playing" and self.round and conn.slot:
                c = self.round.cycles.get(conn.slot)
                if c and c.alive:
                    c.request_boost(self.round.tick)
            return
        if t == "speedup":
            if conn is self.host and self.speed == 1 and self.only_bots_left():
                self.speed = FAST_FORWARD
                self.broadcast({"t": "speed", "x": self.speed})
            return
        if conn is not self.host or self.state != "lobby":
            return
        if t == "fill_bots":
            diff = msg.get("difficulty", "medium")
            for s in self.slots:
                if s.kind == "empty":
                    self.make_bot(s, diff if diff in DIFFICULTIES else "medium")
        elif t == "cycle_slot":
            # empty -> easy -> medium -> hard -> empty (humans unaffected)
            sid = msg.get("slot")
            if isinstance(sid, int) and 1 <= sid <= NUM_SLOTS:
                s = self.slots[sid - 1]
                if s.kind == "empty":
                    self.make_bot(s, "easy")
                elif s.kind == "bot":
                    i = DIFFICULTIES.index(s.difficulty)
                    if i + 1 < len(DIFFICULTIES):
                        self.make_bot(s, DIFFICULTIES[i + 1])
                    else:
                        s.clear()
        elif t == "toggle":
            if msg.get("setting") == "vanish":
                self.vanish = not self.vanish
            elif msg.get("setting") == "pickups":
                self.pickups = not self.pickups
        elif t == "set_target":
            n = msg.get("n")
            if isinstance(n, int):
                self.target = max(1, min(25, n))
        elif t == "start":
            self.try_start()
            return
        self.send_lobby()

    # --- match flow ---------------------------------------------------
    def score_list(self):
        return {str(k): v for k, v in self.scores.items()}

    def active_slots(self):
        return [s for s in self.slots if s.kind != "empty"]

    def try_start(self):
        if self.state != "lobby" or len(self.active_slots()) < 2:
            return False
        self.state = "playing"
        self.match_task = asyncio.ensure_future(self.run_match())
        return True

    async def run_match(self):
        self.state = "playing"
        players = self.active_slots()
        ids = [s.id for s in players]
        self.scores = {sid: 0 for sid in ids}
        self.send_lobby()
        winner = None
        try:
            while winner is None:
                # Humans who left between rounds are replaced by bots.
                for s in self.slots:
                    if s.id in ids and s.kind == "human" and s.conn is None:
                        self.make_bot(s, "medium")
                if not any(s.kind == "human" for s in self.slots) and self.demo is None \
                        and not self.conns:
                    break
                await self.play_round(ids)
                for sid, sc in self.scores.items():
                    if sc >= self.target:
                        winner = sid
                if winner is None:
                    await asyncio.sleep(ROUND_END_PAUSE)
            if winner is not None:
                self.broadcast({"t": "match_end", "winner": winner,
                                "name": self.slots[winner - 1].name,
                                "scores": self.score_list()})
                await asyncio.sleep(MATCH_END_PAUSE)
        finally:
            self.round = None
            self.state = "lobby"
            for s in self.slots:
                if s.kind == "human" and s.conn is None:
                    s.clear()
            for c in self.conns:
                self.assign_slot(c)
            self.pick_host()
            self.send_lobby()

    async def play_round(self, ids):
        # Re-fit every round so a player who resized their terminal is covered.
        self.w, self.h = self.planned_arena()
        rnd = Round(self.w, self.h, [(sid, self.slots[sid - 1].name) for sid in ids],
                    vanish=self.vanish, pickups=self.pickups)
        self.round = rnd
        self.speed = 1
        self.broadcast({"t": "round_start", **rnd.snapshot(),
                        "scores": self.score_list(), "target": self.target})
        for n in range(COUNTDOWN_SECS, 0, -1):
            self.broadcast({"t": "countdown", "n": n})
            await asyncio.sleep(1)
        for s in self.slots:
            if s.id in ids and s.kind == "human" and s.conn is None:
                rnd.kill(s.id)
        self.broadcast({"t": "countdown", "n": 0})

        next_t = time.monotonic()
        while not rnd.over:
            period = 1.0 / (TICK_HZ * self.speed)
            t0 = time.perf_counter()
            for sid in ids:
                s = self.slots[sid - 1]
                c = rnd.cycles[sid]
                if s.bot is not None and c.alive and rnd.will_move(c):
                    s.bot.act(rnd, c)
            moves, deaths = rnd.step()
            msg = {
                "t": "tick", "tick": rnd.tick,
                "moves": [list(m) for m in moves],
                "deaths": deaths,
                "boost": {str(c.id): [round(c.boost), c.boosting]
                          for c in rnd.cycles.values()},
            }
            # Only include the optional fields when something happened, so a
            # typical tick message stays small (worth pointing out in class).
            if rnd.causes:
                msg["causes"] = {str(k): v for k, v in rnd.causes.items()}
            if rnd.cleared:
                msg["cleared"] = rnd.cleared
            if rnd.picked:
                msg["picked"] = rnd.picked
            msg["pickup"] = list(rnd.pickup) if rnd.pickup else None
            self.broadcast(msg)
            self._ticks_since_report += 1
            took = (time.perf_counter() - t0) * 1000
            self.tick_ms = took if self.tick_ms == 0 else 0.9 * self.tick_ms + 0.1 * took
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                next_t = time.monotonic()
                await asyncio.sleep(0)
        self.speed = 1   # fast-forward lasts only for the rest of this round
        win = rnd.winner()
        if win is not None:
            self.scores[win] = self.scores.get(win, 0) + 1
        self.broadcast({"t": "round_end", "winner": win,
                        "name": self.slots[win - 1].name if win else None,
                        "scores": self.score_list(), "stats": rnd.stats()})

    # --- demo mode ----------------------------------------------------
    async def demo_loop(self):
        while True:
            if self.state == "lobby":
                for s in self.slots:
                    if s.kind == "empty":
                        self.make_bot(s, self.demo)
                self.try_start()
            await asyncio.sleep(1)

    # --- entry --------------------------------------------------------
    async def watch_parent(self):
        """In host mode, stop when the host's game process is gone (even if it
        was killed without a chance to clean up)."""
        while True:
            await asyncio.sleep(1)
            if os.getppid() != self.parent_pid:
                os._exit(0)

    async def serve(self):
        server = await asyncio.start_server(self.handle, self.bind, self.port,
                                            reuse_address=True)
        if self.ready is not None:
            self.ready.set()
        asyncio.ensure_future(self.net_loop())
        if self.parent_pid:
            asyncio.ensure_future(self.watch_parent())
        if self.demo is not None:
            asyncio.ensure_future(self.demo_loop())
        async with server:
            await server.serve_forever()
