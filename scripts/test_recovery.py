from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import unittest
from scripts import recover_workflows as recovery
from scripts.recover_workflows import decision
from scripts.source_clock import compare
from scripts.maintenance import instant


class Recovery(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 4, 8, 10, tzinfo=timezone.utc)
        self.run = {"id": 13, "path": ".github/workflows/fetch-indicators.yml", "head_branch": "main",
                    "conclusion": "failure", "event": "repository_dispatch", "run_attempt": 1,
                    "updated_at": "2026-12-04T08:03:00Z", "created_at": "2026-12-04T08:00:00Z",
                    "display_title": "Indicadores 2026-12-04", "status": "completed"}
        self.status = {"successfulCollectionAt": None, "failed": {"inflation": "transient_upstream"}}

    def test_limit_known_failures_to_first_current_slot(self):
        self.assertEqual(decision(self.run, [], self.status, self.now), "eligible")
        self.assertEqual(decision({**self.run, "run_attempt": 2}, [], self.status, self.now),
                         "not_first_automatic_attempt")
        self.assertEqual(decision(self.run, [{**self.run, "id": 14, "run_attempt": 2}], self.status, self.now),
                         "slot_already_retried")
        self.assertEqual(decision(self.run, [], {"failed": {"inflation": "unclassified"}}, self.now),
                         "cause_not_confirmed")

    def test_no_retry_with_overlap_or_later_success(self):
        for later in ({**self.run, "id": 14, "status": "queued"},
                      {**self.run, "id": 14, "created_at": "2026-12-04T08:07:00Z", "conclusion": "success"}):
            self.assertEqual(decision(self.run, [later], self.status, self.now),
                             "active_or_newer_successful_run")

    def test_source_shift_compares_independent_metadata(self):
        sample = [[{"media": "Público", "url": "https://www.publico.pt/example",
                    "date_published": "2026-12-04T07:00:00Z"}]]
        from datetime import timedelta
        from scripts.source_clock import PUBLISHERS
        now = self.now - timedelta(days=self.now.date().toordinal() % len(PUBLISHERS))
        issues, _, _ = compare(sample, now, lambda _: b'<meta property="article:published_time" content="2026-12-04T06:00:00Z">', instant)
        self.assertEqual(issues, ["one_hour_shift"])

    def test_execution_requires_both_flags_and_rechecks_after_assessment(self):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 4, 8, 10, tzinfo=timezone.utc)

        client = Mock()
        client.indicator_status.return_value = self.status
        client.get.side_effect = lambda path, method="GET": (
            None if method == "POST" else {"workflow_runs": [self.run]}
            if "/workflows/" in path else self.run
        )
        with TemporaryDirectory() as tmp, patch.object(recovery, "datetime", Clock), \
                patch.object(recovery, "GitHub", return_value=client), \
                patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary")}, clear=True):
            with patch("sys.argv", ["recover_workflows.py", "13", "--execute"]):
                recovery.main()
                self.assertFalse(any(c.kwargs.get("method") == "POST" for c in client.get.call_args_list))
                client.reset_mock()
                os.environ["MAINTENANCE_ENABLE_WORKFLOW_RERUNS"] = "true"
                recovery.main()
                posts = [c for c in client.get.call_args_list if c.kwargs.get("method") == "POST"]
                self.assertEqual(len(posts), 1)
                self.assertEqual(client.get.call_count, 5)

    def test_successful_rerun_checks_publication_checksum(self):
        payload = b'{"country":"PT","indicators":{}}'
        run = {**self.run, "run_attempt": 2, "conclusion": "success"}
        client = Mock()
        client.indicator_status.return_value = {
            "successfulCollectionAt": "2026-12-04T08:13:00Z",
            "snapshotSha256": sha256(payload).hexdigest(),
        }
        client.get.side_effect = [
            run, {"workflow_runs": [run]}, {"content": b64encode(payload).decode()},
            run, {"workflow_runs": [run]}, {"content": b64encode(b"{}").decode()},
        ]
        with TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}, clear=True), \
                    patch("sys.argv", ["recover_workflows.py", "13"]), \
                    patch.object(recovery, "GitHub", return_value=client):
                recovery.main()
                self.assertIn("recovery_verified_collection", summary.read_text())
                recovery.main()
                self.assertIn("recovery_requires_review", summary.read_text())
