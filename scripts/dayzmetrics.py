"""Public server and mod HTML only. No private search API or inferred endpoints."""
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from .public_workshop import Links, PublicPages
from .server_sources import DAYZ_METRICS, game_endpoint, lookup_urls, public_ip, workshop_id

ORIGIN = "https://dayzmetrics.com"
# Verified canonical paths can differ from today's Workshop title.
SLUGS = {
    "3818579618": "budget-rifle-pack",
    "3842450523": "mtvm408-408-cheytac-expansion",
    "3842661346": "mtvm308-308-win-expansion",
    "3843587482": "mtvm338-338-lapua-magnum-expansion",
    "3843276988": "mtvmiles-ammunition",
    "3843872999": "mtvm300prc-300-prc-precision-rifle-expansion",
    "3842230025": "mtvm50-50-bmg-anti-materiel-expansion",
}

# Indexed pages for rechecking. A name alone is never an installation or an identity.
RECHECK = (
    "/server/401385409/stonik-jan",
    "/server/129695671/peaceland-adventure",
    "/server/293848472/dab-bros",
    "/server/418730754/r3b0l4n",
    "/server/296100562/r3b0l4n",
    "/server/150175200/1st-lone-star-pvp-ai-raiding",
)


def path_of(link):
    url = urlsplit(urljoin(ORIGIN, link))
    if url.hostname in ("dayzmetrics.com", "www.dayzmetrics.com"):
        return url.path
    return ""


def listing(body, item_id):
    page = Links(body)
    verified = any(urlsplit(url).hostname == "steamcommunity.com"
                   and urlsplit(url).path.rstrip("/") == "/sharedfiles/filedetails"
                   and parse_qs(urlsplit(url).query).get("id") == [item_id] for url, _ in page.links)
    if not verified or "DayZ servers running" not in page.plain:
        raise ValueError("Unverified mod landing page")
    return {path_of(link) for link, _ in page.links if re.fullmatch(r"/server/[1-9]\d*/[^/?]+/?", path_of(link))}


def detail(body, received, url):
    page = Links(body)
    ident = re.fullmatch(r"/server/([1-9]\d*)/[^/?]+/?", path_of(url))
    title = re.search(r"<h1\b[^>]*>(.*?)</h1>", body, re.I | re.S)
    if not ident or not title or not re.search(r"Mods\s*\(\d+\)", page.plain):
        raise ValueError("Unrecognized public server inventory")
    name = Links(title[1]).plain
    mods = {}
    for href, label in page.links:
        match = re.match(r"^/mod/(\d+)(?:/|$)", path_of(href))
        if match and workshop_id(match[1]):
            mods[match[1]] = {"id": match[1], "title": label}
    if not mods:
        raise ValueError("Inventory has no reliable Workshop IDs")
    def value(pattern):
        match = re.search(pattern, page.plain, re.I)
        return match[1] if match else None

    status = (value(r"\bStatus\s+(Online|Offline|Unknown)\b") or "").lower()
    pop = re.search(r"Players online\s+(\d+)\s*/\s*(\d+)", page.plain, re.I)
    endpoint = re.search(r"\b(?:Game address|Game IP|Connect)\s*:?\s*([\d.]+):(\d+)\b", page.plain, re.I)
    ip, port = (public_ip(endpoint[1]), int(endpoint[2])) if endpoint else (None, None)
    if not game_endpoint(ip, port):
        ip, port = None, None
    rank = value(r"\bRank\s*#([\d,]+)")
    password = (value(r"Password(?: protected)?\s+(Yes|No)") or "").lower()
    return {"source": DAYZ_METRICS, "source_id": ident[1], "source_url": url,
            "retrieved_at": received, "inventory_observed_at": None, "name": name,
            "ip": ip, "game_port": port, "map": value(r"\bMap\s+(.+?) servers\b"),
            "country": value(r"\bLocation\s+(.+?)\s+Type\b"),
            "rank": int(rank.replace(",", "")) if rank else None,
            "password": {"yes": True, "no": False}.get(password),
            "online": {"online": True, "offline": False}.get(status),
            "players": int(pop[1]) if pop else None, "max_players": int(pop[2]) if pop else None,
            "perspective": value(r"\b([13]PP)\b"), "mods": list(mods.values()),
            "inventory_complete": False}


def discover(titles, prior):
    pages = PublicPages(ORIGIN, len(titles) + 38, seconds=110)
    paths = set(RECHECK)
    for row in prior.values():
        for entry in [*row.get("evidence", [row]), *row.get("provider_evidence", {}).values()]:
            if entry["source"] == DAYZ_METRICS and path_of(entry["source_url"]).startswith("/server/"):
                paths.add(path_of(entry["source_url"]))
    errors, scans, rows = [], {}, []
    for key, title in sorted(titles.items()):
        url = lookup_urls(key, SLUGS.get(key, title))[DAYZ_METRICS]
        try:
            body, received, final = pages.get(url)
            if not path_of(final).startswith(f"/mod/{key}/"):
                raise ValueError("Mod redirected to a different ID")
            found = listing(body, key)
            paths.update(found)
            scans[key] = {"source_url": final, "retrieved_at": received, "links": len(found)}
        except (OSError, ValueError) as exc:
            errors.append(f"{key}: {exc}")
    for path in sorted(paths, key=lambda path: (path not in RECHECK, path)):
        try:
            row = detail(*pages.get(ORIGIN + path))
            if row["source_id"] != path.split("/")[2]:
                raise ValueError("Server identity changed")
            if any(m["id"] in titles for m in row["mods"]):
                rows.append(row)
        except (OSError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    return rows, {"status": "partial" if scans or rows else "unavailable", "source_url": ORIGIN,
                  "retry_at": pages.retry_at,
                  "retrieved_at": max([v["retrieved_at"] for v in scans.values()] +
                                      [r["retrieved_at"] for r in rows], default=None),
                  "scans": scans, "errors": errors, "requested": len(titles),
                  "scope": "Public mod lists and known server pages. Offline and hidden listings may be omitted."}
