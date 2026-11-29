import random
import time
import unittest

from lightcycles.bots import Bot, DIFFICULTIES, ILIAD_NAMES, pick_name
from lightcycles.game import Round


def play_bot_round(difficulties, w=76, h=34, seed=0, max_ticks=20000):
    r = Round(w, h, [(i + 1, d) for i, d in enumerate(difficulties)])
    bots = {i + 1: Bot(d, random.Random(seed + i)) for i, d in enumerate(difficulties)}
    while not r.over and r.tick < max_ticks:
        for cid, bot in bots.items():
            c = r.cycles[cid]
            if c.alive and r.will_move(c):
                bot.act(r, c)
        r.step()
    return r


class BotTests(unittest.TestCase):
    def test_bot_avoids_fatal_move_when_safe_exists(self):
        for diff in DIFFICULTIES:
            r = Round(30, 15, [(1, "a"), (2, "b")])
            c = r.cycles[1]  # heading R
            r.grid[c.y * r.w + c.x + 1] = 2  # wall straight ahead
            Bot(diff, random.Random(1)).act(r, c)
            r.step(); r.step()
            self.assertTrue(c.alive, diff)

    def test_bot_rounds_terminate(self):
        for diffs in (["easy"] * 4, ["medium"] * 4, ["hard"] * 4,
                      ["easy", "medium", "hard", "hard"]):
            r = play_bot_round(diffs)
            self.assertTrue(r.over, diffs)

    def test_hard_beats_easy_usually(self):
        # Disable the think-time budget so the result doesn't depend on CPU load.
        from unittest import mock
        from lightcycles import bots
        patcher = mock.patch.object(bots, "THINK_BUDGET_S", 1e9)
        patcher.start()
        self.addCleanup(patcher.stop)
        wins = 0
        for seed in range(6):
            r = play_bot_round(["hard", "easy"], seed=seed)
            wins += r.winner() == 1
        self.assertGreaterEqual(wins, 4)

    def test_budget_reduces_search_depth_when_slow(self):
        from unittest import mock
        from lightcycles import bots
        r = Round(76, 34, [(1, "a"), (2, "b")])
        bot = Bot("hard")
        with mock.patch.object(bots, "THINK_BUDGET_S", 0.0):
            bot.act(r, r.cycles[1])
            self.assertEqual(bot.depth, 40)
            for _ in range(20):
                bot.act(r, r.cycles[1])
        self.assertEqual(bot.depth, 12)      # floor
        self.assertTrue(r.cycles[1].alive)

    def test_hard_bot_is_fast_enough(self):
        r = Round(76, 34, [(1, "a"), (2, "b"), (3, "c"), (4, "d")])
        bot = Bot("hard")
        t0 = time.perf_counter()
        for _ in range(20):
            bot.act(r, r.cycles[1])
        per_move = (time.perf_counter() - t0) / 20
        # 4 hard bots x 10 moves/sec must fit comfortably in one second
        self.assertLess(per_move, 0.01, f"{per_move*1000:.1f} ms per move")


class BotNameTests(unittest.TestCase):
    def test_pick_name_comes_from_iliad_list(self):
        self.assertIn(pick_name([]), ILIAD_NAMES)

    def test_pick_name_skips_taken_names_case_insensitively(self):
        taken = [n.lower() for n in ILIAD_NAMES if n != "Hektor"]
        for _ in range(20):
            self.assertEqual(pick_name(taken), "Hektor")

    def test_pick_name_when_all_taken_still_unique(self):
        name = pick_name(ILIAD_NAMES)
        self.assertNotIn(name, ILIAD_NAMES)

    def test_hud_fits_full_bot_names_on_default_arena(self):
        from lightcycles.client import hud_name_width
        longest = max(ILIAD_NAMES, key=len)
        names = [longest, "Hektor", "Zeus", "Helen"]
        # default arena (76 wide + border) with the side panel showing
        self.assertGreaterEqual(hud_name_width(names, 78), 9)
        self.assertEqual(hud_name_width(["Zeus", "Ares"], 78), 5)


class ServerBotNameTests(unittest.TestCase):
    def test_bots_avoid_player_and_each_other(self):
        from lightcycles.server import GameServer

        class FakeConn:
            def __init__(self, name):
                self.name = name

        srv = GameServer()
        srv.conns = [FakeConn("achilleus")]
        for _ in range(50):
            for s in srv.slots:
                s.clear()
            for s in srv.slots:
                srv.make_bot(s, "medium")
            names = [s.name.casefold() for s in srv.slots]
            self.assertEqual(len(set(names)), len(names))
            self.assertNotIn("achilleus", names)

    def test_bot_keeps_name_when_difficulty_changes(self):
        from lightcycles.server import GameServer
        srv = GameServer()
        s = srv.slots[0]
        srv.make_bot(s, "easy")
        first = s.name
        srv.make_bot(s, "hard")
        self.assertEqual(s.name, first)
        self.assertEqual(s.difficulty, "hard")

    def test_joining_player_takes_name_from_bot(self):
        from lightcycles.server import GameServer

        class FakeConn:
            def __init__(self, name):
                self.name = name

        srv = GameServer()
        s = srv.slots[0]
        srv.make_bot(s, "medium")
        conn = FakeConn(s.bot_name.upper())
        srv.conns.append(conn)
        srv.rename_clashing_bots(conn)
        self.assertNotEqual(s.name.casefold(), conn.name.casefold())


if __name__ == "__main__":
    unittest.main()
