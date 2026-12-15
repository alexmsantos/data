"""Offline checks for the hourly watchdog. Never calls Actions or uploads artifacts."""
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import textwrap
import unittest
from unittest.mock import patch

from scripts import maintenance_watchdog as watchdog


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/maintenance-watchdog.yml").read_text()


def shell_step(step):
    body = WORKFLOW.split(f"id: {step}\n", 1)[1].split("run: |\n", 1)[1]
    return textwrap.dedent(body.split("\n      - ", 1)[0])


class HourlyWatchdog(unittest.TestCase):
    def test_ipma_completion_without_success_or_monitor_condition(self):
        source = (ROOT / ".github/workflows/weather-warnings.yml").read_text()
        name = source.splitlines()[0].split(": ", 1)[1]
        self.assertIn(f"workflows: ['{name}']", WORKFLOW)
        self.assertIn("types: [completed]", WORKFLOW)
        self.assertIn("branches: [main]", WORKFLOW)
        self.assertIn("workflow_run.head_repository.full_name == github.repository", WORKFLOW)
        self.assertIn("workflow_run.event == 'repository_dispatch'", WORKFLOW)
        self.assertNotIn("workflow_run.conclusion", WORKFLOW)
        self.assertIn("cancel-in-progress: false", WORKFLOW)
        self.assertIn("if: steps.coverage.outputs.measured == 'true'", WORKFLOW)
        self.assertNotIn("checkout@v4\n        with:\n          ref:", WORKFLOW)

    def simulate(self, step="window", event="workflow_run", now=3600+1600, source=3600+1500,
                 reply="0", api_code=0, latest="1"):
        # Fake GNU date and GitHub CLI in the same shell on both macOS and Linux.
        fake = """
        date() {
          if [[ "$2" != "-d" ]]; then echo "$NOW"; return; fi
          if [[ "$3" != @* ]]; then echo "$3"; return; fi
          python3 -c 'from datetime import datetime, timezone; import sys; print(datetime.fromtimestamp(int(sys.argv[1]), timezone.utc).strftime("%Y%m%dT%H00Z"))' "${3#@}"
        }
        gh() { echo "$REPLY"; return "$API_CODE"; }
        """
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            env = dict(PATH=os.environ["PATH"], NOW=str(now), IPMA_CREATED_AT=str(source),
                       REPLY=reply, API_CODE=str(api_code), GITHUB_EVENT_NAME=event,
                       GITHUB_OUTPUT=str(output), GITHUB_REPOSITORY="fixture/data",
                       RUNNER_TEMP=tmp, GITHUB_STEP_SUMMARY=tmp + "/summary",
                       LATEST_OBSERVATION=latest)
            run = subprocess.run(["bash", "-c", fake + shell_step(step)], cwd=ROOT,
                                 env=env, capture_output=True, text=True)
            return run.returncode, output.read_text().strip() if output.exists() else ""

    def test_fallback_deduplication_old_dispatch_and_no_backfill(self):
        marker = "artifact=maintenance-watchdog-window-19700101T0100Z"
        for event in ("workflow_run", "schedule", "workflow_dispatch"):
            self.assertEqual(self.simulate(event=event), (0, marker))
            self.assertEqual(self.simulate(event=event, reply="1"), (0, ""))
        self.assertEqual(self.simulate(source=3599), (0, ""))
        self.assertEqual(self.simulate(source=5500), (0, ""))
        self.assertEqual(self.simulate(event="schedule", now=3601), (0, ""))
        self.assertEqual(self.simulate(api_code=1), (1, ""))
        self.assertEqual(self.simulate(event="schedule", now=7200+2400),
                         (0, "artifact=maintenance-watchdog-window-19700101T0200Z"))

    def test_no_marker_on_api_error_and_empty_results_alert_only_once(self):
        self.assertEqual(self.simulate(step="coverage", api_code=1), (0, ""))
        code, result = self.simulate(step="coverage", reply='{"total_count":0,"artifacts":[]}')
        self.assertEqual((code, result), (0, "latest_overdue=1\nmeasured=true"))
        self.assertEqual(self.simulate(step="incident"), (0, "new_incident=true"))
        self.assertEqual(self.simulate(step="incident", reply="100"), (0, ""))
        self.assertEqual(self.simulate(step="incident", reply="100", latest="101"),
                         (0, "new_incident=true"))
        self.assertEqual(self.simulate(step="incident", api_code=1), (0, ""))

    def test_ambiguous_inventory_cannot_signal_service_failure(self):
        for count in (None, 1, False, "0"):
            with patch("sys.stdin", StringIO(json.dumps({"total_count": count, "artifacts": []}))), \
                    patch("sys.stdout", StringIO()):
                self.assertEqual(watchdog.main(), 2)


if __name__ == "__main__":
    unittest.main()
