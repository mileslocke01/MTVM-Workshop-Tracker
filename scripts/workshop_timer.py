"""Bounded GitHub Actions self-healing timer & watchdog for MTVM Workshop Tracker."""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

INTERVAL = timedelta(hours=1)
WAIT = timedelta(minutes=57)
UTC_MINUTE = 45
MAX_EARLY = timedelta(minutes=10)
MAX_RETRIES = 2
TARGET_REPORT_HOURS = (10, 22)
REPORT_CATCHUP_WINDOW = timedelta(hours=4)
TIMEZONE = ZoneInfo("America/St_Johns")
API_VERSION = "2022-11-28"
REPO = os.environ.get("GITHUB_REPOSITORY", "mileslocke01/MTVM-Workshop-Tracker")
API = f"https://api.github.com/repos/{REPO}/actions/workflows/"
ACTIVE_STATUSES = {"queued", "in_progress", "waiting", "pending", "requested"}


def api_headers(token):
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "MTVM-Workshop-Timer/1.1",
        "X-GitHub-Api-Version": API_VERSION,
    }


def next_run(now, due):
    """Compute the next :45 UTC slot without crashing if environment wait timer triggers early."""
    if due is not None:
        if due.minute != UTC_MINUTE or due.second != 0 or due.microsecond != 0:
            raise ValueError("Workshop lookups must be aligned to :15 Newfoundland local time")
        if due > now + MAX_EARLY:
            # Environment wait timer woke early (or was omitted); target the next slot cleanly.
            return due if due > now else due + INTERVAL
        if now <= due + timedelta(minutes=2):
            return due + INTERVAL
    # Both NST and NDT have a 30-minute component to the UTC offset.
    earliest = now + WAIT
    on_the_hour = earliest.replace(minute=UTC_MINUTE, second=0, microsecond=0)
    return on_the_hour if on_the_hour >= earliest else on_the_hour + INTERVAL


def scheduled_report_window(now_utc):
    """Return the active America/St_Johns 10:00 AM / 10:00 PM slot ID if inside [-10m, +4h], else None."""
    local_now = now_utc.astimezone(TIMEZONE)
    for day_offset in (-1, 0, 1):
        day = local_now.date() + timedelta(days=day_offset)
        for hour in TARGET_REPORT_HOURS:
            target = datetime(day.year, day.month, day.day, hour, 0, tzinfo=TIMEZONE)
            delta = local_now - target
            if timedelta(minutes=-10) <= delta <= REPORT_CATCHUP_WINDOW:
                return f"{target:%Y-%m-%dT%H:00}-{target.tzname()}"
    return None


def dispatch_mode(now_utc):
    """Use 'auto' during scheduled 10 AM/PM local windows, else 'collect_only' for background snapshots."""
    return "auto" if scheduled_report_window(now_utc) else "collect_only"


def fetch_recent_runs(token, workflow, per_page=10):
    """Inspect recent GitHub Actions runs for a workflow; returns [] on unsupported environments."""
    request = Request(f"{API}{workflow}/runs?per_page={per_page}", headers=api_headers(token), method="GET")
    with urlopen(request, timeout=15) as response:
        payload = json.load(response)
    return payload.get("workflow_runs", [])


def inspect_tracker_state(runs, now_utc, min_spacing=timedelta(minutes=20)):
    """Classify tracker runs to avoid overlapping dispatches or unbounded retry loops."""
    if not runs:
        return {"dispatch": True, "reason": "no_prior_runs", "retry_increment": 0}
    ordered = sorted(runs, key=lambda row: row.get("created_at", ""), reverse=True)
    for run in ordered:
        if run.get("status") in ACTIVE_STATUSES:
            return {"dispatch": False, "reason": f"active_run:{run.get('status')}", "retry_increment": 0}
    latest = ordered[0]
    created_raw = latest.get("created_at")
    if created_raw:
        created = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
        if now_utc - created < min_spacing and latest.get("conclusion") == "success":
            return {"dispatch": False, "reason": "recent_success", "retry_increment": 0}
    if latest.get("conclusion") in {"failure", "timed_out", "cancelled"}:
        return {"dispatch": True, "reason": f"watchdog_retry_after:{latest.get('conclusion')}", "retry_increment": 1}
    return {"dispatch": True, "reason": "scheduled_tick", "retry_increment": 0}


def dispatch(token, workflow, inputs=None):
    """Dispatch a GitHub workflow cleanly, accepting both 204 No Content and 200 JSON responses."""
    body = {"ref": "main"}
    if inputs is not None:
        body["inputs"] = inputs
    request = Request(
        f"{API}{workflow}/dispatches",
        data=json.dumps(body).encode("utf-8"),
        headers=api_headers(token),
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
                if response.status not in (200, 204):
                    raise OSError(f"Unexpected HTTP {response.status} dispatching {workflow}")
                raw = response.read().decode("utf-8").strip()
                if response.status == 200 and raw:
                    run_id = json.loads(raw).get("workflow_run_id")
                    print(f"GitHub accepted {workflow} as run {run_id}")
                else:
                    print(f"GitHub accepted {workflow} (HTTP {response.status})")
            return


def main():
    token = os.environ["TRACKER_ACTIONS_TOKEN"]
    value = os.environ.get("TRACKER_DUE_AT", "")
    due = datetime.fromisoformat(value).astimezone(timezone.utc) if value else None
    retry_count = int(os.environ.get("TRACKER_RETRY_COUNT", "0") or "0")
    now = datetime.now(timezone.utc)
    planned = next_run(now, due)
    early_sleep = min(max((due - now).total_seconds(), 0), 300) if due is not None and now < due else 0
    if early_sleep > 0:
        time.sleep(early_sleep)
        now = datetime.now(timezone.utc)

    runs = []
    try:
        runs = fetch_recent_runs(token, "workshop-tracker.yml")
    except (OSError, ValueError) as error:
        print(f"::warning::Could not inspect recent tracker runs: {error}")

    decision = inspect_tracker_state(runs, now)
    next_retry_count = retry_count + decision["retry_increment"] if decision["retry_increment"] else 0
    if next_retry_count > MAX_RETRIES:
        decision = {"dispatch": False, "reason": "bounded_retry_limit_reached", "retry_increment": 0}

    # Rearm the next hourly slot cleanly (best-effort) before dispatching tracker.
    try:
        dispatch(
            token,
            "workshop-timer.yml",
            {"due_at": planned.isoformat(), "retry_count": str(next_retry_count if next_retry_count <= MAX_RETRIES else 0)},
        )
    finally:
        if decision["dispatch"]:
            mode = dispatch_mode(now)
            dispatch(
                token,
                "workshop-tracker.yml",
                {"mode": mode, "fresh": "false" if mode == "collect_only" else "true", "notify": "true"},
            )
        else:
            print(f"Skipping tracker dispatch: {decision['reason']}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Timer run failed: {error}")
