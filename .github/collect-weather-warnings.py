"""Fetch the national IPMA warnings feed without replacing it on errors."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.error import URLError
from urllib.request import urlopen

SOURCE = "https://api.ipma.pt/open-data/forecast/warnings/warnings_www.json"
LEVELS = {"green", "yellow", "orange", "red"}


def utc_timestamp(value):
    # IPMA's official warning timeline uses UTC. The JSON omits the suffix.
    time = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return time.replace(tzinfo=time.tzinfo or timezone.utc).astimezone(timezone.utc)


def normalize(records, collected_at):
    if not isinstance(records, list):
        raise ValueError("Expected an IPMA warnings array")
    warnings = []
    seen = set()
    for row in records:
        area = row["idAreaAviso"]
        level = row["awarenessLevelID"]
        phenomenon = row["awarenessTypeName"]
        text = row["text"]
        start, end = utc_timestamp(row["startTime"]), utc_timestamp(row["endTime"])
        if (not re.fullmatch("[A-Z]{3}", area) or level not in LEVELS
                or not isinstance(phenomenon, str) or not phenomenon.strip()
                or not isinstance(text, str) or start >= end):
            raise ValueError("Invalid IPMA warning")
        if level == "green" or end <= collected_at:
            continue
        warning = {
            "idAreaAviso": area, "awarenessLevelID": level, "awarenessTypeName": phenomenon,
            "startTime": start.isoformat().replace("+00:00", "Z"),
            "endTime": end.isoformat().replace("+00:00", "Z"),
            "text": text,
        }
        identifier = tuple(warning.values())
        if identifier not in seen:
            seen.add(identifier)
            warnings.append(warning)
    return {
        "schemaVersion": 1,
        "collectedAt": collected_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "warnings": warnings,
    }


def write_snapshot(path, snapshot):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(snapshot, handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")
    temporary.replace(path)


def main():
    try:
        with urlopen(SOURCE, timeout=8) as response:
            snapshot = normalize(json.load(response), datetime.now(timezone.utc))
        write_snapshot(Path(sys.argv[1]), snapshot)
    except (URLError, OSError, AttributeError, TypeError, ValueError, KeyError) as error:
        print(f"IPMA collection failed ({type(error).__name__}); previous snapshot preserved.", file=sys.stderr)
        return 1
    print(f"Collected {len(snapshot['warnings'])} national warnings from IPMA.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
