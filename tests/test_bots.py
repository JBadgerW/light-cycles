import random
import time
import unittest

from lightcycles.bots import Bot, DIFFICULTIES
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


if __name__ == "__main__":
    unittest.main()
