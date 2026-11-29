"""Public DayZ server inventory sources. No game files are downloaded."""
import ipaddress
import json
import re
import time
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

from .collect_workshop import utc_stamp, valid_id

DAYZ_METRICS = "DayZMetrics"
BEANS = "DayZ Beans"
DZSA = "DZSA Launcher"
DZSA_ORIGIN = "https://dayzsalauncher.com"
DZSA_FEED = DZSA_ORIGIN + "/api/v1/launcher/servers/dayz"
USER_AGENT = "MTVM-Workshop-Tracker"
MAX_FEED_BYTES = 64 * 1024 * 1024

# Prefer the requested providers when a public inventory check is available.
SOURCE_PRIORITY = {DAYZ_METRICS: 0, BEANS: 1, DZSA: 2}


class SameHostRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(newurl)
        allowed_hosts = {"dayzsalauncher.com", "www.dayzsalauncher.com"}
        if target.scheme != "https" or target.netloc not in allowed_hosts:
            raise OSError("Feed redirected away from the public DZSA origin")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_dzsa():
    opener = build_opener(SameHostRedirect())
    def download(url, limit):
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
        with opener.open(request, timeout=12) as response:
            body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("Public response exceeded the configured size limit")
        return body

    robots = RobotFileParser()
    try:
        robot_text = download(DZSA_ORIGIN + "/robots.txt", 512_000).decode("utf-8-sig")
    except HTTPError as error:
        if error.code not in (404, 410):
            raise
    else:
        robots.parse(robot_text.splitlines())
        if not robots.can_fetch(USER_AGENT, DZSA_FEED):
            raise PermissionError("DZSA robots.txt disallows this request")
        delay = robots.crawl_delay(USER_AGENT)
        rate = robots.request_rate(USER_AGENT)
        if (delay and delay > 15) or rate:
            raise PermissionError("DZSA robots.txt declares a crawl policy requiring review")
        if delay:
            time.sleep(delay)
    raw = download(DZSA_FEED, MAX_FEED_BYTES)
    retrieved_at = utc_stamp(datetime.now(timezone.utc))
    return json.loads(raw), retrieved_at


def number(value):
    return value if type(value) is int and value >= 0 else None


def boolean(value):
    return value if type(value) is bool else None


def public_ip(value):
    try:
        address = ipaddress.ip_address(value) if isinstance(value, str) else None
        return address.compressed if address and address.is_global else None
    except ValueError:
        return None


def game_endpoint(ip, port):
    if public_ip(ip) != ip or ip is None or type(port) is not int or not 0 < port <= 65535:
        return None
    return f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"


def workshop_id(value):
    item_id = str(value) if type(value) in (int, str) else ""
    return item_id if valid_id(item_id) else None


def inventory(mods, id_field="id", title_field="title"):
    if not isinstance(mods, list):
        return [], False
    entries = {}
    complete = True
    for mod in mods:
        item_id = workshop_id(mod.get(id_field)) if isinstance(mod, dict) else None
        if not item_id:
            complete = False
            continue
        entries[item_id] = {"id": item_id, "title": mod.get(title_field) or None}
    return sorted(entries.values(), key=lambda mod: mod["id"]), complete


def parse_dzsa(payload, retrieved_at, tracking_ids, known_endpoints):
    items = payload.get("result")
    if not isinstance(items, list) or not items:
        raise ValueError("DZSA returned an empty or unrecognizable server inventory feed")
    observations = []
    incomplete = 0
    parsed = 0
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("endpoint"), dict):
            incomplete += 1
            continue
        query = item["endpoint"]
        ip = public_ip(query.get("ip"))
        game_port = number(item.get("gamePort"))
        endpoint = game_endpoint(ip, game_port)
        if not endpoint:
            incomplete += 1
            continue
        parsed += 1
        mods, complete = inventory(item.get("mods"), "steamWorkshopId", "name")
        if not complete:
            incomplete += 1
        if endpoint not in known_endpoints and not any(mod["id"] in tracking_ids for mod in mods):
            continue
        first_person = boolean(item.get("firstPersonOnly"))
        online = boolean(item.get("online"))
        # The launcher server feed provides advertised listings and player counts.
        # Treat status as unknown if the payload does not state it.
        players, capacity = number(item.get("players")), number(item.get("maxPlayers"))
        observations.append({
            "source": DZSA, "source_url": DZSA_FEED, "source_id": endpoint,
            "retrieved_at": retrieved_at, "inventory_observed_at": None,
            "ip": ip, "game_port": game_port, "query_port": number(query.get("port")),
            "name": item.get("name"), "country": item.get("country"), "map": item.get("map"),
            "online": online, "players": players, "max_players": capacity,
            "peak_players": None, "peak_window": None, "rank": None,
            "password": boolean(item.get("password")),
            "perspective": None if first_person is None else "1PP" if first_person else "1PP/3PP",
            "inventory_complete": complete and bool(mods), "mods": mods,
        })
    if not parsed:
        raise ValueError("DZSA feed contained no usable public game endpoints")
    return observations, {"status": "partial" if incomplete else "available", "retrieved_at": retrieved_at,
                          "inventories_scanned": parsed, "incomplete_rows": incomplete, "source_url": DZSA_FEED}


def lookup_urls(item_id, title):
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "mod"
    return {
        DAYZ_METRICS: f"https://dayzmetrics.com/mod/{item_id}/{slug}",
        BEANS: f"https://dayzbeanslauncher.com/metrics?mods={item_id}",
    }
