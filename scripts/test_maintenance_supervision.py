from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from unittest.mock import Mock, patch
import unittest

from scripts import maintenance, maintenance_watchdog as watchdog


class Supervision(unittest.TestCase):
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)

    def test_authenticated_actions_distinguishes_rate_limit_and_ambiguous_403(self):
        url = maintenance.ACTIONS + "weather-dist.yml/runs"
        for headers, body, expected in (
            ({"X-RateLimit-Remaining": "0"}, b"", "actions_primary_rate_limit"),
            ({"Retry-After": "30"}, b"", "actions_rate_limit_retry_after"),
            ({}, b"You have exceeded a secondary rate limit", "actions_secondary_rate_limit"),
            ({}, b"Forbidden", "actions_http_403"),
        ):
            with self.subTest(headers=headers):
                message = Message()
                for key, value in headers.items():
                    message[key] = value
                opener = Mock()
                opener.open.side_effect = HTTPError(url, 403, "Forbidden", message, BytesIO(body))
                with patch.object(maintenance, "build_opener", return_value=opener):
                    with self.assertRaisesRegex(maintenance.ActionsReadError, expected):
                        maintenance.read_actions_json(url, "test-token")
                opener.open.assert_called_once()
                self.assertEqual(opener.open.call_args.args[0].get_header("Authorization"),
                                 "Bearer test-token")

    def test_read_error_keeps_prior_publication_as_historical_and_never_advises_rerun(self):
        name = "actions/weather-dist"
        old = (self.now - timedelta(hours=1)).isoformat()
        previous = {name: {"checkedAt": old, "lastSuccessfulCheck": old, "sourceUpdatedAt": old}}
        read_actions = Mock(side_effect=maintenance.ActionsReadError("actions_http_403"))
        read = Mock(side_effect=maintenance.CheckError("fixture_offline"))
        checks = maintenance.run_checks(self.now, previous, True, read=read, actions_read=read_actions)
        row = checks[name]
        self.assertEqual(row["state"], "diagnostico_inconclusivo")
        self.assertEqual(row["metrics"]["diagnosis"], "supervision_read_failed")
        self.assertEqual(row["metrics"]["retries"], 0)
        self.assertNotIn("recoveryDecision", row["metrics"])
        self.assertEqual(row["lastSuccessfulCheck"], old)
        self.assertEqual(row["sourceUpdatedAt"], old)
        self.assertEqual(read_actions.call_count, len(maintenance.WORKFLOWS))

    def test_startup_failures_are_visible_even_after_a_later_success(self):
        row = {"id": 101, "event": "repository_dispatch", "status": "completed",
               "conclusion": "startup_failure", "created_at": self.now.isoformat(),
               "updated_at": self.now.isoformat(), "run_started_at": self.now.isoformat()}
        name = "latest-news-pt"
        issues, _, metrics = maintenance.workflow({"workflow_runs": [row]}, name, self.now)
        self.assertEqual(issues, ["workflow_startup_failure"])
        self.assertEqual(metrics["recoveryDecision"], "human_review_required")
        success = {**row, "id": 102, "conclusion": "success"}
        issues, _, metrics = maintenance.workflow({"workflow_runs": [success, row]}, name, self.now)
        self.assertEqual(issues, [])
        self.assertEqual(metrics["startupFailureRunIds"], [101])


class Watchdog(unittest.TestCase):
    now = Supervision.now

    def artifact(self, run_id, minutes, **overrides):
        return {"name": watchdog.REPORT, "expired": False,
                "workflow_run": {"id": run_id, "head_branch": "main"},
                "created_at": (self.now - timedelta(minutes=minutes)).isoformat(), **overrides}

    def test_sorts_effective_observations_and_ignores_duplicates_expiry_and_markers(self):
        rows = [self.artifact(2, 20), self.artifact(1, 81), self.artifact(1, 80),
                self.artifact(3, 50, name="maintenance-window-test"),
                self.artifact(4, 50, expired=True)]
        stamps, gaps, age = watchdog.coverage(rows, self.now)
        self.assertEqual(len(stamps), 2)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0][1] - gaps[0][0], timedelta(minutes=61))
        self.assertEqual(age, timedelta(minutes=20))

    def test_exactly_60_is_not_a_gap_and_empty_history_has_no_heartbeat(self):
        self.assertEqual(watchdog.coverage([self.artifact(1, 80), self.artifact(2, 20)], self.now)[1], [])
        self.assertEqual(watchdog.coverage([], self.now), ([], [], None))

    def test_watchdog_warns_only_after_grace_and_invalid_inventory_is_inconclusive(self):
        for minutes in (60, 61, 70, 71):
            with self.subTest(minutes=minutes), TemporaryDirectory() as tmp:
                stdin = StringIO(json.dumps({"artifacts": [self.artifact(1, minutes)]}))
                stdout = StringIO()
                output = Path(tmp) / "output"
                with patch.object(watchdog, "datetime", wraps=datetime) as clock, \
                        patch("sys.stdin", stdin), patch("sys.stdout", stdout), \
                        patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}):
                    clock.now.return_value = self.now
                    self.assertEqual(watchdog.main(), 0)
                self.assertEqual(output.exists(), minutes > 70)
                if 60 < minutes <= 70:
                    self.assertIn("dentro da tolerância", stdout.getvalue())
        with patch("sys.stdin", StringIO('{"artifacts": {}}')), patch("sys.stdout", StringIO()) as stdout:
            self.assertEqual(watchdog.main(), 2)
            self.assertIn("inconclusivo", stdout.getvalue())
