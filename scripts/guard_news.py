"""Validate a collected digest before publishing, preserving valid source snapshots."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


def normalize(payload, now):
    if not isinstance(payload, list) or not payload:
        raise ValueError("empty or invalid source")
    articles = []
    for row in payload:
        if not isinstance(row, dict):
            raise ValueError("invalid article")
        title, url, published, media = (row.get(k) for k in ("title", "url", "date_published", "media"))
        if not all(isinstance(value, str) and value.strip() for value in (title, url, published, media)):
            raise ValueError("missing article field")
        parsed = urlsplit(url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or re.search(r"\s", url):
            raise ValueError("invalid link")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})", published):
            raise ValueError("publication timestamp requires an explicit zone")
        stamp = datetime.fromisoformat(published.replace("Z", "+00:00")).astimezone(timezone.utc)
        if stamp > now:
            raise ValueError("publication time in the future")
        articles.append({**row, "date_published": stamp.isoformat().replace("+00:00", "Z")})
    return articles


def choose(candidate, previous, now):
    def validate(blob):
        try:
            return normalize(json.loads(blob), now)
        except (ValueError, TypeError):
            return None

    new, old = validate(candidate), validate(previous)
    if new and (not old or (latest(new) >= latest(old) and len(new) * 2 >= len(old))):
        return new, False
    if old:
        # Preserve the raw available snapshot, including its original timestamps.
        return old, True
    raise ValueError("no valid source snapshot")


def latest(articles):
    return max(datetime.fromisoformat(row["date_published"].replace("Z", "+00:00")) for row in articles)


def serialize(data):
    return (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def atomic_write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def publish(paths, destination, now):
    staged = []
    for path in paths:
        previous = subprocess.run(["git", "show", f"HEAD:{path.as_posix()}"],
                                  capture_output=True, check=False).stdout
        candidate = path.read_bytes() if path.exists() else b""
        try:
            articles, preserved = choose(candidate, previous, now)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        staged.append((path, previous if preserved else serialize(articles), articles, preserved))

    # Validate all sources before writing any file. The workflow publishes only if this exits successfully.
    for path, content, _, preserved in staged:
        if preserved:
            print(f"::warning::{path}: preserved last valid source snapshot")
        atomic_write(path, content)
    atomic_write(destination, serialize([articles for _, _, articles, _ in staged]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, default=Path("digest/digestpt.json"))
    args = parser.parse_args()
    publish(args.sources, args.out, datetime.now(timezone.utc))


if __name__ == "__main__":
    main()
