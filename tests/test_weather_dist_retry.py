import importlib.util
import io
import json
from pathlib import Path
import ssl
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

spec = importlib.util.spec_from_file_location(
    "weather", Path(__file__).resolve().parents[1] / ".github/collect-weather-dist.py")
weather = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weather)


def http(code, after=None):
    return HTTPError("", code, "", {"Retry-After": after} if after else {}, io.BytesIO())


def forecast(place):
    days = [1704110400 + i * 86400 for i in range(3)]
    return dict(latitude=place.latitude, longitude=place.longitude, timezone=place.time_zone,
                utc_offset_seconds=0, current=dict.fromkeys(weather.CURRENT, 1) | {"time": days[0]},
                daily=dict.fromkeys(weather.DAILY, [1]*3) | {
                    "time": days, "sunrise": [d-14400 for d in days], "sunset": [d+14400 for d in days]})


records = list(map(forecast, weather.LOCATIONS))


class RetryTest(unittest.TestCase):
    def collect(self, *responses, waits=()):
        replies = [io.BytesIO(json.dumps(r).encode()) if isinstance(r, (dict, list)) else r
                   for r in responses]
        with patch.object(weather, "urlopen", side_effect=replies) as request, \
                patch.object(weather.time, "sleep") as sleep:
            updates = weather.collect()
        self.assertEqual([c.args[0] for c in sleep.call_args_list], list(waits))
        self.assertEqual(request.call_count, len(replies))
        self.batches = [parse_qs(urlsplit(c.args[0]).query)["latitude"][0].split(",")
                        for c in request.call_args_list]
        return updates

    def test_success(self):
        self.assertEqual(len(self.collect(records)), 22)

    def test_second(self):
        for error in (TimeoutError(), URLError(ConnectionResetError()), http(503),
                      http(429), io.BytesIO(b"{"), {"error": True}):
            self.assertEqual(len(self.collect(error, records, waits=[10])), 22)

    def test_only_missing(self):
        updates = self.collect(records[2:], records[1], records[0], waits=[10, 20])
        self.assertEqual(len(updates), 22)
        self.assertEqual(self.batches[1:], [self.batches[0][:2], self.batches[0][:1]])

    def test_preserve(self):
        old = weather.merge(
            {"locations": {}, "schemaVersion": 1}, self.collect(records))
        for first in (http(500), records[1:]):
            updates = self.collect(first, TimeoutError(), http(502), waits=[10, 20])
            self.assertNotIn(weather.LOCATIONS[0].id, updates)
            self.assertEqual(weather.merge(old, updates), old)

    def test_timeout_budget(self):
        with patch.object(weather.time, "monotonic", side_effect=lambda: self.clock), \
                patch.object(weather.time, "sleep", side_effect=self.advance), \
                patch.object(weather, "urlopen", side_effect=self.timeout) as request:
            self.clock = 0
            self.assertFalse(weather.collect())
            self.assertEqual(request.call_count, 3)
            self.assertEqual(self.clock, 54)

    def advance(self, seconds):
        self.clock += seconds

    def timeout(self, url, timeout):
        self.advance(timeout)
        raise TimeoutError

    def test_rate_limit(self):
        self.assertEqual(len(self.collect(http(429, "12"), records, waits=[12])), 22)
        for after in ("120", "Thu, 01 Jan 2099 00:00:00 GMT"):
            self.assertFalse(self.collect(http(429, after)))

    def test_rejected_location(self):
        old = weather.merge({"locations": {}, "schemaVersion": 1}, self.collect(records))
        for bad in (0, 18, 21):
            rejected = weather.LOCATIONS[bad]
            calls = []

            def serve(batch, deadline, label):
                self.assertNotIn(batch, calls)
                calls.append(batch)
                if rejected in batch:
                    raise http(400)
                return {p.id: {"current": {"time": "2026-01-01T00:00:00Z"}} for p in batch}

            with patch.object(weather, "download", side_effect=serve):
                updates = weather.collect()
            self.assertEqual(len(updates), 21)
            self.assertLessEqual(max(sum(p in group for group in calls) for p in weather.LOCATIONS), 3)
            merged = weather.merge(old, updates)
            self.assertEqual(merged["locations"][rejected.id], old["locations"][rejected.id])

    def test_isolation_stops_on_rate_limit(self):
        self.assertFalse(self.collect(http(400), http(429, "120")))

    def test_permanent(self):
        for error in (http(401), http(404), URLError(ssl.SSLCertVerificationError())):
            self.assertFalse(self.collect(error))


if __name__ == "__main__":
    unittest.main()
