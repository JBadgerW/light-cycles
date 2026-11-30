"""The launcher menu: key handling, the IP field, and the command it builds."""

import curses
import unittest
from unittest import mock

from lightcycles import menu as ui
from tests.test_render import FakeWin


def typed(menu, text):
    for ch in text:
        menu.on_key(ch)


class IPFieldTests(unittest.TestCase):
    def field(self, value=""):
        f = ui.IPField("ip", "IP", value)
        f.on_focus()
        return f

    def type(self, f, text):
        for ch in text:
            f.handle(ch)

    def test_full_parts_move_on_by_themselves(self):
        f = self.field()
        self.type(f, "192168100")
        self.assertEqual(f.octets, ["192", "168", "100", ""])
        self.assertEqual(f.idx, 3)

    def test_typing_or_pasting_with_dots(self):
        f = self.field()
        self.type(f, "192.168.1.20")
        self.assertEqual(f.value, "192.168.1.20")
        f = self.field()
        self.type(f, "10.0.0.5")
        self.assertEqual(f.value, "10.0.0.5")

    def test_part_over_255_moves_on(self):
        f = self.field()
        self.type(f, "26")           # 26x would be over 255, so 26 is complete
        self.assertEqual(f.idx, 1)
        self.type(f, "1.1.1")
        self.assertEqual(f.value, "26.1.1.1")

    def test_prefilled_network_starts_at_blank_part(self):
        f = self.field("192.168.1.")
        self.assertEqual(f.idx, 3)
        self.type(f, "37")
        self.assertEqual(f.value, "192.168.1.37")

    def test_arriving_at_a_part_replaces_it(self):
        f = self.field("192.168.1.37")
        f.handle(curses.KEY_LEFT)
        self.type(f, "2")
        self.assertEqual(f.value, "192.168.2.37")

    def test_backspace_walks_back_into_previous_part(self):
        f = self.field()
        self.type(f, "192.168.")
        f.handle(curses.KEY_BACKSPACE)
        self.assertEqual((f.idx, f.octets[1]), (1, "16"))
        self.assertIsNone(f.value)
        self.assertIsNotNone(f.error())

    def test_last_part_ignores_extra_digits(self):
        f = self.field("1.2.3.")
        self.type(f, "2559")
        self.assertEqual(f.value, "1.2.3.255")


class MenuTests(unittest.TestCase):
    def make(self, **saved):
        return ui.Menu(saved, my_ip="192.168.1.37", default_name="jon")

    def test_join_is_the_default_and_starts_in_the_ip_field(self):
        m = self.make()
        self.assertEqual(m.mode, "join")
        self.assertIs(m.focus, m.f["ip"])
        typed(m, "20")
        self.assertEqual(m.on_key(10), "start")
        self.assertEqual(m.argv(), ["join", "192.168.1.20", "--name", "jon"])

    def test_enter_with_missing_ip_shows_error_and_focuses_it(self):
        m = ui.Menu({}, my_ip="127.0.0.1", default_name="jon")
        m.on_key(curses.KEY_DOWN)
        self.assertIsNone(m.on_key(10))
        self.assertTrue(m.message[1])
        self.assertIs(m.focus, m.f["ip"])

    def test_join_options(self):
        m = self.make(ip="10.0.0.5", role="spectator", port=8000, glyphs="console")
        self.assertEqual(m.argv(), ["join", "10.0.0.5", "--name", "jon", "--spectate",
                                    "--port", "8000", "--glyphs", "console"])

    def test_switching_modes_with_tabs(self):
        m = self.make()
        m.on_key(curses.KEY_UP)
        self.assertIs(m.focus, m.tabs)
        m.on_key(curses.KEY_RIGHT)
        self.assertEqual(m.mode, "host")
        self.assertEqual(m.argv(), ["host", "--name", "jon"])
        m.on_key(curses.KEY_RIGHT)
        self.assertEqual(m.argv(), ["check"])
        m.on_key(curses.KEY_RIGHT)
        self.assertEqual(m.argv(), ["bench"])

    def test_host_options(self):
        m = self.make(mode="host", rounds=3, trails="keep", pickup="off", arena="70x28")
        self.assertEqual(m.argv(), ["host", "--name", "jon", "--rounds", "3", "--keep-trails",
                                    "--no-pickup", "--width", "70", "--height", "28"])

    def test_demo_server_hides_player_fields(self):
        m = self.make(mode="host", server="demo", demo="easy")
        keys = [f.key for f in m.fields()]
        self.assertIn("demo", keys)
        self.assertNotIn("name", keys)
        self.assertEqual(m.argv(), ["host", "--demo", "easy"])
        m.f["server"].handle(curses.KEY_RIGHT)       # wraps round to "play"
        self.assertEqual(m.argv()[:3], ["host", "--name", "jon"])

    def test_bad_numbers_are_caught(self):
        m = self.make(mode="host", rounds=99)
        self.assertIsNone(m.on_key(10))
        self.assertIs(m.focus, m.f["rounds"])

    def test_settings_round_trip(self):
        m = self.make(mode="host", rounds=7)
        m2 = self.make(**m.settings())
        self.assertEqual(m2.argv(), m.argv())

    def test_command_line_preview_quotes_names(self):
        m = self.make(ip="10.0.0.5", name="Mr Watson")
        self.assertEqual(m.command_line(), "./light-cycle join 10.0.0.5 --name 'Mr Watson'")

    def test_escape_quits(self):
        self.assertEqual(self.make().on_key(27), "quit")


class DrawTests(unittest.TestCase):
    def setUp(self):
        for name in ("color_pair",):
            p = mock.patch.object(ui.curses, name, lambda n: n << 8)
            p.start()
            self.addCleanup(p.stop)

    def test_every_screen_fits(self):
        for size in ((24, 80), (48, 170), (24, 60), (20, 60), (10, 40)):
            for mode in ui.MODES:
                for server in ("play", "demo"):
                    for glyphs in ("unicode", "console", "ascii"):
                        m = ui.Menu({"mode": mode, "server": server, "glyphs": glyphs},
                                    my_ip="192.168.1.37", default_name="jon")
                        win = FakeWin(*size)
                        ui.draw(win, m)          # FakeWin raises on writes off-screen
                        text = win.text()
                        if size[0] >= 24 and size[1] >= 60:
                            self.assertIn(m.button_label(), text)
                            self.assertIn("Esc quit", text)


if __name__ == "__main__":
    unittest.main()
