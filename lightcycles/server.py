"""Authoritative asyncio game server: lobby, match flow, tick loop, bots."""

import asyncio
import socket
import time

from . import protocol
from .bots import Bot, DIFFICULTIES
from .game import NUM_SLOTS, Round, TICK_HZ

COUNTDOWN_SECS = 3
ROUND_END_PAUSE = 3.0
MATCH_END_PAUSE = 6.0
MAX_NAME = 16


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

    def send(self, msg):
        if self.closed or self.writer.is_closing():
            return
        try:
            self.writer.write(protocol.encode(msg))
        except (ConnectionError, RuntimeError):
            self.closed = True


class Slot:
    def __init__(self, sid):
        self.id = sid
        self.kind = "empty"   # empty | human | bot
        self.conn = None
        self.difficulty = "medium"
        self.bot = None
        self.left = False     # human disconnected mid-match

    @property
    def name(self):
        if self.kind == "human":
            return self.conn.name if self.conn else "(left)"
        if self.kind == "bot":
            return {"easy": "EasyBot", "medium": "MedBot", "hard": "HardBot"}[self.difficulty]
        return ""

    def make_bot(self, difficulty):
        self.kind = "bot"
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
    def __init__(self, port=protocol.DEFAULT_PORT, width=76, height=34,
                 host_token=None, demo=None, target=5, bind="0.0.0.0",
                 vanish=False, pickups=True):
        self.port = port
        self.bind = bind
        self.w, self.h = width, height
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
        self.ready = None   # threading.Event set once listening (optional)

    # --- messaging ----------------------------------------------------
    def broadcast(self, msg):
        data = protocol.encode(msg)
        for c in list(self.conns):
            if not c.closed and not c.writer.is_closing():
                try:
                    c.writer.write(data)
                except (ConnectionError, RuntimeError):
                    c.closed = True

    def lobby_msg(self):
        return {
            "t": "lobby",
            "state": self.state,
            "slots": [{"id": s.id, "kind": s.kind, "name": s.name,
                       "difficulty": s.difficulty} for s in self.slots],
            "target": self.target,
            "vanish": self.vanish,
            "pickups": self.pickups,
            "spectators": sum(1 for c in self.conns if c.slot is None),
            "host": self.host.cid if self.host else None,
            "ip": self.ip, "port": self.port,
            "scores": {str(k): v for k, v in self.scores.items()},
        }

    def send_lobby(self):
        self.broadcast(self.lobby_msg())

    # --- slots --------------------------------------------------------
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
            conn.name = (str(hello.get("name") or "player").strip()
                         or "player")[:MAX_NAME]
            conn.wants_play = not hello.get("spectate")
            self.conns.append(conn)
            if self.host_token and hello.get("token") == self.host_token:
                self.host = conn
            self.assign_slot(conn)
            self.pick_host()
            conn.send({"t": "welcome", "you": conn.cid, "slot": conn.slot,
                       "w": self.w, "h": self.h})
            self.send_lobby()
            if self.state == "playing" and self.round is not None:
                conn.send({"t": "snapshot", **self.round.snapshot(),
                           "scores": self.score_list(), "target": self.target})
            while True:
                line = await reader.readline()
                if not line:
                    break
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
        if conn is not self.host or self.state != "lobby":
            return
        if t == "fill_bots":
            diff = msg.get("difficulty", "medium")
            for s in self.slots:
                if s.kind == "empty":
                    s.make_bot(diff if diff in DIFFICULTIES else "medium")
        elif t == "cycle_slot":
            # empty -> easy -> medium -> hard -> empty (humans unaffected)
            sid = msg.get("slot")
            if isinstance(sid, int) and 1 <= sid <= NUM_SLOTS:
                s = self.slots[sid - 1]
                if s.kind == "empty":
                    s.make_bot("easy")
                elif s.kind == "bot":
                    i = DIFFICULTIES.index(s.difficulty)
                    if i + 1 < len(DIFFICULTIES):
                        s.make_bot(DIFFICULTIES[i + 1])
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
                        s.make_bot("medium")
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
        rnd = Round(self.w, self.h, [(sid, self.slots[sid - 1].name) for sid in ids],
                    vanish=self.vanish, pickups=self.pickups)
        self.round = rnd
        self.broadcast({"t": "round_start", **rnd.snapshot(),
                        "scores": self.score_list(), "target": self.target})
        for n in range(COUNTDOWN_SECS, 0, -1):
            self.broadcast({"t": "countdown", "n": n})
            await asyncio.sleep(1)
        for s in self.slots:
            if s.id in ids and s.kind == "human" and s.conn is None:
                rnd.kill(s.id)
        self.broadcast({"t": "countdown", "n": 0})

        period = 1.0 / TICK_HZ
        next_t = time.monotonic()
        while not rnd.over:
            for sid in ids:
                s = self.slots[sid - 1]
                c = rnd.cycles[sid]
                if s.bot is not None and c.alive and rnd.will_move(c):
                    s.bot.act(rnd, c)
            moves, deaths = rnd.step()
            self.broadcast({
                "t": "tick", "tick": rnd.tick,
                "moves": [list(m) for m in moves],
                "deaths": deaths,
                "cleared": rnd.cleared,
                "picked": rnd.picked,
                "pickup": list(rnd.pickup) if rnd.pickup else None,
                "boost": {str(c.id): [round(c.boost), c.boosting]
                          for c in rnd.cycles.values()},
            })
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                next_t = time.monotonic()
                await asyncio.sleep(0)
        win = rnd.winner()
        if win is not None:
            self.scores[win] = self.scores.get(win, 0) + 1
        self.broadcast({"t": "round_end", "winner": win,
                        "name": self.slots[win - 1].name if win else None,
                        "scores": self.score_list()})

    # --- demo mode ----------------------------------------------------
    async def demo_loop(self):
        while True:
            if self.state == "lobby":
                for s in self.slots:
                    if s.kind == "empty":
                        s.make_bot(self.demo)
                self.try_start()
            await asyncio.sleep(1)

    # --- entry --------------------------------------------------------
    async def serve(self):
        server = await asyncio.start_server(self.handle, self.bind, self.port,
                                            reuse_address=True)
        if self.ready is not None:
            self.ready.set()
        if self.demo is not None:
            asyncio.ensure_future(self.demo_loop())
        async with server:
            await server.serve_forever()
