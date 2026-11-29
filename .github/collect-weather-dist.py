"""Collect and merge the Open-Meteo feed used by Última Hora."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Location:
    id: str
    label: str
    latitude: float
    longitude: float
    time_zone: str = "Europe/Lisbon"

    def metadata(self):
        return {
            "label": self.label, "latitude": self.latitude, "longitude": self.longitude,
            "timeZone": self.time_zone,
        }


LOCATIONS = (
    Location("viana-do-castelo", "Viana do Castelo", 41.6932, -8.8329),
    Location("braga", "Braga", 41.5454, -8.4265),
    Location("porto", "Porto", 41.1579, -8.6291),
    Location("vila-real", "Vila Real", 41.2953, -7.7466),
    Location("braganca", "Bragança", 41.8061, -6.7567),
    Location("aveiro", "Aveiro", 40.6405, -8.6538),
    Location("viseu", "Viseu", 40.6566, -7.9125),
    Location("guarda", "Guarda", 40.5373, -7.2676),
    Location("coimbra", "Coimbra", 40.2033, -8.4103),
    Location("castelo-branco", "Castelo Branco", 39.8222, -7.4909),
    Location("leiria", "Leiria", 39.7436, -8.8071),
    Location("lisboa", "Lisboa", 38.7223, -9.1393),
    Location("santarem", "Santarém", 39.2369, -8.6850),
    Location("setubal", "Setúbal", 38.5244, -8.8882),
    Location("portalegre", "Portalegre", 39.2967, -7.4285),
    Location("evora", "Évora", 38.5714, -7.9135),
    Location("beja", "Beja", 38.0151, -7.8632),
    Location("faro", "Faro", 37.0194, -7.9304),
    Location("funchal", "Funchal", 32.6669, -16.9241, "Atlantic/Madeira"),
    Location("ponta-delgada", "Ponta Delgada", 37.7412, -25.6756, "Atlantic/Azores"),
    Location("angra-do-heroismo", "Angra do Heroísmo", 38.6550, -27.2200, "Atlantic/Azores"),
    Location("horta", "Horta", 38.5348, -28.6266, "Atlantic/Azores"),
)
CURRENT = ("temperature_2m", "weather_code", "is_day", "wind_speed_10m", "wind_direction_10m")
DAILY = ("weather_code", "temperature_2m_min", "temperature_2m_max", "sunrise", "sunset")
FORECAST_DAYS = 3
SCHEMA_VERSION = 1


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def instant(timestamp):
    if type(timestamp) is not int:
        raise ValueError("Expected a Unix timestamp")
    return datetime.fromtimestamp(timestamp, timezone.utc)


def iso(timestamp):
    return instant(timestamp).isoformat().replace("+00:00", "Z")


def normalize(place, raw):
    current = raw["current"]
    daily = raw["daily"]
    times = daily["time"]
    if len(times) != FORECAST_DAYS or any(len(daily[field]) != len(times) for field in DAILY):
        raise ValueError("Incomplete daily forecast")
    if not all(number(current[field]) for field in CURRENT) or current["is_day"] not in (0, 1):
        raise ValueError("Invalid current conditions")
    zone = ZoneInfo(place.time_zone)
    response_offset = raw["utc_offset_seconds"]
    if type(response_offset) is not int:
        raise ValueError("Invalid UTC offset")
    response_zone = timezone(timedelta(seconds=response_offset))
    current_time = instant(current["time"])
    if current_time > datetime.now(timezone.utc) + timedelta(hours=1):
        raise ValueError("Future observation")
    forecast = []
    for index, timestamp in enumerate(times):
        # Daily timestamps encode the forecast date in the API's fixed offset.
        # The sunrise and sunset timestamps below are real UTC instants.
        date = instant(timestamp).astimezone(response_zone).date()
        low, high = daily["temperature_2m_min"][index], daily["temperature_2m_max"][index]
        code = daily["weather_code"][index]
        sunrise, sunset = daily["sunrise"][index], daily["sunset"][index]
        if (not all(number(value) for value in (low, high, code)) or low > high
                or instant(sunrise).astimezone(zone).date() != date
                or instant(sunset).astimezone(zone).date() != date or sunrise >= sunset
                or (forecast and date.isoformat() <= forecast[-1]["date"])):
            raise ValueError("Invalid daily forecast")
        forecast.append({
            "date": date.isoformat(), "weathercode": code, "min": low, "max": high,
            "sunrise": iso(sunrise), "sunset": iso(sunset),
        })
    return {
        **place.metadata(),
        "current": {
            "time": iso(current["time"]), "temperature": current["temperature_2m"],
            "weathercode": current["weather_code"], "is_day": current["is_day"],
            "windspeed": current["wind_speed_10m"], "winddirection": current["wind_direction_10m"],
        },
        "daily": forecast,
    }


def matches(place, raw):
    if not isinstance(raw, dict) or raw.get("timezone") != place.time_zone:
        return False
    lat, lon = raw.get("latitude"), raw.get("longitude")
    return (number(lat) and number(lon)
            and math.hypot(lat - place.latitude, (lon - place.longitude) * math.cos(math.radians(place.latitude))) < 0.16)


def read_response(places, raw):
    records = raw if isinstance(raw, list) else [raw]
    updates = {}
    for place in places:
        candidates = [record for record in records if matches(place, record)]
        if len(candidates) != 1 or sum(matches(other, candidates[0]) for other in places) != 1:
            continue
        try:
            updates[place.id] = normalize(place, candidates[0])
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            print(f"Invalid weather record for {place.id}", file=sys.stderr)
    return updates


def download(places, deadline):
    api_key = os.environ.get("OPEN_METEO_API_KEY")
    host = "customer-api.open-meteo.com" if api_key else "api.open-meteo.com"
    params = {
        "latitude": ",".join(str(place.latitude) for place in places),
        "longitude": ",".join(str(place.longitude) for place in places),
        "timezone": ",".join(place.time_zone for place in places),
        "current": ",".join(CURRENT), "daily": ",".join(DAILY),
        "forecast_days": FORECAST_DAYS, "timeformat": "unixtime",
    }
    if api_key:
        params["apikey"] = api_key
    remaining = deadline - time.monotonic()
    if remaining < 1:
        raise TimeoutError
    with urlopen(f"https://{host}/v1/forecast?{urlencode(params)}", timeout=min(8, remaining)) as response:
        return read_response(places, json.load(response))


def collect():
    deadline = time.monotonic() + 35
    updates = {}
    rejected = False
    for attempt in range(2):
        try:
            updates = download(LOCATIONS, deadline)
            break
        except HTTPError as error:
            print(f"Open-Meteo returned HTTP {error.code}", file=sys.stderr)
            if error.code == 400:
                rejected = True
                break
            if error.code < 500:
                return updates
        except (URLError, TimeoutError, ValueError):
            print("Weather batch unavailable", file=sys.stderr)
        if attempt == 1:
            return updates
        time.sleep(1)

    # A partial response or rejected input is recoverable. Avoid fanning out
    # requests when the upstream service is unavailable or rate-limiting.
    if not updates and not rejected:
        return updates

    regions = defaultdict(list)
    for place in LOCATIONS:
        if place.id not in updates:
            regions[place.time_zone].append(place)

    def recover(places):
        if deadline - time.monotonic() < 1:
            return False
        try:
            updates.update(download(places, deadline))
        except HTTPError as error:
            if error.code != 400:
                print(f"Weather recovery stopped at HTTP {error.code}", file=sys.stderr)
                return False
            if len(places) > 1:
                middle = len(places) // 2
                return recover(places[:middle]) and recover(places[middle:])
        except (URLError, TimeoutError, ValueError):
            return False
        return True

    for places in regions.values():
        if not recover(places):
            break
    return updates


def write_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(value, handle, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        handle.write("\n")
    temporary.replace(path)


def merge(previous, updates):
    if previous.get("schemaVersion") != SCHEMA_VERSION or not isinstance(previous.get("locations"), dict):
        raise ValueError("Unsupported weather-dist schema")
    result = {}
    for place in LOCATIONS:
        old = previous["locations"].get(place.id) or {}
        new = updates.get(place.id)
        old_time = (old.get("current") or {}).get("time", "")
        if new and new["current"]["time"] >= old_time:
            result[place.id] = new
        elif old_time:
            result[place.id] = old
        else:
            result[place.id] = {**place.metadata(), "current": None, "daily": []}
    return {"schemaVersion": SCHEMA_VERSION, "locations": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("collect").add_argument("output", type=Path)
    merge_command = commands.add_parser("merge")
    merge_command.add_argument("previous", type=Path)
    merge_command.add_argument("updates", type=Path)
    merge_command.add_argument("output", type=Path)
    args = parser.parse_args()

    if args.command == "collect":
        updates = collect()
        missing = [place.id for place in LOCATIONS if place.id not in updates]
        if missing:
            print("No new data for: " + ", ".join(missing), file=sys.stderr)
        if not updates:
            return 1
        write_json(args.output, updates)
        print(f"Collected {len(updates)}/{len(LOCATIONS)} locations")
    else:
        previous = json.loads(args.previous.read_text(encoding="utf-8")) if args.previous.exists() else {
            "schemaVersion": SCHEMA_VERSION, "locations": {},
        }
        updates = json.loads(args.updates.read_text(encoding="utf-8"))
        write_json(args.output, merge(previous, updates))
    return 0


if __name__ == "__main__":
    sys.exit(main())
