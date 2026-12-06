"""Bounded public reads and independent snapshot publication for Workshop sidecars."""
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

from .collect_collections import fetch_collection_details
from .collect_workshop import APP_ID, CREATOR, PROFILE_URL, fetch_details, timestamp, utc_stamp

AGENT = "MTVM-Workshop-Tracker"
STEAM = "https://steamcommunity.com"


def now():
    return datetime.now(timezone.utc)


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else default


def safe(text):
    plain = html.escape(" ".join(str(text).split()))
    return re.sub(r"([\\|\[\]*_~\x60])", r"\\\1", plain).replace("@", "@\u200b")


class Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.hostname.removeprefix("www.") != req.host.removeprefix("www."):
            raise PermissionError("Cross-site redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PublicPages:
    def __init__(self, origin, budget, seconds=85):
        self.origin = origin
        self.deadline = time.monotonic() + seconds
        self.remaining = budget
        self.opener = build_opener(Redirects())
        self.delay = 1.2
        self.next_read = 0
        self.cache = {}
        self.cache_age = {}
        self.retry_at = None
        self.rules = RobotFileParser()
        try:
            body, _, _ = self.download(origin + "/robots.txt")
        except HTTPError as error:
            if error.code not in (404, 410):
                raise
            body = ""
        self.rules.parse(body.splitlines())
        rate = self.rules.request_rate(AGENT)
        self.delay = max(self.delay, self.rules.crawl_delay(AGENT) or 0, rate.seconds / rate.requests if rate else 0)
        self.next_read = time.monotonic() + self.delay

    def download(self, url):
        if self.remaining <= 0 or time.monotonic() + 9 >= self.deadline:
            raise TimeoutError("Public scan budget exhausted")
        self.remaining -= 1
        request = Request(url, headers={"User-Agent": AGENT, "Accept-Language": "en-US"})
        with self.opener.open(request, timeout=8) as response:
            body = response.read(5_000_001)
            if len(body) > 5_000_000:
                raise ValueError("Oversized response")
            age = response.headers.get("Age", "")
            self.cache_age[url] = int(age) if age.isdecimal() else None
            return body.decode("utf-8-sig"), utc_stamp(now()), response.geturl()

    def get(self, url):
        if url in self.cache:
            return self.cache[url]
        if not url.startswith(self.origin + "/") or not self.rules.can_fetch(AGENT, url):
            raise PermissionError("Public access restricted")
        if self.next_read >= self.deadline:
            raise TimeoutError("Crawl delay exceeds scan budget")
        time.sleep(max(0, self.next_read - time.monotonic()))
        try:
            self.cache[url] = self.download(url)
        except HTTPError as error:
            if error.code in (401, 403, 429, 503):
                self.remaining = 0
                retry = error.headers.get("Retry-After") if error.headers else None
                if retry:
                    from email.utils import parsedate_to_datetime
                    self.retry_at = utc_stamp(now() + timedelta(seconds=int(retry)) if retry.isdecimal()
                                              else parsedate_to_datetime(retry))
            raise
        finally:
            self.next_read = time.monotonic() + self.delay
        return self.cache[url]


class Links(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.links = []
        self.text = []
        self.anchor = None
        self.hidden = False
        self.feed(body)
        self.close()
        self.plain = " ".join(" ".join(self.text).split())

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        if tag == "a":
            self.anchor = [dict(attrs).get("href") or "", []]

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)
            if self.anchor:
                self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        if tag == "a" and self.anchor:
            self.links.append((self.anchor[0], " ".join(self.anchor[1]).strip()))
            self.anchor = None


def targets(root, pages, known, errors):
    data = root / "data"
    originals = read(data / "latest.json")["items"]
    items = {r["id"]: {"title": r["title"], "collection": False} for r in originals}
    owned = dict(known.get("owned", {}))
    for row in read(data / "collections.json", {}).get("collections", []):
        if str(row.get("creator")) == CREATOR:
            owned[row["id"]] = row["title"]
    try:
        ids = set()
        for page in range(1, 5):
            url = f"{PROFILE_URL}?appid={APP_ID}&section=collections&l=english&p={page}"
            links = Links(pages.get(url)[0])
            found = file_ids(links)
            if not found:
                if page == 1:
                    errors.append("Collection profile returned no verifiable links")
                break
            ids.update(found)
            if len(found) < 30:
                break
        if not ids or ids.issubset(items):
            # The profile sometimes returns the default item tab. Verify candidate
            # collections against Steam ownership before tracking them.
            fallback = f"{STEAM}/workshop/browse/?appid={APP_ID}&section=collections&l=english"
            ids.update(file_ids(Links(pages.get(fallback)[0])))
        ids.difference_update(items)
        if ids:
            collections = fetch_collection_details(ids)
            for key, row in fetch_details(sorted(ids)).items():
                if (row.get("result") == 1 and str(row.get("creator")) == CREATOR
                        and str(row.get("consumer_app_id")) == str(APP_ID) and collections.get(key, {}).get("result") == 1):
                    owned[key] = row["title"]
    except (OSError, ValueError, KeyError) as exc:
        errors.append(f"Collection discovery: {exc}")
    if not owned:
        errors.append("No creator-owned collections verified on this profile")
    known["owned"] = owned
    items.update({key: {"title": title, "collection": True} for key, title in owned.items()})
    return items


def file_ids(page):
    ids = {}
    for href, _ in page.links:
        match = re.search(r"^(?:https?://steamcommunity\.com)?/(?:sharedfiles|workshop)/filedetails/?\?(?:[^#]*&)?id=([1-9]\d*)(?:[&#]|$)", href)
        if match:
            ids[match[1]] = None
    return list(ids)


def collect(root, name, scan, render, *, fresh=False, client=PublicPages):
    folder = root / "data" / name
    folder.mkdir(parents=True, exist_ok=True)
    reports = root / "reports"
    reports.mkdir(exist_ok=True)
    attempt = folder / "attempt.json"
    previous = read(attempt, {})
    hours = max(1, min(168, int(os.getenv(name.upper() + "_INTERVAL_HOURS", "3"))))
    start = now()
    run_id = os.getenv("GITHUB_RUN_ID")
    if previous and not fresh and start < timestamp(previous["attempted_at"]) + timedelta(hours=hours):
        return
    if previous.get("retry_at") and start < timestamp(previous["retry_at"]):
        return
    state = {"attempted_at": utc_stamp(start), "run_id": run_id, "interval_hours": hours}
    pages = None
    try:
        registry = read(folder / "registry.json", {})
        errors = []
        pages = client(STEAM, 52)
        items = targets(root, pages, registry, errors)
        result = scan(root, pages, items, registry, errors)
        if name == "comments" and not result["comments"] and any(registry.get("threads", {}).values()):
            raise ValueError("No prior comments visible. Retaining last verified import.")
        if not result["coverage"]:
            raise ValueError("; ".join(errors[:3]) or "No verified public responses")
        received = max(row["retrieved_at"] for row in result["coverage"])
        state.update(status="partial" if errors else "ok", errors=errors)
        snapshot = {**state, "collected_at": received, "fresh_until": utc_stamp(timestamp(received) + timedelta(hours=hours)),
                    "items": items, **result}
        history = folder / "history.jsonl"
        old = history.read_bytes() if history.exists() else b""
        row = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        with TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp)
            for path in (folder, reports):
                (stage / path.name).mkdir()
            staged = stage / name
            (staged / "history.jsonl").write_bytes(old + (b"\n" if old and not old.endswith(b"\n") else b"") + row)
            for path, obj in [(staged / "latest.json", snapshot), (staged / "registry.json", registry),
                              (stage / "reports" / f"{name}_summary.json", snapshot)]:
                path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
            render(stage / "reports", snapshot, registry)
            for path in (reports, folder):
                for file in (stage / path.name).iterdir():
                    file.replace(path / file.name)
    except Exception as exc:
        state.update(status="unavailable", errors=[f"{type(exc).__name__}: {exc}"[:350]])
        print(f"::warning::{name} retrieval failed. Retaining the previous snapshot.")
    if any("429" in error or "503" in error for error in state["errors"]):
        state["retry_at"] = utc_stamp(start + timedelta(hours=hours))
    if pages and getattr(pages, "retry_at", None):
        state["retry_at"] = max(state.get("retry_at", ""), pages.retry_at)
    scratch = attempt.with_suffix(".tmp")
    scratch.write_text(json.dumps(state, indent=2) + "\n", encoding="utf8")
    scratch.replace(attempt)


def main(name, scan, render):
    import sys
    collect(Path(__file__).resolve().parents[1], name, scan, render, fresh="--fresh" in sys.argv)
