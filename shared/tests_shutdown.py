"""Tests for shutdown_utils.py. Nothing is shut down and no window is shown.

    python -m unittest shared.tests_shutdown
"""
import logging
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from shared import shutdown_utils as su

LOG = logging.getLogger("tests_shutdown")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


class Computer:
    """A computer with a clock of its own: `used` holds the minutes at which somebody touches it."""

    def __init__(self, start: str, used=(), last_used_minutes_ago=0):
        self.start = datetime.strptime(f"2026-12-29 {start}", "%Y-%m-%d %H:%M")
        self.seconds = 0.0
        self.used = [-60 * last_used_minutes_ago] + [60 * m for m in used]
        self.announced = []

    def now(self, tz=None):
        return datetime.fromtimestamp(self.start.timestamp() + self.seconds)

    def idle(self):
        return self.seconds - max(u for u in self.used if u <= self.seconds)

    def sleep(self, seconds):
        self.seconds += seconds

    def nobody_answers(self, wait):
        self.announced.append(f"{self.now():%H:%M}")
        touched = [u for u in self.used if self.seconds < u <= self.seconds + wait]
        self.seconds = touched[0] if touched else self.seconds + wait
        return not touched


class WaitUntilFreeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.logs = Path(folder.name)
        self.run_dir = self.add_run("2026-12-29/11-37-45", "ENTERED MAIN ORCHESTRATOR")

    def add_run(self, name, text):
        folder = self.logs / name / "orchestration"
        folder.mkdir(parents=True)
        (folder / "orchestration.log").write_text(text, encoding="utf-8")
        return folder.parent

    def wait(self, computer):
        class Clock(datetime):
            now = computer.now

        with patch.object(su, "idle_seconds", computer.idle), patch.object(su, "nobody_answers", computer.nobody_answers), \
                patch.object(su.time, "sleep", computer.sleep), patch.object(su, "datetime", Clock):
            return su.wait_until_free(self.run_dir, LOG)

    def test_unused_computer_is_shut_down_at_once(self):
        computer = Computer("12:52", last_used_minutes_ago=60)
        self.assertEqual(self.wait(computer), "")
        self.assertEqual(computer.announced, ["12:52"])

    def test_noon_of_29_december(self):
        """Used one minute before the end: the old version left the computer on for 5 hours."""
        computer = Computer("12:52", last_used_minutes_ago=1)
        self.assertEqual(self.wait(computer), "")
        self.assertEqual(computer.announced, ["13:06"])

    def test_cancelling_waits_again(self):
        computer = Computer("12:52", used=[2, 20], last_used_minutes_ago=60)
        self.assertEqual(self.wait(computer), "")
        self.assertEqual(computer.announced, ["12:52", "13:09", "13:27"])

    def test_gives_up_before_the_next_scheduled_run(self):
        computer = Computer("12:52", used=range(0, 400, 5))
        self.assertIn("next scheduled run", self.wait(computer))
        self.assertLessEqual(f"{computer.now():%H:%M}", "17:30")
        self.assertEqual(computer.announced, [])

    def test_asleep_past_the_next_run(self):
        """After waking up, the time asleep counts as unused: it must not shut down then."""
        computer = Computer("12:52", last_used_minutes_ago=1)

        def sleep(seconds):
            computer.seconds += 8 * 3600

        computer.sleep = sleep
        self.assertIn("next scheduled run", self.wait(computer))
        self.assertEqual(computer.announced, [])

    def test_newer_pipeline_run_takes_over(self):
        self.add_run("2026-12-29/18-00-08", "ENTERED MAIN ORCHESTRATOR")
        self.assertIn("newer pipeline run", self.wait(Computer("18:10", last_used_minutes_ago=60)))

    def test_busy_resume_run_is_not_interrupted(self):
        self.add_run("2026-12-29/12-55-00", "Starting staging")
        computer = Computer("12:56", last_used_minutes_ago=60)
        self.assertIn("next scheduled run", self.wait(computer))
        self.assertEqual(computer.announced, [])

    def test_older_run_is_ignored(self):
        self.add_run("2026-12-29/08-00-00", "ENTERED MAIN ORCHESTRATOR")
        self.assertEqual(self.wait(Computer("12:52", last_used_minutes_ago=60)), "")

    def test_stop_time(self):
        for now, expected in {"12:52": "29 17:30", "19:20": "29 22:00", "23:45": "30 11:00", "17:45": "29 17:30"}.items():
            moment = datetime.strptime(f"2026-12-29 {now}", "%Y-%m-%d %H:%M")
            self.assertEqual(f"{su.stop_time(moment):%d %H:%M}", expected)


class WatchTest(unittest.TestCase):
    def test_no_shutdown_after_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            run_dir = Path(folder)
            (run_dir / "orchestration").mkdir()
            with patch.object(su, "wait_until_free", side_effect=OSError("unknown")), patch.object(su, "shut_down") as shut_down:
                su.watch(run_dir)
            shut_down.assert_not_called()
            self.assertIn("No shutdown", (run_dir / "orchestration" / "shutdown.txt").read_text(encoding="utf-8"))
            for handler in logging.getLogger("shutdown").handlers[:]:
                handler.close()
                logging.getLogger("shutdown").removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
