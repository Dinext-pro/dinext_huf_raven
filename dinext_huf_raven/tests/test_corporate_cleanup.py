"""Regression tests for recovering a corporate Raven acceptance fixture."""

import json
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import frappe

from dinext_huf_raven.tests import corporate_acceptance


class _Clock:
    def __init__(self):
        self.elapsed = 0.0

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds


class TestCorporateCleanup(unittest.TestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        directory = patches.enter_context(TemporaryDirectory())
        self.snapshot = Path(directory) / "dinext-raven-corporate-acceptance.json"
        self.snapshot.write_text(json.dumps({
            "tag": "1" * 20,
            "agent": "test-agent",
            "subject": "Original subject",
            "delete_task": None,
        }))
        self.clock = _Clock()
        patches.enter_context(patch.object(corporate_acceptance, "time", self.clock))
        patches.enter_context(patch.object(corporate_acceptance, "_restore_task"))
        patches.enter_context(patch.object(frappe, "db", Mock(spec=["rollback"])))

    def test_lock_wait_longer_than_retry_window_still_allows_cleanup(self):
        attempts = []

        def cleanup(state):
            attempts.append(state.users)
            if len(attempts) == 1:
                self.clock.sleep(50)
                raise frappe.QueryTimeoutError("Lock wait timeout on fixture cleanup")

        with patch.object(corporate_acceptance, "_cleanup", cleanup):
            corporate_acceptance._recover(self.snapshot)

        users = [f"ai-qa-{'1' * 20}-{i}@example.invalid" for i in (1, 2)]
        self.assertEqual(attempts, [users, users])
        self.assertFalse(self.snapshot.exists())

    def test_second_lock_timeout_keeps_recovery_snapshot_and_original_error(self):
        first = frappe.QueryTimeoutError("First lock wait timeout")
        second = frappe.QueryTimeoutError("Retry lock wait timeout")
        attempts = iter((first, second))

        def cleanup(state):
            self.clock.sleep(50)
            raise next(attempts)

        with patch.object(corporate_acceptance, "_cleanup", cleanup):
            with self.assertRaises(frappe.QueryTimeoutError) as failure:
                corporate_acceptance._recover(self.snapshot)

        self.assertIs(failure.exception, second)
        self.assertTrue(self.snapshot.is_file())

    def test_scheduler_delay_does_not_start_cleanup_after_retry_window(self):
        failure = frappe.QueryTimeoutError("Lock wait timeout before backoff")
        attempted = False

        def cleanup(state):
            nonlocal attempted
            self.assertFalse(attempted)
            attempted = True
            raise failure

        def delayed_wakeup(seconds):
            self.clock.elapsed += seconds + 50

        with (
            patch.object(corporate_acceptance, "_cleanup", cleanup),
            patch.object(self.clock, "sleep", delayed_wakeup),
        ):
            with self.assertRaises(frappe.QueryTimeoutError) as expired:
                corporate_acceptance._recover(self.snapshot)

        self.assertIs(expired.exception, failure)
        self.assertTrue(self.snapshot.is_file())
