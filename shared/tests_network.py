"""Tests for network_utils.py and the unsent emails of email_report.py. No network needed.

    python -m unittest shared.tests_network
"""
import logging
import smtplib
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shared import email_report, network_utils as nu

LOG = logging.getLogger("tests_network")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


class NetworkTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        nu._gave_up = False
        for target, new in (("sleep", self.sleep), ("monotonic", lambda: self.now)):
            patcher = patch.object(nu.time, target, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds):
        self.now += seconds

    def down_until(self, second):
        def check(*args):
            if self.now < second:
                raise ConnectionRefusedError("refused")
        return check

    def test_waits_until_it_is_back(self):
        self.assertTrue(nu.wait_for("x", self.down_until(90), LOG))
        self.assertEqual(self.now, 90)

    def test_long_failure_is_waited_for_only_once(self):
        never = self.down_until(10 ** 9)
        self.assertFalse(nu.wait_for("x", never, LOG))
        waited = self.now
        self.assertEqual(waited, nu.NETWORK_WAIT_SECONDS)
        self.assertFalse(nu.wait_for("y", never, LOG))
        self.assertEqual(self.now, waited)
        # once something answers again, a new failure is waited for again
        self.assertTrue(nu.wait_for("z", lambda: None, LOG))
        self.assertTrue(nu.wait_for("x", self.down_until(waited + 60), LOG))

    def test_send_tries_again_after_a_network_error(self):
        results = [socket.gaierror(11001, "getaddrinfo failed"), "sent"]

        def func():
            result = results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        with patch.object(nu, "_check_port"):
            self.assertEqual(nu.send(func, "x", "host", 1, LOG), "sent")

    def test_send_does_not_repeat_other_errors(self):
        calls = []

        def func():
            calls.append(1)
            raise smtplib.SMTPAuthenticationError(535, b"bad password")

        with patch.object(nu, "_check_port"), self.assertRaises(smtplib.SMTPAuthenticationError):
            nu.send(func, "x", "host", 1, LOG)
        self.assertEqual(len(calls), 1)


class UnsentEmailTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runs = [Path(folder.name) / name for name in ("a", "b", "c")]
        for run_dir in self.runs:
            run_dir.mkdir()
        for target, new in (("run_dirs", lambda: self.runs), ("parse_run", lambda d: {"run_id": d.name})):
            patcher = patch.object(email_report, target, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_only_marked_runs_are_sent_and_only_once(self):
        email_report.mark_unsent(self.runs[1], "the error")
        with patch.object(email_report, "send_email", return_value=True) as send_email:
            self.assertEqual(email_report.send_unsent(), 1)
            self.assertEqual(email_report.send_unsent(), 0)
        send_email.assert_called_once_with({"run_id": "b"}, "the error")

    def test_mark_is_kept_if_sending_fails(self):
        email_report.mark_unsent(self.runs[0])
        with patch.object(email_report, "send_email", side_effect=OSError("no network")), self.assertRaises(OSError):
            email_report.send_unsent()
        self.assertTrue((self.runs[0] / email_report.UNSENT_FILE).exists())


if __name__ == "__main__":
    unittest.main()
