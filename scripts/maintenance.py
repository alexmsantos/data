"""Read-only production checks. Run with Python 3.9+."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from . import source_clock
else:
    import source_clock

UTC = timezone.utc
LISBON = ZoneInfo("Europe/Lisbon")
SITE = "https://www.ultimahora.org"
DATA = "https://raw.githubusercontent.com/alexmsantos/data/main/"
FEEDS = {"news": "digest/digestpt.json", "weather": "weather-dist.json",
         "warnings": "weather-warnings.json", "indicators": "digest/indicators.json"}
ACTIONS = "https://api.github.com/repos/alexmsantos/data/actions/workflows/"
MEDIA = set("Público|Observador|Expresso|RTP Notícias|Económico|Notícias ao Minuto|SIC Notícias|Eco|CNN Portugal|DN|CM|JN|Negócios|Renascença|SOL".split("|"))
LOCATIONS = set("viana-do-castelo braga porto vila-real braganca aveiro viseu guarda coimbra castelo-branco leiria lisboa santarem setubal portalegre evora beja faro funchal ponta-delgada angra-do-heroismo horta".split())
AZORES = {"ponta-delgada", "angra-do-heroismo", "horta"}
PERIODS = {"monthly": r"-(0[1-9]|1[0-2])", "quarterly": r"-Q[1-4]", "semiannual": r"-S[12]", "annual": ""}
UNITS = dict.fromkeys("inflation unemployment gdp house_prices rents public_debt poverty_risk youth_unemployment gender_pay_gap early_school_leaving renewable_energy".split(), "%")
UNITS.update(population="habitantes", birth_rate="‰", fertility="filhos por mulher", life_expectancy="anos",
             leaving_home_age="anos", annual_salary="€", minimum_wage="€", net_migration="pessoas")
WORKFLOWS = {
    "latest-news-pt": (35, 5), "weather-dist": (105, 2), "weather-warnings": (165, 2),
    "fetch-indicators": (31 * 60, 3), "check-news-digest": (8 * 1440, 25),
}

class CheckError(RuntimeError):
    def __init__(self, code, retries=0):
        super().__init__(code)
        self.retries = retries


class ActionsReadError(CheckError):
    pass


def require(condition, code):
    if not condition:
        raise CheckError(code)


def instant(value):
    require(isinstance(value, str) and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})", value
    ), "timestamp_without_zone_or_invalid")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def web_url(value):
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not re.search(r"\s", value)


def text(value):
    return isinstance(value, str) and bool(value.strip()) and "\ufffd" not in value


class ObserveRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, retries=False, opener=None, sleep=time.sleep, expected_redirect=None, sample=None):
    if opener is None:
        opener = build_opener(ObserveRedirect()).open if expected_redirect or sample is not None else urlopen
    attempts = 0
    started = time.monotonic()
    while True:
        try:
            with opener(Request(url, headers={"User-Agent": "UltimaHora-Maintenance/1.0"}), timeout=5) as response:
                require(response.status == 200, "unexpected_http_status")
                body = response.read(2_000_001)
                require(0 < len(body) <= 2_000_000, "unexpected_response_size")
                if sample is not None:
                    cache = response.headers.get("x-vercel-cache", "").upper()
                    sample.update(status=200, bytes=len(body),
                                  cache=cache if cache in {"HIT", "MISS", "STALE", "BYPASS"} else "UNKNOWN")
                    require(response.headers.get_content_type() == "application/json", "feed_content_type")
                return body, round(time.monotonic() - started, 2), attempts
        except HTTPError as exc:
            with exc:
                if (exc.code in {301, 308} and expected_redirect and
                        exc.headers.get("Location") == expected_redirect):
                    return b"", round(time.monotonic() - started, 2), attempts
                retry_after = exc.headers.get("Retry-After")
            code = f"http_{exc.code}"
            transient = exc.code in {500, 502, 503, 504} and not retry_after
        except (URLError, TimeoutError, ConnectionError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            transient = isinstance(reason, (TimeoutError, ConnectionError))
            code = "network_timeout_or_connection" if transient else "network_error"
        if not (retries and transient and attempts < 2):
            raise CheckError(code, attempts)
        sleep(0.5 * 2 ** attempts)
        attempts += 1


def news(data, now, previous):
    require(isinstance(data, list) and all(isinstance(group, list) for group in data), "news_schema")
    articles = [a for group in data for a in group]
    require(bool(articles), "empty_news")
    issues, dates, urls = [], [], []
    media = Counter()
    offsets = Counter()
    history = previous.get("articleTimes", {})
    current = {}
    latest_by_media = {}
    for article in articles:
        try:
            title, url, source = (article[k] for k in ("title", "url", "media"))
            require(text(title) and web_url(url) and text(source), "invalid_news_fields")
            published = instant(article["date_published"])
        except (CheckError, TypeError, KeyError, ValueError):
            issues.append("invalid_news_article")
            continue
        media[source] += 1
        urls.append(url)
        # Keep a bounded, hashed baseline without writing article URLs into reports.
        key = sha256(url.encode()).hexdigest()[:24]
        current[key] = published.isoformat()
        if key in history:
            offsets[(published - instant(history[key])).total_seconds()] += 1
        if published > now + timedelta(minutes=5):
            issues.append("news_in_future")
        elif published <= now:
            dates.append(published)
            latest_by_media[source] = max(published, latest_by_media.get(source, published))
    if max(offsets[3600], offsets[-3600]) >= 3:
        issues.append("systematic_one_hour_shift")
    if len(urls) - len(set(urls)) >= max(3, len(urls) // 10):
        issues.append("excessive_news_duplicates")
    local = now.astimezone(LISBON)
    # Broad thresholds account for nights, weekends and low-volume days.
    relaxed = local.weekday() >= 5 or not 9 <= local.hour < 22
    latest = max(dates, default=None)
    if not latest or now - latest > timedelta(hours=16 if relaxed else 8):
        issues.append("news_not_recent")
    stale_media = sorted(source for source, stamp in latest_by_media.items()
                         if source in MEDIA and now - stamp > timedelta(hours=72 if relaxed else 36))
    if stale_media:
        issues.append("news_media_stale")
    if MEDIA - media.keys():
        issues.append("news_media_missing")
    if len(urls) < 60 or (previous.get("count", 0) >= 60 and len(urls) < previous["count"] * 0.65):
        issues.append("news_volume_drop")
    return issues, latest, {"count": len(urls), "missingMedia": sorted(MEDIA - media.keys()),
                            "staleMedia": stale_media, "articleTimes": current}


def ine_news(data):
    require(isinstance(data, list) and bool(data), "empty_or_invalid_feed")
    for row in data:
        require(text(row["title"]) and web_url(row["link"]), "invalid_ine_article")
        datetime.strptime(row["publishedDate"], "%d-%m-%Y")
    return [], None, {}


def weather(data, now):
    require(data["schemaVersion"] == 1 and set(data["locations"]) == LOCATIONS, "weather_coverage")
    dates = []
    issues = []
    for name, row in data["locations"].items():
        zone_name = "Atlantic/Azores" if name in AZORES else "Atlantic/Madeira" if name == "funchal" else "Europe/Lisbon"
        require(row["timeZone"] == zone_name, "weather_timezone")
        zone = ZoneInfo(zone_name)
        current = row["current"]
        stamp = instant(current["time"])
        dates.append(stamp)
        require(finite(current["temperature"]) and finite(current["weathercode"]), "invalid_weather_current")
        forecasts = row["daily"]
        require(isinstance(forecasts, list) and len(forecasts) >= 3, "missing_forecasts")
        days = []
        for forecast in forecasts:
            day = date.fromisoformat(forecast["date"])
            days.append(day)
            dawn, dusk = (instant(forecast[k]) for k in ("sunrise", "sunset"))
            require(dawn < dusk and dawn.astimezone(zone).date() == dusk.astimezone(zone).date() == day, "invalid_solar_cycle")
            low, high = forecast["min"], forecast["max"]
            require(finite(low) and finite(high) and low <= high and finite(forecast["weathercode"]), "invalid_forecast")
        require(all(b - a == timedelta(days=1) for a, b in zip(days, days[1:])), "inconsistent_forecast_days")
        require(stamp.astimezone(zone).date() in days, "forecast_current_day_missing")
    if now - min(dates) > timedelta(hours=5):
        issues.append("weather_stale")
    if max(dates) > now + timedelta(minutes=20):
        issues.append("weather_in_future")
    return issues, min(dates), {"locations": len(dates)}


def warnings(data, now):
    require(data["schemaVersion"] == 1 and isinstance(data["warnings"], list), "warnings_schema")
    updated = instant(data["collectedAt"])
    for row in data["warnings"]:
        require(isinstance(row["idAreaAviso"], str) and bool(re.fullmatch(r"[A-Z]{3}", row["idAreaAviso"]))
                and row["awarenessLevelID"] in {"yellow", "orange", "red"}
                and text(row["awarenessTypeName"]) and isinstance(row["text"], str)
                and instant(row["startTime"]) < instant(row["endTime"]), "invalid_warning")
    issues = []
    if not now - timedelta(hours=3) <= updated <= now + timedelta(minutes=5):
        issues.append("warnings_timestamp_outside_window")
    return issues, updated, {"warnings": len(data["warnings"])}


def indicators(data, projected=False):
    require(data["country"] == "PT" and UNITS.keys() <= data["indicators"].keys(), "missing_indicators")
    missing_comparisons = []
    for name, unit in UNITS.items():
        row = data["indicators"][name]
        frequency = row["frequency"]
        require(frequency in PERIODS and row["unit"] == unit and
                (text(row["label"]) if projected else text(row["dataset"])), "indicator_metadata")
        if projected:
            require(not {"dataset", "url"}.intersection(row), "indicator_extra_metadata")
        pattern = r"\d{4}" + PERIODS[frequency]
        def observation(point):
            require(bool(re.fullmatch(pattern, point["period"])) and finite(point["value"]), "invalid_observation")
            return point["period"], point["value"]
        def series(points):
            values = dict(map(observation, points))
            require(len(values) == len(points) and len(values) >= 2, "invalid_indicator_history")
            return values
        history = series(row["history"])
        latest, value = observation(row["latest"])
        require(latest == max(history) and history[latest] == value, "invalid_latest_observation")
        comparison = row.get("comparison")
        if comparison is None:
            if name not in {"population", "net_migration", "minimum_wage"}:
                missing_comparisons.append(name)
            continue
        eu = series(comparison["history"])
        eu_latest, eu_value = observation(comparison["latest"])
        period = comparison["common_period"]
        require(comparison["geo"] == "EU27_2020" and eu_latest == max(eu) and eu[eu_latest] == eu_value
                and observation(comparison["portugal"]) == (period, history[period])
                and observation(comparison["eu"]) == (period, eu[period]), "invalid_eu_comparison")
    return ["missing_eu_comparisons"] if missing_comparisons else [], None, {"missingComparisons": missing_comparisons}


def workflow(data, name, now):
    runs = data["workflow_runs"]
    require(isinstance(runs, list), "actions_schema")
    cadence, limit = WORKFLOWS[name]
    if not runs:
        return ["workflow_no_runs"], None, {}
    issues = []
    automatic = [r for r in runs if r["event"] in {"schedule", "repository_dispatch"}]
    completed = [r for r in runs if r["status"] == "completed"]
    passed = [instant(r["updated_at"]) for r in completed if r["conclusion"] == "success"]
    failed = [r for r in completed[:3] if r["conclusion"] in {"failure", "timed_out", "action_required"}]
    if cadence and (not automatic or now - instant(automatic[0]["created_at"]) > timedelta(minutes=cadence)):
        issues.append("workflow_automatic_run_missing")
    startup_failures = [r["id"] for r in completed if r["conclusion"] == "startup_failure"]
    if completed and completed[0]["conclusion"] == "startup_failure":
        issues.append("workflow_startup_failure")
    if failed and completed[0] in failed:
        issues.append("workflow_repeated_failure" if len(failed) == 3 else "workflow_failed")
    running = [r for r in runs if r["status"] == "in_progress"]
    if len(running) > 1:
        issues.append("workflow_overlap")
    durations = [
        (instant(r["updated_at"]) - instant(r["run_started_at"])).total_seconds()
        for r in completed if r.get("run_started_at")
    ]
    baseline = sorted(durations[1:])
    if ((durations and durations[0] > max(limit * 60, 3 * baseline[len(baseline) // 2] if baseline else 0))
            or any(now - instant(r["run_started_at"]) > timedelta(minutes=limit + 2)
                   for r in running if r.get("run_started_at"))):
        issues.append("workflow_duration_high")
    latest = completed[0] if completed else {}
    return issues, max(passed, default=None), {
        "latestConclusion": latest.get("conclusion"), "latestRunId": latest.get("id"),
        "medianDurationSeconds": baseline[len(baseline) // 2] if baseline else None,
        "durationSamples": len(durations), "inProgress": len(running),
        "startupFailureRunIds": startup_failures,
        "recoveryDecision": "human_review_required" if issues else None,
    }


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("type") == "module":
            self.files["js"] = attrs.get("src")
        if tag == "link" and attrs.get("rel") == "stylesheet" and attrs.get("href", "").startswith("/assets/"):
            self.files["css"] = attrs["href"]


def delivery_mode(asset):
    # Derive the contract from the deployed site, never from endpoint success.
    # Known public bundles represent the previous deployment and the flag-off build.
    if sha256(asset).hexdigest() in {
        "dd2c1b66013aa55b4a66c047aa4443997021c1d4c7ceca50f5008bfbdd442269",
        "cdf2f9322d549e9077aaf1436204a59fa29f8011ef89af580afe1a4c6cdfead5",
    }:
        return "raw"
    if b"/api/feeds/" in asset:
        return "endpoints"
    return "unknown"


def public_subset(data, snapshot):
    """Compare only exposed properties, preserving list order and JSON types."""
    if isinstance(data, dict):
        return isinstance(snapshot, dict) and all(
            key in snapshot and public_subset(value, snapshot[key]) for key, value in data.items())
    if isinstance(data, list):
        return isinstance(snapshot, list) and len(data) == len(snapshot) and all(
            public_subset(a, b) for a, b in zip(data, snapshot))
    return (type(data) is type(snapshot) or (finite(data) and finite(snapshot))) and data == snapshot


def compare_snapshot(name, data, snapshot, updated, snapshot_updated, get):
    if public_subset(data, snapshot):
        return "match"
    # Raw main may trail the published snapshot. Recheck using the last commit
    # for this public path before counting a mismatch as evidence.
    path = FEEDS[name]
    try:
        log, _, _ = get("https://api.github.com/repos/alexmsantos/data/commits?sha=main&per_page=1&path=" + path)
        sha = json.loads(log)[0]["sha"]
        require(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha), "invalid_public_revision")
        body, _, _ = get(f"https://raw.githubusercontent.com/alexmsantos/data/{sha}/{path}")
        if public_subset(data, json.loads(body)):
            return "revision_match"
    except (CheckError, TypeError, AttributeError, IndexError, KeyError, ValueError, RecursionError):
        return "unconfirmed"
    if updated and snapshot_updated and updated > snapshot_updated:
        return "endpoint_ahead"
    return "different"


def site(url, read):
    body, seconds, retries = read(url)
    parser = Assets()
    parser.feed(body.decode())
    require(set(parser.files) == {"js", "css"}, "site_assets_missing_from_html")
    for kind, path in parser.files.items():
        require(isinstance(path, str) and path.startswith("/assets/") and path.endswith("." + kind), "site_asset_url")
        asset, _, attempts = read(urljoin(url, path))
        require(not asset.lstrip().startswith(b"<"), "site_asset_returned_html")
        if kind == "js":
            mode = delivery_mode(asset)
        retries += attempts
    issues = ["site_slow"] if seconds > 2.5 else []
    if mode == "unknown":
        issues.append("unrecognized_feed_delivery")
    return issues, None, {"seconds": seconds, "retries": retries, "delivery": mode}


def upstream(data, kind):
    if kind == "open-meteo":
        require(finite(data["current"]["temperature_2m"]) and isinstance(data["current"]["time"], int), "open_meteo_schema")
    if kind == "ipma":
        require(isinstance(data, list) and all(isinstance(row, dict) and
                {"startTime", "endTime", "awarenessLevelID"} <= row.keys() for row in data), "ipma_schema")
    if kind == "eurostat":
        require("time" in data["id"] and isinstance(data["value"], (dict, list)) and bool(data["value"]), "eurostat_schema")
    return [], None, {}


MIRROR_WORKFLOWS = {
    "news": ("latest-news-pt", 25), "weather": ("weather-dist", 25),
    "warnings": ("weather-warnings", 55), "indicators": ("fetch-indicators", 1380),
    "ine": ("ine--destaques", 55),
}
ACTIONS_RUNS = "https://api.github.com/repos/alexmsantos/data/actions/runs/"


def mirror_status(runs, read_jobs, instant, since):
    for run in runs:
        if run["conclusion"] != "success" or instant(run["created_at"]) < since:
            continue
        jobs = read_jobs(run["id"])
        selected = next((step for job in jobs for step in job.get("steps", [])
                         if step["name"] == "Select successful public snapshot"), None)
        if selected and selected["conclusion"] == "skipped":
            # The hourly collector can legitimately skip an already published slot.
            continue
        mirror = next((job for job in jobs if job["name"].startswith("mirror-private / ")), None)
        step = next((step for step in (mirror or {}).get("steps", [])
                     if step["name"] == "Private snapshot verified"), None)
        if not step or step["conclusion"] != "success" or not selected:
            return ["mirror_unconfirmed"], None, {"verified": False}
        end = instant(step["completed_at"])
        delay = max(0, round((end - instant(selected["completed_at"])).total_seconds()))
        return ["mirror_slow"] if delay > 90 else [], end, {"verified": True, "publisherLagSeconds": delay}
    # Collection failures stay with the upstream checks. No mirror was expected.
    return [], None, {"verified": False}


def read_actions_json(url, token=None):
    # Keep the read-only credential on GitHub's exact API host, without redirects.
    require(url.startswith((ACTIONS, ACTIONS_RUNS)), "unexpected_actions_url")
    opener = build_opener(ObserveRedirect()).open
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "UltimaHora-Maintenance/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with opener(Request(url, headers=headers), timeout=5) as response:
            payload = response.read(2_000_001)
            require(0 < len(payload) <= 2_000_000, "unexpected_response_size")
            return json.loads(payload)
    except HTTPError as error:
        with error:
            if error.code in {403, 429} and error.headers.get("X-RateLimit-Remaining") == "0":
                code = "actions_primary_rate_limit"
            elif error.code in {403, 429} and error.headers.get("Retry-After"):
                code = "actions_rate_limit_retry_after"
            elif error.code == 403 and b"secondary rate limit" in error.read(4096).lower():
                code = "actions_secondary_rate_limit"
            else:
                code = f"actions_http_{error.code}"
        # This is an evidence read. Never retry a rejected Actions API request.
        raise ActionsReadError(code) from error
    except (URLError, TimeoutError, ConnectionError) as error:
        raise ActionsReadError("actions_transport_error") from error


def run_checks(now, previous, retries, read=request, mirror_window=None, actions_read=None):
    def get(url, **options):
        return read(url, retries=retries, **options)

    def verify_alias():
        body, seconds, attempts = get("https://ultimahora.org/", expected_redirect=SITE + "/")
        require(not body, "site_alias_redirect_missing")
        return [], None, {"seconds": seconds, "retries": attempts}

    def json_check(url, validate):
        payload, seconds, attempts = get(url)
        issues, updated, metrics = validate(json.loads(payload))
        return issues, updated, {**metrics, "seconds": seconds, "retries": attempts}

    def source_clock_check():
        def compare(data):
            return source_clock.compare(
                data, now, lambda url: request(url, opener=build_opener(ObserveRedirect()).open)[0], instant)
        if "news" in observed:
            return compare(observed["news"][0])
        return json_check(DATA + FEEDS["news"], compare)

    observed = {}
    extra = {name: {} for name in FEEDS}

    def validate(name, data, projected):
        if name == "news":
            return news(data, now, previous.get(name, {}).get("metrics", {}))
        if name == "indicators":
            return indicators(data, projected)
        return (weather if name == "weather" else warnings)(data, now)

    def primary(name):
        metrics = extra[name]
        metrics["delivery"] = mode
        if mode == "raw":
            return json_check(DATA + FEEDS[name], lambda data: validate(name, data, False))
        # Never substitute a healthy public snapshot when an endpoint fails.
        samples = metrics["samples"] = []
        attempts = 0
        issues = []
        for _ in range(2):
            sample = {}
            samples.append(sample)
            start = time.monotonic()
            try:
                payload, _, retried = get(SITE + "/api/feeds/" + name, sample=sample)
            except CheckError as error:
                if str(error).startswith("http_") and str(error)[5:].isdigit():
                    sample["status"] = int(str(error)[5:])
                error.retries += attempts
                raise
            finally:
                sample["milliseconds"] = round((time.monotonic() - start) * 1000)
            sample["retries"] = retried
            attempts += retried
            data = json.loads(payload)
            problems, updated, values = validate(name, data, True)
            issues.extend(problems)
            sample["valid"] = not problems
        observed[name] = (data, updated)
        return issues, updated, {**values, "retries": attempts}

    def reference(name):
        payload, seconds, attempts = get(DATA + FEEDS[name])
        data = json.loads(payload)
        issues, updated, values = validate(name, data, False)
        values.pop("articleTimes", None)
        comparison = "primary_unavailable"
        if name in observed:
            primary_data, primary_updated = observed[name]
            comparison = compare_snapshot(name, primary_data, data, primary_updated, updated, get)
            if comparison == "different":
                issues.append("production_snapshot_divergence")
        return issues, updated, {**values, "seconds": seconds, "retries": attempts,
                                 "comparison": comparison}

    checks = {
        "source-clock": (1380, source_clock_check),
        "site-alias": (0, verify_alias),
    }
    checks["ine"] = (55, lambda: json_check(DATA + "digest/latest--ine.json", ine_news))
    for kind, url in (
        ("open-meteo", "https://api.open-meteo.com/v1/forecast?latitude=38.72&longitude=-9.14&current=temperature_2m&timeformat=unixtime"),
        ("ipma", "https://api.ipma.pt/open-data/forecast/warnings/warnings_www.json"),
        ("eurostat", "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/prc_hicp_manr?geo=PT&freq=M&unit=RCH_A&coicop=CP00&lastTimePeriod=1"),
    ):
        checks[kind] = (55 if kind != "eurostat" else 1380,
                        lambda kind=kind, url=url: json_check(url, lambda d: upstream(d, kind)))
    def workflow_check(name):
        started = time.monotonic()
        read_api = actions_read or read_actions_json
        data = read_api(ACTIONS + name + ".yml/runs?branch=main&per_page=10")
        issues, updated, metrics = workflow(data, name, now)
        return issues, updated, {**metrics, "seconds": round(time.monotonic() - started, 2), "retries": 0}

    for name in WORKFLOWS:
        checks["actions/" + name] = (25 if name == "latest-news-pt" else 55,
            lambda name=name: workflow_check(name))

    if mirror_window and actions_read:
        def mirror_check(workflow_name):
            runs = actions_read(ACTIONS + workflow_name + ".yml/runs?branch=main&status=completed&per_page=5")
            return mirror_status(runs["workflow_runs"],
                                 lambda run_id: actions_read(ACTIONS_RUNS + f"{int(run_id)}/jobs")["jobs"],
                                 instant, mirror_window[0])

        for feed, (workflow_name, minutes) in MIRROR_WORKFLOWS.items():
            checks["preview-mirror/" + feed] = (minutes, lambda name=workflow_name: mirror_check(name))

    def check(item):
        name, (minutes, probe) = item
        old = previous.get(name, {})
        if old.get("checkedAt") and now - instant(old["checkedAt"]) < timedelta(minutes=minutes):
            return name, old
        supervises_workflow = name.startswith(("actions/", "preview-mirror/"))
        inconclusive = False
        try:
            issues, updated, metrics = probe()
        except CheckError as error:
            issues, updated, metrics = [str(error)], None, {"retries": error.retries}
            inconclusive = supervises_workflow
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError):
            issues, updated, metrics = ["invalid_response_schema"], None, {}
            inconclusive = supervises_workflow
        metrics.update(extra.get(name, {}))
        old_issues = old.get("issues", {})
        counts = {code: old_issues.get(code, 0) + 1 for code in sorted(set(issues))}
        # A successfully retried GET is recovered only after validation succeeds.
        recovered = not counts and metrics.get("retries", 0) > 0
        if inconclusive:
            state = "diagnostico_inconclusivo"
        elif any(n >= 3 for n in counts.values()):
            state = "intervencao_humana" if name.startswith("actions/") else "falha_persistente"
        elif any(n >= 2 for n in counts.values()):
            state = "degradacao_parcial"
        elif counts:
            state = "falha_temporaria"
        else:
            state = "resolvido_automaticamente" if recovered else "operacional"
        if supervises_workflow:
            metrics["diagnosis"] = (
                "supervision_read_failed" if inconclusive else
                "workflow_startup_failed" if "workflow_startup_failure" in issues else
                "workflow_failure_confirmed" if {"workflow_failed", "workflow_repeated_failure"}.intersection(issues) else
                "workflow_issue_observed" if issues else "no_issue_observed"
            )
        return name, {
            "checkedAt": now.isoformat(), "state": state, "issues": counts, "metrics": metrics,
            "lastSuccessfulCheck": now.isoformat() if not counts else old.get("lastSuccessfulCheck"),
            "sourceUpdatedAt": updated.isoformat() if updated else old.get("sourceUpdatedAt"),
            "requiresHuman": any(n >= 3 for n in counts.values()),
            "intervention": ("retried_read_and_validated" if recovered else "retried_read_unresolved")
                if metrics.get("retries") else None,
        }

    with ThreadPoolExecutor(max_workers=8) as pool:
        # Decide routing from the actual JS. Unknown or unreadable assets do
        # not silently switch a failing production delivery back to Raw.
        _, homepage = check(("site", (0, lambda: site(SITE, get))))
        mode = homepage["metrics"].get("delivery", "unknown")
        main = [(name, (0, lambda name=name: primary(name))) for name in FEEDS]
        result = {"site": homepage, **dict(pool.map(check, main))}
        if mode != "raw":
            for name in FEEDS:
                checks["snapshot/" + name] = (0, lambda name=name: reference(name))
        result.update(pool.map(check, checks.items()))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path(".maintenance/state.json"))
    parser.add_argument("--report", type=Path, default=Path(".maintenance/maintenance-status.json"))
    args = parser.parse_args()
    now = datetime.now(UTC)
    saved = json.loads(args.state.read_text()) if args.state.exists() else {}
    # Do not count observations from an abandoned or expired cache as consecutive.
    previous = saved.get("checks", {}) if saved and now - instant(saved["checkedAt"]) < timedelta(hours=4) else {}
    retries = os.getenv("MAINTENANCE_ENABLE_READ_RETRIES") == "true"
    start = os.getenv("ULTIMAHORA_PREVIEW_OBSERVATION_START")
    window = (instant(start), instant(start) + timedelta(hours=72)) if start else None
    token = os.getenv("MAINTENANCE_ACTIONS_TOKEN")
    active = window and window[0] <= now <= window[1]
    checks = run_checks(now, previous, retries, mirror_window=window if active else None,
                        actions_read=(lambda url: read_actions_json(url, token)) if token else None)
    states = ("intervencao_humana", "falha_persistente", "degradacao_parcial", "falha_temporaria",
              "diagnostico_inconclusivo", "resolvido_automaticamente", "operacional")
    state = next(s for s in states if any(row["state"] == s for row in checks.values()))
    args.state.parent.mkdir(parents=True, exist_ok=True)
    args.state.write_text(json.dumps({"checkedAt": now.isoformat(), "checks": checks}))
    for row in checks.values():
        row["metrics"].pop("articleTimes", None)
    report = {"schemaVersion": 1, "checkedAt": now.isoformat(), "mode": "observation",
              "readRetries": retries, "state": state, "checks": checks}
    if window:
        report["previewObservation"] = {"startsAt": window[0].isoformat(),
                                        "endsAt": window[1].isoformat(), "active": bool(active)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    new_alerts = sorted(
        f"{name}/{code}" for name, row in checks.items() for code, count in row["issues"].items()
        if count == (2 if name == "site" and code != "site_slow" else 3)
        and row["checkedAt"] == now.isoformat()
    )
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output_file:
            output_file.write(f"new_alert={str(bool(new_alerts)).lower()}\n")
    summary = [f"### Última Hora · {state}", "", "| Verificação | Estado | Ocorrências |",
               "| --- | --- | --- |"]
    for name, row in checks.items():
        issues = ", ".join(f"{key} ({count})" for key, count in row["issues"].items())
        startup_ids = row["metrics"].get("startupFailureRunIds", [])
        if startup_ids:
            history = "startup_failure: " + ", ".join(f"[{run_id}](https://github.com/alexmsantos/data/actions/runs/{run_id})" for run_id in startup_ids)
            issues = ", ".join(filter(None, (issues, history)))
        summary.append(f"| {name} | {row['state']} | {issues} |")
    for feed in FEEDS:
        row = checks[feed]
        metrics = row["metrics"]
        reference = checks.get("snapshot/" + feed, {})
        # Bounded operational telemetry only. No raw payload, URLs or response headers.
        event = {"at": now.isoformat(), "feed": feed, "delivery": metrics.get("delivery"),
                 "state": row["state"], "issues": sorted(row["issues"]),
                 "retries": metrics.get("retries", 0), "samples": metrics.get("samples", []),
                 "updated": row["sourceUpdatedAt"] if not row["issues"] else None,
                 "comparison": reference.get("metrics", {}).get("comparison"),
                 "referenceState": reference.get("state")}
        print("FEED_METRIC " + json.dumps(event, separators=(",", ":")))
    if window:
        summary.extend(["", f"Preview · {window[0].isoformat()} / {window[1].isoformat()}"])
        for name, row in checks.items():
            if name.startswith("preview-mirror/") and row["metrics"].get("verified"):
                summary.append(f"- {name} · {row['metrics']['publisherLagSeconds']} s")
    output = "\n".join(summary) + "\n"
    print(output)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
            file.write(output)


if __name__ == "__main__":
    main()
