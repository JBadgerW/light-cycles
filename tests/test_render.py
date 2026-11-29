"""Incremental drawing must produce exactly the same screen as a full redraw."""

import random
import unittest
from unittest import mock

from lightcycles import client
from lightcycles.bots import Bot
from lightcycles.game import Round


class FakeWin:
    def __init__(self, rows, cols):
        self.rows, self.cols = rows, cols
        self.erase()

    def getmaxyx(self):
        return self.rows, self.cols

    def erase(self):
        self.grid = [[(" ", 0)] * self.cols for _ in range(self.rows)]

    def addstr(self, y, x, text, attr=0):
        for i, ch in enumerate(text):
            if 0 <= x + i < self.cols:
                self.grid[y][x + i] = (ch, attr if ch != " " else 0)

    def text(self):
        return "\n".join("".join(c for c, _ in row) for row in self.grid)


class FakeNet:
    local = ("127.0.0.1", 5000)
    rtt = jitter = None
    rx_bytes = rx_msgs = tx_bytes = tx_msgs = 0

    def log_snapshot(self):
        return []

    def send(self, msg):
        pass


def tick_msg(rnd, moves, deaths):
    msg = {"t": "tick", "tick": rnd.tick, "moves": [list(m) for m in moves],
           "deaths": deaths,
           "boost": {str(c.id): [round(c.boost), c.boosting] for c in rnd.cycles.values()},
           "pickup": list(rnd.pickup) if rnd.pickup else None}
    if rnd.causes:
        msg["causes"] = {str(k): v for k, v in rnd.causes.items()}
    if rnd.cleared:
        msg["cleared"] = rnd.cleared
    if rnd.picked:
        msg["picked"] = rnd.picked
    return msg


class RenderTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(client.curses, "color_pair", lambda n: n << 8)
        p.start()
        self.addCleanup(p.stop)

    def play_and_compare(self, vanish, panel):
        w, h = 40, 16
        rnd = Round(w, h, [(i, f"bot{i}") for i in range(1, 5)],
                    vanish=vanish, pickups=True, rng=random.Random(3))
        bots = {i: Bot("medium", random.Random(i)) for i in range(1, 5)}
        cols = w + 2 + (1 + client.PANEL_W if panel else 0)
        cl = client.Client(FakeNet(), "me", glyph_set="unicode")
        cl.handle({"t": "round_start", **rnd.snapshot(), "scores": {}, "target": 5})
        inc = FakeWin(h + 4, cols)
        client.draw_game_full(inc, cl)
        cl.full = cl.dirty = False
        fulls = 0
        while not rnd.over:
            for cid, bot in bots.items():
                c = rnd.cycles[cid]
                if c.alive and rnd.will_move(c):
                    bot.act(rnd, c)
            moves, deaths = rnd.step()
            cl.handle(tick_msg(rnd, moves, deaths))
            if cl.full:
                client.draw_game_full(inc, cl)
                fulls += 1
            else:
                client.draw_game_update(inc, cl, with_panel=True)
            cl.full = cl.dirty = False
            cl.dirty_cells.clear()
        ref = FakeWin(h + 4, cols)
        client.draw_game_full(ref, cl)
        self.assertEqual(inc.text(), ref.text())
        self.assertEqual(inc.grid, ref.grid)
        return rnd.tick, fulls

    def test_incremental_matches_full_with_vanishing_trails(self):
        ticks, fulls = self.play_and_compare(vanish=True, panel=False)
        self.assertEqual(fulls, 0)          # nothing needed a full redraw
        self.assertGreater(ticks, 50)

    def test_incremental_matches_full_with_kept_trails(self):
        _, fulls = self.play_and_compare(vanish=False, panel=False)
        self.assertGreater(fulls, 0)        # a crash redraws to dim the trail

    def test_incremental_matches_full_with_panel(self):
        self.play_and_compare(vanish=True, panel=True)


class FastForwardTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(client.curses, "color_pair", lambda n: n << 8)
        p.start()
        self.addCleanup(p.stop)

    def make_client(self, host=True):
        sent = []
        net = FakeNet()
        net.send = sent.append
        cl = client.Client(net, "me", glyph_set="unicode")
        cl.me = 7
        rnd = Round(76, 16, [(i, f"r{i}") for i in range(1, 5)])
        cl.handle({"t": "lobby", "state": "playing", "host": 7 if host else 8,
                   "target": 5,
                   "slots": [{"id": 1, "kind": "human"}, {"id": 2, "kind": "bot"},
                             {"id": 3, "kind": "bot"}, {"id": 4, "kind": "bot"}]})
        cl.handle({"t": "round_start", **rnd.snapshot(), "scores": {}, "target": 5})
        return cl, sent

    def ggg(self, cl):
        for _ in range(3):
            cl.on_key(ord("g"))

    def header(self, cl):
        win = FakeWin(20, 120)
        client.draw_game_full(win, cl)
        return win.text().splitlines()[0]

    def test_ggg_needs_only_bots_alive(self):
        cl, sent = self.make_client()
        self.ggg(cl)
        self.assertEqual(sent, [])
        self.assertNotIn("ggg", self.header(cl))
        cl.cycles[1].alive = False
        self.assertIn("[ggg] Go! Go! Go!", self.header(cl))
        self.ggg(cl)
        self.assertEqual(sent, [{"t": "speedup"}])
        cl.handle({"t": "speed", "x": 4})
        self.assertIn("Bots at 4x", self.header(cl))
        cl.flash = None
        self.assertNotIn("ggg", self.header(cl))   # already sped up

    def test_ggg_is_host_only(self):
        cl, sent = self.make_client(host=False)
        cl.cycles[1].alive = False
        self.ggg(cl)
        self.assertEqual(sent, [])
        self.assertNotIn("ggg", self.header(cl))

    def test_slow_g_presses_do_not_count(self):
        cl, sent = self.make_client()
        cl.cycles[1].alive = False
        with mock.patch.object(client.time, "monotonic", side_effect=[0.0, 1.0, 2.0]):
            self.ggg(cl)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
