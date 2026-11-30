"""The launcher menu: key handling, the IP field, and the command it builds."""

import curses
import unittest
from unittest import mock

from src import menu as ui, names
from src.__main__ import iliad_name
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
        saved.setdefault("name", "Nestor")
        self.now = 0.0
        return ui.Menu(saved, my_ip="192.168.1.37", clock=lambda: self.now)

    def test_join_is_the_default_and_starts_in_the_ip_field(self):
        m = self.make()
        self.assertEqual(m.mode, "join")
        self.assertIs(m.focus, m.f["ip"])
        typed(m, "20")
        self.assertEqual(m.on_key(10), "start")
        self.assertEqual(m.launch, ["join", "192.168.1.20", "--name", "Nestor"])

    def test_enter_with_missing_ip_shows_error_and_focuses_it(self):
        m = ui.Menu({"name": "Nestor"}, my_ip="127.0.0.1")
        m.on_key(curses.KEY_DOWN)
        self.assertIsNone(m.on_key(10))
        self.assertTrue(m.message[1])
        self.assertIs(m.focus, m.f["ip"])

    def test_join_options(self):
        m = self.make(ip="10.0.0.5", role="spectator", port=8000, glyphs="console")
        self.assertEqual(m.argv(), ["join", "10.0.0.5", "--name", "Nestor", "--spectate",
                                    "--port", "8000", "--glyphs", "console"])

    def test_switching_modes_with_tabs(self):
        m = self.make()
        m.on_key(curses.KEY_UP)
        self.assertIs(m.focus, m.tabs)
        m.on_key(curses.KEY_RIGHT)
        self.assertEqual(m.mode, "host")
        self.assertEqual(m.argv(), ["host", "--name", "Nestor"])
        m.on_key(curses.KEY_RIGHT)                   # only two tabs: back to join
        self.assertEqual(m.mode, "join")

    def test_main_screens_show_only_the_basics(self):
        m = self.make()
        self.assertEqual([f.key for f in m.fields()], ["ip", "name", "role", "port"])
        m = self.make(mode="host")
        self.assertEqual([f.key for f in m.fields()], ["server", "name", "role", "rounds", "port"])
        m.f["server"].handle(curses.KEY_RIGHT)
        self.assertEqual([f.key for f in m.fields()], ["server", "rounds", "port"])
        self.assertEqual(m.argv(), ["host", "--headless"])
        m.f["server"].handle(curses.KEY_RIGHT)       # no demo here: wraps to "play"
        self.assertEqual(m.f["server"].value, "play")

    def test_oo_opens_and_closes_options(self):
        m = self.make()
        typed(m, "oo")
        self.assertTrue(m.options_open)
        self.assertIs(m.focus, m.f["glyphs"])
        typed(m, "oo")
        self.assertFalse(m.options_open)
        self.assertIs(m.focus, m.f["ip"])
        m.on_key("o")
        self.now = 5.0                                # too slow: not "oo"
        m.on_key("o")
        self.assertFalse(m.options_open)

    def test_oo_in_name_field_does_not_change_the_name(self):
        m = self.make(name="Nestor")
        m.set_focus(m.f["name"])
        typed(m, "oo")
        self.assertTrue(m.options_open)
        self.assertEqual(m.f["name"].value, "Nestor")
        m.on_key(27)                                  # Esc closes Options, doesn't quit
        self.assertFalse(m.options_open)
        typed(m, "o")                                 # a single o still jumps
        self.assertEqual(m.f["name"].value, "Odysseus")

    def test_tools_and_demo_run_from_options(self):
        m = self.make(demo="easy", port=8000)
        typed(m, "oo")
        m.set_focus(m.tools[0])
        self.assertEqual(m.on_key(10), "start")
        self.assertEqual(m.launch, ["check", "--port", "8000"])
        m.set_focus(m.tools[1])
        m.on_key(10)
        self.assertEqual(m.launch, ["bench"])
        m.set_focus(m.demo_button)
        m.on_key(10)
        self.assertEqual(m.launch, ["host", "--demo", "easy", "--port", "8000"])

    def test_port_is_on_the_main_screen(self):
        m = self.make(ip="10.0.0.5")
        m.set_focus(m.f["port"])
        m.on_key(21)                                  # Ctrl-U clears it
        typed(m, "8000")
        self.assertEqual(m.on_key(10), "start")
        self.assertEqual(m.launch[-2:], ["--port", "8000"])

    def test_bad_port_found_from_options_goes_back_to_main_screen(self):
        m = self.make()
        m.f["port"].handle(21)
        typed(m, "oo")
        m.set_focus(m.tools[0])                       # Check terminal uses the port
        self.assertIsNone(m.on_key(10))
        self.assertFalse(m.options_open)
        self.assertIs(m.focus, m.f["port"])
        self.assertTrue(m.message[1])

    def test_host_options(self):
        m = self.make(mode="host", rounds=3, trails="keep", pickup="off", arena="70x28")
        self.assertEqual(m.argv(), ["host", "--name", "Nestor", "--rounds", "3", "--keep-trails",
                                    "--no-pickup", "--width", "70", "--height", "28"])

    def test_bad_numbers_are_caught(self):
        m = self.make(mode="host", rounds=99)
        self.assertIsNone(m.on_key(10))
        self.assertIs(m.focus, m.f["rounds"])

    def test_settings_round_trip(self):
        m = self.make(mode="host", rounds=7)
        m2 = self.make(**m.settings())
        self.assertEqual(m2.argv(), m.argv())

    def test_hosting_defaults_are_unchanged(self):
        m = ui.Menu({}, my_ip="192.168.1.37")
        self.assertEqual((m.f["trails"].value, m.f["pickup"].value, m.f["arena"].value),
                         ("vanish", "on", "auto"))

    def test_name_comes_from_the_iliad_list(self):
        m = self.make(name="menelaos")
        self.assertEqual(m.f["name"].value, "Menelaos")
        for bad in ("Mr Watson", "", None):
            self.assertIn(self.make(name=bad).f["name"].value, names.ILIAD_NAMES)

    def test_typing_a_letter_jumps_to_names_starting_with_it(self):
        f = self.make(name="Achilleus").f["name"]
        f.handle("h")
        self.assertEqual(f.value, "Hektor")
        f.handle("H")
        self.assertEqual(f.value, "Helen")
        f.handle("x")                              # no name starts with x
        self.assertEqual(f.value, "Helen")
        f.handle(curses.KEY_RIGHT)
        self.assertEqual(f.value, "Andromache")

    def test_escape_quits(self):
        self.assertEqual(self.make().on_key(27), "quit")


class CommandLineNameTests(unittest.TestCase):
    def test_name_must_be_on_the_list(self):
        import argparse
        self.assertEqual(iliad_name("ODYSSEUS"), "Odysseus")
        with self.assertRaises(argparse.ArgumentTypeError):
            iliad_name("Menalaos")


class DrawTests(unittest.TestCase):
    def setUp(self):
        for name in ("color_pair",):
            p = mock.patch.object(ui.curses, name, lambda n: n << 8)
            p.start()
            self.addCleanup(p.stop)

    def test_layout_is_the_same_on_every_main_screen(self):
        rows = set()
        for saved in ({"mode": "join"}, {"mode": "host", "server": "play"},
                      {"mode": "host", "server": "headless"}):
            m = ui.Menu({**saved, "glyphs": "unicode"}, my_ip="192.168.1.37")
            self.assertLessEqual(len(m.fields()), ui.MAIN_ROWS)
            win = FakeWin(24, 80)
            ui.draw(win, m)
            lines = win.text().splitlines()
            # where the box's bottom edge and the Start button are
            rows.add((next(i for i, l in enumerate(lines) if l.strip().startswith("╚")),
                      next(i for i, l in enumerate(lines) if m.button_label() in l)))
        self.assertEqual(len(rows), 1)

    def test_every_screen_fits(self):
        for size in ((24, 80), (48, 170), (24, 60), (20, 60), (10, 40)):
            for mode in ui.MODES:
                for server in ("play", "headless"):
                    for glyphs in ("unicode", "console", "ascii"):
                        for options in (False, True):
                            m = ui.Menu({"mode": mode, "server": server, "glyphs": glyphs},
                                        my_ip="192.168.1.37")
                            if options:
                                m.open_options()
                            win = FakeWin(*size)
                            ui.draw(win, m)      # FakeWin raises on writes off-screen
                            text = win.text()
                            if size[0] >= 24 and size[1] >= 60:
                                self.assertIn("Esc", text)
                                self.assertNotIn("./lightcycles", text)
                                if options:
                                    self.assertIn("Bot speed test", text)
                                    self.assertIn("Done", text)
                                else:
                                    self.assertIn(m.button_label(), text)
                                    self.assertIn("oo options", text)


if __name__ == "__main__":
    unittest.main()
