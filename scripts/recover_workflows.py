"""Read-only assessment by default. Only retry a typed, fully transient indicator failure."""
import argparse
from base64 import b64decode
from hashlib import sha256
from datetime import datetime, timedelta, timezone
import io
import json
import os
import re
from urllib.request import Request, urlopen
import zipfile

if __package__:
    from .fetch_indicators import SERIES
else:
    from fetch_indicators import SERIES

WORKFLOWS = {"latest-news-pt", "weather-dist", "weather-warnings", "fetch-indicators"}


def moment(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def decision(run, siblings, status, now):
    name = run["path"].split("/")[-1].removesuffix(".yml")
    if name not in WORKFLOWS or run["head_branch"] != "main" or run["conclusion"] != "failure":
        return "outside_policy"
    if run["status"] != "completed" or run["event"] != "repository_dispatch" or run["run_attempt"] != 1:
        return "not_first_automatic_attempt"
    if any(row["id"] != run["id"] and (row["status"] != "completed" or
           (moment(row["created_at"]) > moment(run["created_at"]) and
            (row["conclusion"] == "success" or row["event"] == "repository_dispatch")))
           for row in siblings):
        return "active_or_newer_successful_run"
    age = now - moment(run["updated_at"])
    if not timedelta(0) <= age <= timedelta(minutes=40):
        return "outside_recovery_window"
    if name != "fetch-indicators":
        return "cause_not_confirmed"
    label = re.fullmatch(r"Indicadores (\d{4}-\d{2}-\d{2})", run.get("display_title", ""))
    if not label or label[1] != now.date().isoformat():
        return "indicator_slot_expired_or_unknown"
    if any(row["id"] != run["id"] and row["run_attempt"] > 1 and
           (row.get("display_title") == run["display_title"] or
            now - moment(row["updated_at"]) < timedelta(hours=1)) for row in siblings):
        return "slot_already_retried"
    if not isinstance(status, dict) or status.get("successfulCollectionAt") is not None:
        return "cause_not_confirmed"
    failed = status.get("failed")
    if (not isinstance(failed, dict) or failed.keys() != SERIES.keys()
            or any(cause != "transient_upstream" for cause in failed.values())
            or status.get("updated") or status.get("unchanged") or status.get("snapshotSha256")):
        return "cause_not_confirmed"
    return "eligible"


class GitHub:
    def __init__(self):
        self.base = "https://api.github.com/repos/" + os.environ["GITHUB_REPOSITORY"]
        self.token = os.environ["GH_TOKEN"]

    def get(self, path, method="GET", raw=False):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                   "User-Agent": "UltimaHora-Recovery"}
        with urlopen(Request(self.base + path, headers=headers, method=method), timeout=12) as res:
            return res.read(2_000_001) if raw else json.load(res) if res.status != 201 else None

    def indicator_status(self, run):
        records = self.get(f"/actions/runs/{run['id']}/artifacts")["artifacts"]
        result = next((row for row in records if row["name"] == f"indicator-collection-{run['run_attempt']}"
                       and not row["expired"]), None)
        if result is None:
            return None
        # The API redirects artifact downloads to temporary signed storage. Fetch via gh
        # in the workflow or use the signed redirect without forwarding the token.
        from urllib.request import HTTPRedirectHandler, build_opener

        class ArtifactRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, url):
                if not url.startswith("https://"):
                    return None
                return Request(url, headers={"User-Agent": "UltimaHora-Recovery"})

        request = Request(self.base + f"/actions/artifacts/{result['id']}/zip",
                          headers={"Authorization": f"Bearer {self.token}", "User-Agent": "UltimaHora-Recovery"})
        with build_opener(ArtifactRedirect()).open(request, timeout=12) as response:
            payload = response.read(2_000_001)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            item = archive.getinfo("indicator-status.json")
            if item.file_size > 30_000:
                return None
            return json.loads(archive.read(item))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=int)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    client = GitHub()
    safe = os.environ.get("MAINTENANCE_ENABLE_WORKFLOW_RERUNS") == "true" and args.execute
    run = client.get(f"/actions/runs/{args.run_id}")
    name = run["path"].split("/")[-1].removesuffix(".yml")
    if name not in WORKFLOWS:
        return
    siblings = client.get(f"/actions/workflows/{name}.yml/runs?branch=main&per_page=30")["workflow_runs"]
    status = client.indicator_status(run) if name == "fetch-indicators" else None
    outcome = decision(run, siblings, status, datetime.now(timezone.utc))
    if run["run_attempt"] > 1 and name == "fetch-indicators":
        outcome = "recovery_requires_review"
        if run["conclusion"] == "success" and status and status.get("successfulCollectionAt") and status.get("snapshotSha256"):
            snapshot = client.get("/contents/digest/indicators.json?ref=main")
            if sha256(b64decode(snapshot["content"])).hexdigest() == status["snapshotSha256"]:
                outcome = "recovery_verified_collection"
    elif safe and outcome == "eligible":
        # Re-read before mutation. The workflow concurrency group serializes this job.
        fresh = client.get(f"/actions/runs/{args.run_id}")
        recent = client.get(f"/actions/workflows/{name}.yml/runs?branch=main&per_page=30")["workflow_runs"]
        outcome = decision(fresh, recent, status, datetime.now(timezone.utc))
        if outcome == "eligible":
            client.get(f"/actions/runs/{args.run_id}/rerun-failed-jobs", method="POST")
            outcome = "rerun_requested"
    report = f"### Recovery · {name}\n\nRun {args.run_id}: `{outcome}`\n"
    print(report)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(report)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write(f"outcome={outcome}\n")


if __name__ == "__main__":
    main()
