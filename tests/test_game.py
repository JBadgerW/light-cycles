import unittest

from lightcycles.game import (BOOST_DRAIN, BOOST_MAX, NORMAL_PERIOD,
                              PICKUP_FIRST_TICK, PICKUP_RESPAWN, Round,
                              start_positions)


def run_ticks(rnd, n):
    out = []
    for _ in range(n):
        out.append(rnd.step())
    return out


class GameTests(unittest.TestCase):
    def test_normal_speed_moves_every_other_tick(self):
        r = Round(40, 20, [(1, "a"), (2, "b")])
        c = r.cycles[1]
        x0 = c.x
        run_ticks(r, NORMAL_PERIOD * 3)
        self.assertEqual(c.x, x0 + 3)
        self.assertEqual(len(c.trail), 4)

    def test_reverse_is_ignored_and_turns_queue(self):
        r = Round(40, 20, [(1, "a"), (2, "b")])
        c = r.cycles[1]  # heading R
        c.queue_turn("L")
        self.assertEqual(c.queue, [])
        c.queue_turn("D")
        c.queue_turn("L")   # U-turn via two queued turns is fine
        c.queue_turn("U")   # queue full
        self.assertEqual(c.queue, ["D", "L"])

    def test_wall_collision(self):
        r = Round(20, 12, [(1, "a"), (2, "b")])
        c = r.cycles[1]
        c.queue_turn("U")
        for _ in range(100):
            r.step()
            if not c.alive:
                break
        self.assertFalse(c.alive)
        self.assertEqual(c.y, 0)
        self.assertTrue(r.over)
        self.assertEqual(r.winner(), 2)

    def test_head_on_both_die(self):
        r = Round(40, 20, [(1, "a"), (2, "b")])
        a, b = r.cycles[1], r.cycles[2]
        # place them facing each other with one gap cell between
        for c in (a, b):
            r.grid[c.y * r.w + c.x] = 0
        a.x, a.y, a.dir = 10, 10, "R"
        b.x, b.y, b.dir = 12, 10, "L"
        r.grid[10 * r.w + 10] = 1
        r.grid[10 * r.w + 12] = 2
        moves, deaths = run_ticks(r, 2)[-1]
        self.assertEqual(sorted(deaths), [1, 2])
        self.assertTrue(r.over)
        self.assertIsNone(r.winner())

    def test_trail_collision(self):
        r = Round(40, 20, [(1, "a"), (2, "b")])
        a = r.cycles[1]
        # build a wall of player 2's trail right in front of a
        r.grid[a.y * r.w + a.x + 1] = 2
        _, deaths = run_ticks(r, 2)[-1]
        self.assertEqual(deaths, [1])

    def test_boost_moves_every_tick_and_drains(self):
        r = Round(60, 20, [(1, "a"), (2, "b")])
        c = r.cycles[1]
        x0 = c.x
        c.request_boost(r.tick, ticks=5)
        run_ticks(r, 5)
        self.assertEqual(c.x, x0 + 5)
        self.assertAlmostEqual(c.boost, BOOST_MAX - 5 * BOOST_DRAIN)
        run_ticks(r, 2)
        self.assertFalse(c.boosting)
        # no passive regen: only a pickup refills the meter
        self.assertAlmostEqual(c.boost, BOOST_MAX - 5 * BOOST_DRAIN)

    def test_kill_reported_on_next_tick(self):
        r = Round(40, 20, [(1, "a"), (2, "b"), (3, "c")])
        r.kill(3)
        _, deaths = r.step()
        self.assertIn(3, deaths)
        _, deaths = r.step()
        self.assertNotIn(3, deaths)

    def test_vanish_clears_dead_trail(self):
        r = Round(40, 20, [(1, "a"), (2, "b"), (3, "c")], vanish=True)
        run_ticks(r, 6)
        a = r.cycles[1]
        self.assertGreater(r.grid.count(1), 1)
        r.kill(1)
        r.step()
        self.assertEqual(r.grid.count(1), 0)
        self.assertEqual(r.cleared, [1])
        self.assertEqual(a.trail, [])
        self.assertGreater(r.grid.count(2), 1)  # others untouched

    def test_trails_stay_without_vanish(self):
        r = Round(40, 20, [(1, "a"), (2, "b"), (3, "c")])
        run_ticks(r, 6)
        n = r.grid.count(1)
        r.kill(1)
        r.step()
        self.assertEqual(r.grid.count(1), n)
        self.assertEqual(r.cleared, [])

    def test_pickup_spawns_and_refills(self):
        r = Round(40, 20, [(1, "a"), (2, "b")], pickups=True)
        self.assertIsNone(r.pickup)
        run_ticks(r, PICKUP_FIRST_TICK)
        self.assertIsNotNone(r.pickup)
        px, py = r.pickup
        self.assertTrue(r.free(px, py))
        # move the pickup right in front of cycle 1 and drain its meter
        a = r.cycles[1]
        r.pickup = (a.x + 1, a.y)
        a.boost = 10
        while r.pickup and r.cycles[1].alive:
            r.step()
        self.assertEqual(r.picked, [1])
        self.assertIsNone(r.pickup)
        self.assertEqual(a.boost, BOOST_MAX)
        # exactly one respawns after the delay
        run_ticks(r, PICKUP_RESPAWN)
        self.assertIsNotNone(r.pickup)

    def test_no_pickup_when_disabled(self):
        r = Round(40, 20, [(1, "a"), (2, "b")])
        run_ticks(r, PICKUP_FIRST_TICK * 3)
        self.assertIsNone(r.pickup)

    def test_start_positions_in_bounds_and_distinct(self):
        pts = start_positions(76, 34)
        self.assertEqual(len({(x, y) for x, y, _ in pts}), 4)
        for x, y, _ in pts:
            self.assertTrue(0 <= x < 76 and 0 <= y < 34)


if __name__ == "__main__":
    unittest.main()


class StatsTests(unittest.TestCase):
    def test_crash_causes(self):
        # wall
        r = Round(20, 12, [(1, "a"), (2, "b")])
        r.cycles[1].queue_turn("U")
        while r.cycles[1].alive:
            r.step()
        self.assertEqual(r.cycles[1].cause, "wall")
        # someone else's trail
        r = Round(40, 20, [(1, "a"), (2, "b")])
        a = r.cycles[1]
        r.grid[a.y * r.w + a.x + 1] = 2
        r.step(); r.step()
        self.assertEqual(r.causes, {1: "trail:2"})
        # disconnect
        r = Round(40, 20, [(1, "a"), (2, "b"), (3, "c")])
        r.kill(3)
        r.step()
        self.assertEqual(r.causes, {3: "left"})

    def test_stats_count_distance_turns_boost(self):
        r = Round(60, 30, [(1, "a"), (2, "b")])
        a = r.cycles[1]
        run_ticks(r, 4)            # 2 cells
        a.queue_turn("D")
        run_ticks(r, 4)            # 2 more, 1 turn
        a.request_boost(r.tick, ticks=4)
        run_ticks(r, 4)            # boosting: 4 more
        st = r.stats()["1"]
        self.assertEqual(st["dist"], 8)
        self.assertEqual(st["turns"], 1)
        self.assertEqual(st["boost_s"], 0.2)
        self.assertIsNone(st["cause"])
