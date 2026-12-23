import subprocess
import sys
import unittest
from pathlib import Path

from timestream_collector import auto

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class GameGoneTests(unittest.TestCase):
    def run_at(self, seen):
        """seen: {second: is the game open}; returns the second it stops at, or None."""
        c = Clock()
        up = [False]
        g = auto.GameGone(names=lambda: [auto.GAME] if up[0] else ["steam.exe"], clock=c)
        for s in range(0, 600):
            c.t = 100.0 + s
            up[0] = seen(s)
            if g():
                return s
        return None

    def test_runs_while_the_game_is_open(self):
        self.assertIsNone(self.run_at(lambda s: True))

    def test_stops_after_the_game_closes(self):
        s = self.run_at(lambda s: s < 300)
        self.assertTrue(300 < s <= 300 + auto.GONE_SEC, s)

    def test_a_quick_restart_does_not_stop_it(self):
        self.assertIsNone(self.run_at(lambda s: not 300 <= s < 310))

    def test_waits_for_the_game_then_gives_up(self):
        self.assertIsNone(self.run_at(lambda s: s > 120))
        self.assertEqual(self.run_at(lambda s: False), int(auto.START_SEC))

    def test_unreadable_list_keeps_going(self):
        def names():
            raise OSError
        c = Clock()
        g = auto.GameGone(names=names, clock=c)
        c.t += 500
        self.assertFalse(g())


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class WindowsTests(unittest.TestCase):
    def test_list_holds_this_program(self):
        self.assertIn(Path(sys._base_executable).name.lower(), auto.program_names())

    def test_only_one(self):
        name = "TimestreamCollectorTest"
        self.assertTrue(auto.only_one(name))
        code = f"from timestream_collector import auto; raise SystemExit(0 if auto.only_one('{name}') else 3)"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], cwd=ROOT).returncode, 3)
        self.assertEqual(subprocess.run([sys.executable, "-c", code.replace(name, name + "2")], cwd=ROOT).returncode, 0)


if __name__ == "__main__":
    unittest.main()
