"""Measure visible Workshop positions within bounded, independently verified scans."""
import html
import os
import re
from urllib.parse import urlencode, parse_qs, urlsplit

from .collect_workshop import APP_ID
from .public_workshop import Links, STEAM, file_ids, main, read, safe

TAGS = ("Weapon", "Equipment", "Animation", "Sound", "Mechanics")
SORTS = {"trend": "Most Popular (One Week)", "totaluniquesubscribers": "Most Subscribed"}


def browse(category, sort, number):
    params = {"appid": APP_ID, "section": "collections" if category == "Collections" else "readytouseitems",
              "browsesort": sort, "p": number, "l": "english", "numperpage": 30}
    if sort == "trend":
        params["days"] = 7
    if category not in ("Overall", "Collections"):
        params["requiredtags[]"] = category
    return STEAM + "/workshop/browse/?" + urlencode(params)


def parse_page(body, sort, category):
    doc = Links(body)
    ids = file_ids(doc)
    total = re.search(r"([\d,]+) (?:entries matching filters|matching entries)", doc.plain, re.I)
    paging = re.search(r"Showing ([\d,]+)\s*[-–]\s*([\d,]+) of ([\d,]+) entries", doc.plain, re.I)
    if not ids or SORTS[sort].lower() not in doc.plain.lower() or not (total or paging):
        raise ValueError("Unverified Steam list, sort or result count")
    count = int((paging[3] if paging else total[1]).replace(",", ""))
    if category == "Collections" and not re.search(r"Browsing:\s*Collections|Browse Collections", doc.plain, re.I):
        raise ValueError("Missing collection list heading")
    if category not in ("Overall", "Collections") and category.lower() not in doc.plain.lower():
        raise ValueError("Missing Workshop tag")
    if not 0 < len(ids) <= min(30, count):
        raise ValueError("Ambiguous Workshop page size")
    return ids, count


def observe(key, item, coverage, position, registry):
    index = "|".join((coverage["category"], coverage["sort"], key))
    previous = registry.get(index, {})
    rank = coverage["offset"] + position if position else None
    prior_rank = previous.get("best")
    thresholds = ["First page"] if rank and coverage["page"] == 1 else []
    thresholds += [f"Top {n}" for n in (10, 25, 50, 100) if rank and rank <= n]
    milestones = dict(previous.get("milestones", {}))
    new = [name for name in thresholds if name not in milestones]
    milestones.update({name: coverage["retrieved_at"] for name in new})
    best = min(prior_rank, rank) if prior_rank and rank else rank or prior_rank
    row = {**coverage, "id": key, "title": item["title"], "rank": rank, "position": position,
           "previous_rank": previous.get("last_rank"), "best": best, "new_milestones": new,
           "percentile": round(100 * (coverage["total"] - rank) / (coverage["total"] - 1), 2)
           if rank and coverage["total"] > 1 else None,
           "status": "observed" if rank else "not_seen_in_scan"}
    registry[index] = {"last_rank": rank or previous.get("last_rank"), "best": best,
                       "last_seen": coverage["retrieved_at"] if rank else previous.get("last_seen"),
                       "milestones": milestones, "latest": row}
    return row


def scan(root, pages, items, registry, errors):
    tags = set(TAGS)
    for item in read(root / "data/latest.json")["items"]:
        tags.update(tag for tag in item.get("tags", []) if re.fullmatch(r"[\w -]{1,45}", tag))
    categories = ["Overall", "Collections", *sorted(tags - {"Collections", "Overall"})]
    depth = min(4, max(1, int(os.getenv("RANKING_PAGES", "2"))))
    observed, scans = [], []
    history = registry.setdefault("ranks", {})
    for sort in SORTS:
        for category in categories:
            hits = {}
            coverage = None
            for number in range(1, depth + 1):
                url = browse(category, sort, number)
                try:
                    body, received, final = pages.get(url)
                    query = parse_qs(urlsplit(final).query)
                    if any(query.get(k) != v for k, v in parse_qs(urlsplit(url).query).items()
                           if k not in ("l", "numperpage")):
                        raise ValueError("Filter or page changed on redirect")
                    ids, total = parse_page(body, sort, category)
                    if len(ids) != min(30, total - len(hits)):
                        raise ValueError("Partial or unexpected page size")
                    if hits.keys() & set(ids) or (coverage and coverage["total"] != total) or len(hits) + len(ids) > total:
                        raise ValueError("Duplicate results or changing page boundaries")
                except (OSError, ValueError) as error:
                    errors.append(f"{category} {sort} page {number}: {error}")
                    break
                age = getattr(pages, "cache_age", {}).get(url)
                coverage = {"category": category, "sort": SORTS[sort], "page": number,
                            "cache_age_seconds": age, "retrieval": "cached" if age else "direct HTTP",
                            "offset": len(hits), "total": total, "source_url": url,
                            "retrieved_at": received, "source": "public Steam browse page"}
                hits.update({key: (coverage, pos) for pos, key in enumerate(ids, 1)})
                if len(hits) == total:
                    break
            if coverage:
                scope = {"depth": coverage["page"], "scanned": len(hits), "complete": len(hits) == total}
                scans.append({**coverage, **scope})
                for key, item in items.items():
                    if item["collection"] == (category == "Collections"):
                        page, position = hits.get(key, (coverage, None))
                        observed.append(observe(key, item, {**page, **scope}, position, history))
    return {"observations": observed, "coverage": scans}


def render(folder, snapshot, registry):
    rows = sorted((r for r in snapshot["observations"] if r["rank"]), key=lambda r: r["rank"])
    lines = ["# Workshop visibility", "", snapshot["collected_at"], "",
             "Positions apply to the scanned pages only. An absent item has no observed position in that scan.", "",
             "| Item | Category | Sort | Rank | Previous | Best | Page / position | Results | Percentile |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="920" height="{80 + len(rows)*30}">',
           '<rect width="100%" height="100%" fill="#101923"/><g fill="#eef6ff" font-family="sans-serif" font-size="14">',
           '<text x="16" y="25">Observed positions · longer bars indicate higher ranks</text>']
    for i, row in enumerate(rows):
        label = f"{row['title'][:35]} · {row['category']} · {row['sort']}"
        lines.append(f"| {safe(row['title'])} | [{safe(row['category'])}]({row['source_url']}) | {row['sort']} "
                     f"| {row['rank']} | {row['previous_rank'] or '—'} | {row['best']} | {row['page']} / {row['position']} "
                     f"| {row['total']} | {row['percentile'] if row['percentile'] is not None else '—'} |")
        y = 58 + 30*i
        width = max(3, 245 * (1 - (row["rank"] - 1) / row["scanned"]))
        svg.append(f'<text x="16" y="{y}">{html.escape(label)}</text><rect x="580" y="{y-13}" width="{width}" '
                   f'height="15" fill="#56d7bd"/><text x="850" y="{y}">#{row["rank"]}</text>')
    if not rows:
        svg.append('<text x="16" y="55">No tracked items found within scan depth</text>')
    lines.extend(["", "## Scan coverage", ""])
    for scan in snapshot["coverage"]:
        lines.append(f"- [{safe(scan['category'])} · {scan['sort']}]({scan['source_url']}) · {scan['scanned']} of "
                     f"{scan['total']} · {scan['depth']} pages · {scan['retrieved_at']}")
    lines.extend("- " + safe(e) for e in snapshot["errors"])
    (folder / "rankings.svg").write_text("\n".join(svg + ["</g></svg>"]), encoding="utf8")
    (folder / "rankings.md").write_text("\n".join(lines) + "\n", encoding="utf8")


if __name__ == "__main__":
    main("rankings", scan, render)
