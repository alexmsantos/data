from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import subprocess
import json
import unittest

ROOT = Path(__file__).resolve().parents[1] / ".github/workflows"


class Window(unittest.TestCase):
    def test_transition(self):
        sender = (ROOT / "weather-warnings.yml").read_text()
        consumer = (ROOT / "fetch-indicators.yml").read_text()
        for job in sender, consumer:
            self.assertIn("T00:00:00Z", job)
            self.assertIn("select(.display_title ==", job)
        self.assertIn('.status != "completed" or .conclusion == "success"', sender.replace(chr(92), ''))
        self.assertIn("-f status=success", consumer)
        self.assertIn("group: fetch-indicators-main", consumer)
        hour, minute = map(int, re.search(r'day_offset=\$\(\((\d+) \* 3600 \+ (\d+) \* 60', sender.replace(chr(92), '')).groups())
        self.assertEqual((hour, minute), (12, 25))
        base = datetime(2026, 12, 31, tzinfo=timezone.utc)
        def window(t):
            return (t - timedelta(hours=hour, minutes=minute)).date()
        for cutover in range(24):
            for old_state in ("success", "running", "failed"):
                done = {base.date() - timedelta(days=1)}
                for h in range(48):
                    now = base + timedelta(hours=h, minutes=25)
                    if h < cutover:
                        if h >= 7 and old_state != "failed":
                            done.add(base.date())
                        continue
                    key = window(now)
                    if key not in done:
                        self.assertGreaterEqual(now, base + timedelta(hours=12, minutes=25))
                        done.add(key)
                self.assertEqual(len(done), 3)
        self.assertNotEqual(window(base + timedelta(hours=11)), window(base + timedelta(hours=13)))

    def test_actual_run_filters(self):
        day = "2026-12-31"
        for name in ("weather-warnings", "fetch-indicators"):
            source = (ROOT / (name + ".yml")).read_text()
            query = next(line.split('--jq "')[1].strip()[:-2] for line in source.splitlines()
                         if '--jq "' in line and "Indicadores" in line)
            query = query.replace(chr(92), "").replace("$INDICATORS_DAY", day).replace("$day", day)
            def match(state, outcome, title=day):
                if name == "fetch-indicators" and outcome != "success":
                    return ""  # gh api -f status=success
                runs = [{"display_title": "Indicadores " + title, "status": state, "conclusion": outcome, "id": 9}]
                return subprocess.check_output(["jq", "-r", query], input=json.dumps({"workflow_runs": runs}),
                                               text=True).strip()
            self.assertEqual(match("completed", "success"), "9")
            self.assertFalse(match("completed", "success", "2026-12-30"))
            self.assertFalse(match("completed", "failure"))
            if name == "weather-warnings":
                self.assertEqual(match("in_progress", None), "9")
