"""Offline regression checks for endpoint and rollback routing."""
from datetime import datetime, timezone, timedelta
from email.message import Message
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch, Mock

from scripts import maintenance as m


class Delivery(TestCase):
    now = datetime(2026, 12, 15, 16, tzinfo=timezone.utc)

    def setUp(self):
        self.body = {"schemaVersion": 1, "collectedAt": self.now.isoformat(), "warnings": []}
        self.reference = dict(self.body, metadata={"private_test": "not for reports"})
        self.calls = []
        self.failure = None

    def fake(self, url, **options):
        self.calls.append(url)
        if url == m.SITE + "/api/feeds/warnings":
            if self.failure:
                raise m.CheckError(self.failure)
            options["sample"].update(status=200, cache="HIT")
            data = self.body
        elif url == m.DATA + "weather-warnings.json" or url.endswith("/weather-warnings.json"):
            data = self.reference
        elif url.startswith("https://api.github.com/repos/alexmsantos/data/commits?"):
            data = [{"sha": "a" * 40}]
        else:
            raise m.CheckError("http_404")
        return json.dumps(data).encode(), 0.1, 0

    def probe(self, mode="endpoints", previous=None):
        with patch.object(m, "site", return_value=([], None, {"delivery": mode})):
            return m.run_checks(self.now, previous or {}, False, read=self.fake,
                                actions_read=Mock(side_effect=m.ActionsReadError("offline")))

    def test_delivery_endpoints_and_public_reference(self):
        result = self.probe()
        checks = result["warnings"]
        self.assertEqual(checks["state"], "operacional")
        self.assertEqual([x["cache"] for x in checks["metrics"]["samples"]], ["HIT", "HIT"])
        self.assertEqual(result["snapshot/warnings"]["metrics"]["comparison"], "match")
        self.assertNotIn("not for reports", json.dumps(result))
        self.assertIn(m.DATA + "digest/latest--ine.json", self.calls)
        self.assertNotIn(m.SITE + "/api/feeds/ine", self.calls)
        self.assertLess(self.calls.index(m.SITE + "/api/feeds/warnings"),
                        self.calls.index(m.DATA + "weather-warnings.json"))

    def test_404_or_503_is_never_hidden_even_with_valid_snapshot(self):
        for failure in ("http_404", "http_503"):
            self.failure = failure
            result = self.probe()
            self.assertEqual(result["warnings"]["issues"], {failure: 1})
            self.assertEqual(result["snapshot/warnings"]["metrics"]["comparison"], "primary_unavailable")
            self.assertEqual(result["warnings"]["metrics"]["samples"][0]["status"], int(failure[-3:]))

    def test_unknown_build_is_not_assumed_public(self):
        self.assertEqual(m.delivery_mode(b"no recognizable build"), "unknown")
        self.assertEqual(m.delivery_mode(b"/api/feeds/"), "endpoints")
        self.failure = "http_404"
        self.assertEqual(self.probe(mode="unknown")["warnings"]["issues"], {"http_404": 1})

    def test_explicit_rollback_does_not_probe_disabled_routes(self):
        result = self.probe(mode="raw")
        self.assertNotIn("snapshot/warnings", result)
        self.assertFalse(any("/api/feeds/" in url for url in self.calls))
        self.assertEqual(result["warnings"]["state"], "operacional")

    def test_raw_cache_lag_is_classified_separately(self):
        latest = [{"x": 1}]
        stale = [{"x": 0}]
        get = Mock(side_effect=[(b'[{"sha":"' + b'a'*40 + b'"}]', 0, 0),
                                (json.dumps(latest).encode(), 0, 0)])
        self.assertEqual(m.compare_snapshot("news", latest, stale, None, None, get), "revision_match")
        self.assertFalse(m.public_subset([True], [1]))
        self.assertFalse(m.public_subset([1], [1, 2]))
        self.assertTrue(m.public_subset([0], [-0.0]))

    def test_divergence_requires_three_consecutive_checks_to_persist(self):
        self.reference["collectedAt"] = (self.now + timedelta(seconds=10)).isoformat()
        old = {}
        for expected in ("falha_temporaria", "degradacao_parcial", "falha_persistente"):
            current = self.probe(previous=old)
            self.assertEqual(current["snapshot/warnings"]["state"], expected)
            self.assertEqual(current["warnings"]["state"], "operacional")
            old = current
            self.now += timedelta(minutes=30)

    def test_invalid_primary_can_never_be_healthy(self):
        self.body["warnings"] = None
        self.assertIn("warnings_schema", self.probe()["warnings"]["issues"])

    def test_untrusted_cache_value_is_not_logged(self):
        response = BytesIO(b"{}")
        response.status = 200
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        response.headers["X-Vercel-Cache"] = "untrusted"
        sample = {}
        m.request(m.SITE, opener=Mock(return_value=response), sample=sample)
        self.assertEqual(sample, {"cache": "UNKNOWN", "bytes": 2, "status": 200})
