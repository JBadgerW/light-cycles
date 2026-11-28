import os
import unittest
from unittest import mock

from lightcycles import glyphs
from lightcycles.client import trail_glyph
from lightcycles.server import MAX_H, MAX_W, MIN_H, MIN_W, arena_for, arp_table


class ArenaFitTests(unittest.TestCase):
    def test_default_without_terminals(self):
        self.assertEqual(arena_for([]), (76, 34))

    def test_smallest_terminal_wins_and_panel_is_reserved(self):
        w, h = arena_for([(170, 48), (120, 40)])
        self.assertEqual(h, 36)
        self.assertEqual(w, 120 - 2 - 41)

    def test_narrow_terminal_drops_panel(self):
        w, _ = arena_for([(80, 24)])
        self.assertEqual(w, 78)

    def test_clamped(self):
        self.assertEqual(arena_for([(400, 200)]), (MAX_W, MAX_H))
        self.assertEqual(arena_for([(20, 10)]), (MIN_W, MIN_H))

    def test_forced_size(self):
        self.assertEqual(arena_for([(80, 24)], 50, 20), (50, 20))


class ArpTests(unittest.TestCase):
    def test_parses_proc_net_arp(self):
        import tempfile
        text = ("IP address       HW type     Flags       HW address            Mask     Device\n"
                "10.0.0.7         0x1         0x2         aa:bb:cc:dd:ee:ff     *        wlan0\n"
                "10.0.0.9         0x1         0x0         00:00:00:00:00:00     *        wlan0\n")
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write(text)
        try:
            self.assertEqual(arp_table(f.name), {"10.0.0.7": "aa:bb:cc:dd:ee:ff"})
        finally:
            os.unlink(f.name)

    def test_missing_file(self):
        self.assertEqual(arp_table("/nonexistent/arp"), {})


class GlyphTests(unittest.TestCase):
    def test_every_set_draws_every_turn(self):
        for name, G in glyphs.SETS.items():
            for came in "UDLR":
                for out in "UDLR":
                    if out == {"U": "D", "D": "U", "L": "R", "R": "L"}[came]:
                        continue
                    g = trail_glyph(came, out, G)
                    self.assertIn(g, G["trail"].values(), (name, came, out))
        G = glyphs.UNICODE
        self.assertEqual(trail_glyph("R", "U", G), "┘")
        self.assertEqual(trail_glyph("U", "R", G), "┌")
        self.assertEqual(trail_glyph("R", "R", G), "─")

    def test_detect(self):
        with mock.patch.dict(os.environ, {"TERM": "linux"}), \
                mock.patch("locale.getpreferredencoding", return_value="UTF-8"):
            self.assertEqual(glyphs.detect(), "console")
        with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}), \
                mock.patch("locale.getpreferredencoding", return_value="UTF-8"):
            self.assertEqual(glyphs.detect(), "unicode")
        with mock.patch("locale.getpreferredencoding", return_value="ANSI_X3.4-1968"):
            self.assertEqual(glyphs.detect(), "ascii")

    def test_console_set_avoids_risky_characters(self):
        # The Linux console font reliably has box lines, the full block and Latin-1.
        allowed = set("─│┌┐└┘█") | {chr(c) for c in range(32, 256)}
        G = glyphs.CONSOLE
        for key, val in G.items():
            if key == "title":
                chars = "".join(val)
            elif key == "trail":
                chars = "".join(val.values())
            elif isinstance(val, tuple):
                chars = "".join(val)
            else:
                chars = val
            bad = set(chars) - allowed
            self.assertFalse(bad, (key, bad))


if __name__ == "__main__":
    unittest.main()
