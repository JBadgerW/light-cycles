import asyncio
import json
import unittest

from src import server as srv
from src.names import ILIAD_NAMES
from src.server import GameServer


async def read_until(reader, pred, timeout=30):
    async def go():
        while True:
            line = await reader.readline()
            if not line:
                raise EOFError
            msg = json.loads(line)
            if pred(msg):
                return msg
    return await asyncio.wait_for(go(), timeout)


async def send(writer, msg):
    writer.write((json.dumps(msg) + "\n").encode())
    await writer.drain()


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        srv.COUNTDOWN_SECS = 0
        srv.ROUND_END_PAUSE = 0
        srv.MATCH_END_PAUSE = 0
        self.server = GameServer(port=0, width=30, height=16, host_token="tok",
                                 target=1, bind="127.0.0.1")
        self.listener = await asyncio.start_server(self.server.handle, "127.0.0.1", 0)
        self.port = self.listener.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        # close any connections a failed test left open, so teardown can't hang
        for c in list(self.server.conns):
            c.writer.close()
        self.listener.close()
        await self.listener.wait_closed()

    async def connect(self, name, **extra):
        r, w = await asyncio.open_connection("127.0.0.1", self.port)
        await send(w, {"t": "hello", "name": name, **extra})
        welcome = await read_until(r, lambda m: m["t"] == "welcome")
        return r, w, welcome

    async def test_lobby_slots_and_spectators(self):
        r1, w1, wel1 = await self.connect("Hektor", token="tok")
        r2, w2, wel2 = await self.connect("Helen")
        r3, w3, wel3 = await self.connect("eve", spectate=True)
        self.assertEqual((wel1["slot"], wel2["slot"], wel3["slot"]), (1, 2, None))
        lob = await read_until(r1, lambda m: m["t"] == "lobby" and m["spectators"] == 1)
        self.assertEqual(lob["host"], wel1["you"])
        # non-host commands are ignored
        await send(w2, {"t": "fill_bots"})
        await send(w1, {"t": "fill_bots", "difficulty": "hard"})
        lob = await read_until(r1, lambda m: m["t"] == "lobby"
                               and all(s["kind"] != "empty" for s in m["slots"]))
        self.assertEqual([s["kind"] for s in lob["slots"]], ["human", "human", "bot", "bot"])
        self.assertTrue(lob["vanish"])
        await send(w1, {"t": "toggle", "setting": "vanish"})
        lob = await read_until(r1, lambda m: m["t"] == "lobby" and not m["vanish"])
        self.assertTrue(lob["pickups"])
        for w in (w1, w2, w3):
            w.close()

    async def test_full_match_with_bots_and_disconnect(self):
        r1, w1, _ = await self.connect("Hektor", token="tok")
        r2, w2, _ = await self.connect("Helen")
        await send(w1, {"t": "fill_bots", "difficulty": "easy"})
        await send(w1, {"t": "start"})
        await read_until(r1, lambda m: m["t"] == "round_start")
        # alice disconnects mid-round: her cycle must crash
        w2.close()
        tick = await read_until(r1, lambda m: m["t"] == "tick" and 2 in m["deaths"])
        self.assertIn(2, tick["deaths"])
        self.assertEqual(tick["cleared"], [2])  # vanish is on by default
        # host steers (just to exercise the path) and waits for the match end
        await send(w1, {"t": "input", "dir": "D"})
        round_ends = []
        while True:
            m = await read_until(r1, lambda m: m["t"] in ("round_end", "match_end"),
                                 timeout=120)
            if m["t"] == "match_end":
                break
            round_ends.append(m)
        # alice crashed in round 1, so she can't have won it
        self.assertNotEqual(round_ends[0]["winner"], 2)
        lob = await read_until(r1, lambda m: m["t"] == "lobby" and m["state"] == "lobby")
        if len(round_ends) == 1:
            self.assertIn(m["winner"], (1, 3, 4))
            self.assertEqual(lob["slots"][1]["kind"], "empty")
        else:
            # round 1 was a draw: alice's slot rode later rounds as a bot
            self.assertEqual(lob["slots"][1]["kind"], "bot")
        w1.close()

    async def test_names_must_come_from_the_list_and_be_unique(self):
        r1, w1, wel1 = await self.connect("hektor", token="tok")
        self.assertEqual(wel1["name"], "Hektor")              # the list's spelling
        r2, w2, wel2 = await self.connect("Hektor")
        r3, w3, wel3 = await self.connect("Menalaos")         # not on the list
        names = {wel1["name"], wel2["name"], wel3["name"]}
        self.assertEqual(len(names), 3)
        for n in (wel2["name"], wel3["name"]):
            self.assertIn(n, ILIAD_NAMES)
        for w in (w1, w2, w3):
            w.close()

    async def test_ping_term_and_net_report(self):
        self.server.forced_w = self.server.forced_h = None   # use auto-fit
        r1, w1, wel = await self.connect("Hektor", token="tok", hostname="dell-07",
                                         term=[170, 48])
        self.assertEqual(wel["seen_as"][0], "127.0.0.1")
        await send(w1, {"t": "ping", "id": 5})
        pong = await read_until(r1, lambda m: m["t"] == "pong")
        self.assertEqual(pong["id"], 5)
        await send(w1, {"t": "ping", "id": 6, "rtt": 2.5})
        await read_until(r1, lambda m: m["t"] == "pong" and m["id"] == 6)
        await send(w1, {"t": "term", "cols": 120, "rows": 40})
        lob = await read_until(r1, lambda m: m["t"] == "lobby"
                               and m["slots"][0]["term"] == [120, 40])
        self.assertEqual(lob["arena"], [120 - 2 - 41, 36])
        for c in self.server.conns:
            c.update_rates(1.0)
        net = self.server.net_msg()
        me = net["conns"][0]
        self.assertEqual(me["rtt"], 2.5)
        self.assertEqual(me["hostname"], "dell-07")
        self.assertEqual(me["mac"], "this machine")
        self.assertGreater(me["rx"][1], 3)
        self.assertGreater(me["tx"][0], 100)
        w1.close()

    async def test_ggg_fast_forwards_only_when_bots_are_left(self):
        r1, w1, _ = await self.connect("Hektor", token="tok")
        r2, w2, _ = await self.connect("Helen")
        await send(w1, {"t": "fill_bots", "difficulty": "hard"})
        await send(w1, {"t": "start"})
        await read_until(r1, lambda m: m["t"] == "tick")
        # humans still riding: ignored
        await send(w1, {"t": "speedup"})
        await read_until(r1, lambda m: m["t"] == "tick" and m["tick"] > 2)
        self.assertEqual(self.server.speed, 1)
        # both humans gone (alice leaves, host drives into a wall)
        w2.close()
        dead = set()
        while not {1, 2} <= dead:
            m = await read_until(r1, lambda m: m["t"] in ("tick", "round_end"))
            self.assertEqual(m["t"], "tick", "round ended before bots were alone")
            dead.update(m["deaths"])
        self.assertTrue(self.server.only_bots_left())
        await send(w1, {"t": "speedup"})
        m = await read_until(r1, lambda m: m["t"] in ("speed", "round_end"))
        self.assertEqual(m, {"t": "speed", "x": srv.FAST_FORWARD})
        self.assertEqual(self.server.net_msg()["server"]["target_hz"],
                         srv.TICK_HZ * srv.FAST_FORWARD)
        # the next round starts at normal speed again
        await read_until(r1, lambda m: m["t"] in ("round_start", "match_end"), timeout=120)
        self.assertEqual(self.server.speed, 1)
        w1.close()

    async def test_late_joiner_gets_snapshot(self):
        r1, w1, _ = await self.connect("Hektor", token="tok")
        await send(w1, {"t": "fill_bots", "difficulty": "medium"})
        await send(w1, {"t": "start"})
        await read_until(r1, lambda m: m["t"] == "tick" and m["tick"] > 5)
        r2, w2, wel = await self.connect("late")
        self.assertIsNone(wel["slot"])  # all slots in use during a match
        snap = await read_until(r2, lambda m: m["t"] == "snapshot")
        self.assertEqual(len(snap["cycles"]), 4)
        self.assertGreater(len(snap["cycles"][0]["trail"]), 1)
        w1.close(); w2.close()


if __name__ == "__main__":
    unittest.main()
