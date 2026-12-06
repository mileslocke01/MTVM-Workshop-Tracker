"""Render the server evidence, coverage, adoption and collection history."""
import json
from html import escape

from .collect_workshop import timestamp
from .render_workshop import ACCENT, GRID, MUTED, TEXT, svg
from .server_sources import lookup_urls

DISPLAY = {
    "direct": "Originals", "indirect": "Repacks", "either": "Either", "both": "Both",
    "population": "Population", "capacity": "Capacity",
}
SERVER_FILES = ("servers.md", "servers_summary.json", "server_adoption.svg", "server_growth.svg",
                "server_population.svg", "server_distribution.svg")


def freshness(summary, when):
    if not summary or not summary.get("collected_at"):
        return "unavailable"
    if timestamp(summary["fresh_until"]) < when:
        return "stale"
    return "fresh" if summary["coverage_complete"] else "partial"


def safe(value):
    if value is None:
        return "—"
    return " ".join(str(value).split()).replace("|", "&#124;").replace("[", "&#91;").replace("]", "&#93;")


def fmt(value):
    return f"{value:,}" if type(value) is int else safe(value)


def json_text(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def bar_chart(title, points):
    if not points:
        return svg(title, 96, [f'<text x="24" y="67" fill="{MUTED}">No verified values yet</text>'])
    height = 72 + 30 * len(points)
    maximum = max((count for _, count in points), default=0) or 1
    parts = [f'<text x="24" y="32" fill="{TEXT}" font-size="19">{escape(title)}</text>']
    for i, (label, count) in enumerate(points):
        y = 59 + 30 * i
        width = 620 * count / maximum
        parts.extend([
            f'<text x="24" y="{y}" fill="{TEXT}">{escape(label[:36])}</text>',
            f'<rect x="252" y="{y - 13}" width="{width:.2f}" height="16" rx="4" fill="{ACCENT}"/>',
            f'<text x="{262 + width:.2f}" y="{y}" fill="{TEXT}">{count:,}</text>',
        ])
    return svg(title, height, parts)


def growth_chart(history):
    points = history[-96:]
    if not points:
        return bar_chart("Observed server adoption history", [])
    stamps = [timestamp(row["collected_at"]) for row in points]
    duration = max((stamps[-1] - stamps[0]).total_seconds(), 1)
    height = 226
    maximum = max((row["metrics"]["either"] for row in points), default=0) or 1
    coords = [(56 + 852 * (t - stamps[0]).total_seconds() / duration, 170 - 108 * row["metrics"]["either"] / maximum)
              for t, row in zip(stamps, points)]
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    parts = [
        f'<text x="24" y="31" fill="{TEXT}" font-size="19">Observed servers with inventory evidence</text>',
        f'<line x1="56" x2="908" y1="170" y2="170" stroke="{GRID}"/>',
        f'<polyline points="{path}" fill="none" stroke="{ACCENT}" stroke-width="3"/>',
    ]
    for (x, y), row in zip(coords, points):
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{ACCENT}"><title>'
                     f'{escape(row["collected_at"])} · {row["metrics"]["either"]}</title></circle>')
    parts.append(f'<text x="56" y="202" fill="{MUTED}">{stamps[0]:%Y-%m-%d %H:%M} UTC</text>')
    if len(stamps) > 1:
        parts.append(f'<text x="908" y="202" text-anchor="end" fill="{MUTED}">{stamps[-1]:%Y-%m-%d %H:%M} UTC</text>')
    return svg("Observed server adoption history", height, parts)


def portfolio_section(summary, when):
    status = freshness(summary, when)
    return {
        "status": status,
        "collected_at": summary.get("collected_at") if summary else None,
        "collected_at_local": summary.get("collected_at_local") if summary else None,
        "fresh_until": summary.get("fresh_until") if summary else None,
        "collection_run_id": summary.get("collection_run_id") if summary else None,
        "metrics": summary.get("metrics") if summary else None,
        "report": "servers.md",
        "summary": "servers_summary.json",
    }


def portfolio_markdown(section):
    m = section["metrics"]
    lines = ["## Server adoption", ""]
    if m is None:
        lines.append("Server inventory coverage is unavailable.")
    else:
        lines.append(
            f"**{m['either']} servers with inventory evidence** · {m['direct']} direct · "
            f"{m['indirect']} indirect · {m['both']} both · {m['online_confirmed']} confirmed online."
        )
        lines.append("")
        lines.append(f"**Server data** · {section['status']} · {section['collected_at_local']}")
    lines.extend(["", "[Server inventory, coverage and charts](servers.md)", ""])
    return "\n".join(lines)


def add_to_portfolio(folder, output, section):
    json_path = folder / "combined.json"
    md_path = folder / "combined.md"
    if not json_path.exists() or not md_path.exists():
        return
    data = json.loads(json_path.read_text(encoding="utf-8"))
    data["server_adoption"] = section
    (output / "combined.json").write_text(json_text(data), encoding="utf-8", newline="\n")
    text = md_path.read_text(encoding="utf-8").split("\n## Server adoption\n", 1)[0].rstrip()
    (output / "combined.md").write_text(text + "\n\n" + portfolio_markdown(section), encoding="utf-8", newline="\n")


def markdown_report(summary, originals, packs, sources, associations, status):
    metrics = summary.get("metrics", {})
    lines = ["# MTVM server adoption", "", f"**Coverage** · {status.title()}",
             "", f"**Collected in Newfoundland** · {summary.get('collected_at_local') or 'Unavailable'}"]
    if summary.get("fresh_until"):
        lines.extend(["", f"**Fresh until** · {summary['fresh_until']} UTC"])
    lines.extend([
        "",
        "Counts cover servers with exact Workshop IDs in a public inventory. Last-known or offline matches can be included "
        "and are identified below. Provider coverage can be incomplete. Player totals describe advertised server population.",
        "",
        "| Direct | Indirect | Either | Both | Online verified | Players | Capacity |",
        "|---:|---:|---:|---:|---:|---:|---:|",
        "| " + " | ".join(fmt(metrics.get(k)) for k in ("direct", "indirect", "either", "both", "online_confirmed", "population", "capacity")) + " |",
        "",
        "![Direct and indirect server adoption](server_adoption.svg)",
        "",
        "![Observed adoption over time](server_growth.svg)",
        "",
        "![Known population and capacity](server_population.svg)",
        "",
        "![Country and map distribution](server_distribution.svg)",
        "",
        "## Per original mod",
        "",
        "| Mod | Direct installations | Indirect installations | Deduplicated |",
        "|---|---:|---:|---:|",
    ])
    mod_rows = {mod["id"]: mod for mod in summary.get("mods", [])}
    for item_id, name in originals.items():
        mod = mod_rows.get(item_id, {})
        lines.append(f"| {safe(name)} | {fmt(mod.get('direct'))} | {fmt(mod.get('indirect'))} | {fmt(mod.get('either'))} |")
    lines.extend(["", "## Deduplicated server inventory matches", "",
                  "| Server | Game endpoint | Country | Map | Status | Players | Capacity | 24h peak or reported peak | Rank | Password | Perspective | Originals | Repacks | First observed | Latest observed |",
                  "|---|---|---|---|---|---:|---:|---:|---:|---|---|---|---|---|---|"])
    for row in summary.get("servers", []):
        status = "Last known" if not row["matched_this_collection"] else (
            "Online" if row["online"] is True else "Offline" if row["online"] is False else "Listed, status unknown"
        )
        name = f"[{safe(row['name'] or row['key'])}]({row['source_url']})"
        fields = (row["key"], row.get("country"), row.get("map"), status, row.get("players"),
                  row.get("max_players"), row.get("peak_players"), row.get("rank"), row.get("password"),
                  row.get("perspective"), ", ".join(row["matched_original_ids"]), ", ".join(row["matched_repack_ids"]),
                  row["first_observed_at"], row["latest_observed_at"])
        lines.append(f"| {name} | " + " | ".join(map(fmt, fields)) + " |")
    lines.extend(["", "The [machine-readable report](servers_summary.json) contains complete visible inventories, "
                  "source observations and reporting coverage.", "", "## Growth and coverage", "",
                  "| Window | Direct | Indirect | Either | Both | Population | Capacity |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for key in ("previous", "24h", "7d", "30d", "all_time"):
        change = summary.get("growth", {}).get(key) or {}
        lines.append(f"| {key.replace('_', ' ').title()} | " +
                     " | ".join(f"{change[k]:+,}" if change.get(k) is not None else "—" for k in DISPLAY) + " |")
    lines.append("")
    for key, title in (("new_servers", "New servers"), ("returning_servers", "Returning servers"),
                       ("added_installations", "New installations"), ("removed_installations", "Confirmed removals")):
        if key in summary.get("changes", {}):
            lines.append(f"- **{title}** · {len(summary['changes'][key])}")
    lines.extend(["", "| Source | Status |", "|---|---|"])
    for source, item in sources.items():
        lines.append(f"| [{source}]({item['source_url']}) | {safe(item['status'].replace('_', ' '))} |")
    if summary and summary.get("provisional"):
        lines.extend(["", "## Provisional observations excluded from totals", ""])
        for item in summary["provisional"]:
            lines.append(f"- {safe(item.get('name'))} · {safe(item.get('source'))} · "
                         f"{safe(item.get('retrieved_at'))}")
    lines.extend(["", "<details>", "<summary>Look up the full tracked Workshop ID set</summary>", "",
                  "| Listing | Workshop ID | DayZMetrics | DayZ Beans |", "|---|---|---|---|"])
    for item_id, title in {**originals, **{key: row["title"] for key, row in packs.items()}}.items():
        urls = lookup_urls(item_id, title)
        links = " | ".join(f"[Filter]({url})" for url in urls.values())
        lines.append(f"| {safe(title)} | {item_id} | {links} |")
    lines.extend(["", "</details>", "", "## Publisher-reported associations", "",
                  "| Server or community | Endpoint | Pack ID |", "|---|---|---|"])
    for row in associations:
        lines.append(f"| {safe(row['name'])} | {safe(row['endpoint'])} | [{row['pack_id']}]({row['source_url']}) |")
    lines.extend(["", "## Repack investigation candidates", "",
                  "Co-occurrence and names are leads for WorkshopCrawler. Confirmation requires direct asset evidence.", ""])
    for row in summary.get("repack_candidates", []):
        lines.append(f"- [{safe(row['title'])}]({row['workshop_url']}) · {len(row['server_keys'])} observed server(s)")
    if not summary.get("repack_candidates"):
        lines.append("No candidate leads in the available inventories.")
    lines.append("")
    return "\n".join(lines)


def render_reports(folder, summary, history, sources, associations, when, originals, packs, combined_root=None):
    folder.mkdir(exist_ok=True)
    status = freshness(summary, when)
    metrics = summary.get("metrics", {})
    def totals(fields):
        return [(DISPLAY[k], metrics[k]) for k in fields if metrics.get(k) is not None]
    distribution = [(f"{key}: {name}", count) for key, label in (("Country", "countries"), ("Map", "maps"))
                    for name, count in sorted(metrics.get(label, {}).items(), key=lambda row: (-row[1], row[0]))[:8]]
    generated = dict(zip(SERVER_FILES, (
        markdown_report(summary, originals, packs, sources, associations, status),
        json_text({**summary, "status_at_render": status, "latest_attempt_sources": sources,
                   "publisher_associations": associations}),
        bar_chart("Direct and indirect adoption", totals(("direct", "indirect", "either", "both"))),
        growth_chart(history),
        bar_chart("Reported population and capacity", totals(("population", "capacity"))),
        bar_chart("Server distribution · countries and maps", distribution),
    )))
    for name, content in generated.items():
        (folder / name).write_text(content, encoding="utf-8", newline="\n")
    if combined_root:
        add_to_portfolio(combined_root, folder, portfolio_section(summary, when))
