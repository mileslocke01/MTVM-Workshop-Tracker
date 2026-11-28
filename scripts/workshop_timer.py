import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

INTERVAL = timedelta(hours=1)
WAIT = timedelta(minutes=57)
UTC_MINUTE = 45
MAX_EARLY = timedelta(minutes=10)
API = "https://api.github.com/repos/mileslocke01/MTVM-Workshop-Tracker/actions/workflows/"


def next_run(now, due):
    if due is not None and due > now + MAX_EARLY:
        raise ValueError("Timer woke early. Check the Workshop timer environment wait rule.")
    if due is not None:
        if due.minute != UTC_MINUTE or due.second != 0 or due.microsecond != 0:
            raise ValueError("Workshop lookups must be aligned to :15 Newfoundland local time")
        if now <= due + timedelta(minutes=2):
            return due + INTERVAL
    # Both NST and NDT have a 30-minute component to the UTC offset.
    earliest = now + WAIT
    on_the_hour = earliest.replace(minute=UTC_MINUTE, second=0, microsecond=0)
    return on_the_hour if on_the_hour >= earliest else on_the_hour + INTERVAL


def dispatch(token, workflow, inputs=None):
    body = {"ref": "main"}
    if inputs is not None:
        body["inputs"] = inputs
    request = Request(
        f"{API}{workflow}/dispatches",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "MTVM-Workshop-Timer",
            "X-GitHub-Api-Version": "2026-03-10",
        },
        method="POST",
    )
    for attempt in range(3):
        try:
            response = urlopen(request, timeout=15)
        except OSError as error:
            temporary = not isinstance(error, HTTPError) or error.code in (429, 500, 502, 503, 504)
            if not temporary or attempt == 2:
                raise
            time.sleep(2 ** attempt)
        else:
            with response:
                if response.status == 200:
                    run_id = json.load(response).get("workflow_run_id")
                    print(f"GitHub accepted {workflow} as run {run_id}")
                else:
                    print(f"GitHub accepted {workflow}")
            return


def main():
    token = os.environ["TRACKER_ACTIONS_TOKEN"]
    value = os.environ.get("TRACKER_DUE_AT", "")
    due = datetime.fromisoformat(value).astimezone(timezone.utc) if value else None
    now = datetime.now(timezone.utc)
    planned = next_run(now, due)
    if due is not None and now < due:
        time.sleep((due - now).total_seconds())

    # Arm the next lookup even if this collection dispatch fails.
    try:
        dispatch(token, "workshop-timer.yml", {"due_at": planned.isoformat()})
    finally:
        dispatch(token, "workshop-tracker.yml")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Timer run failed: {error}")
