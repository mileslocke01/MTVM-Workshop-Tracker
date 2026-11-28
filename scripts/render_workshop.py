"""Publish a verified Workshop report and compact, dark-mode SVG charts."""
import json
from datetime import datetime, timezone
from html import escape
from itertools import groupby
from math import ceil, floor
from pathlib import Path
from pathlib import Path

from collect_workshop import timestamp
from workshop_report_data import AFTER_UPDATE, LOCAL, MIN_VISITORS, build_report

WIDTH = 976
BG, PANEL, GRID, TEXT, MUTED, ACCENT = "#101721", "#192432", "#35465a", "#edf3f9", "#aebdcd", "#79bfff"
DARK_GREEN, GREEN, YELLOW, RED = "#24875a", "#81db9e", "#f4cf70", "#f37c86"
METRICS = (("subscribers", "Subscriptions"), ("visitors", "Item visitors"), ("favorites", "Favorites"))
SHORT_PERIODS = (("previous", "Previous collection"), ("24h", "Last 24 hours"), ("7d", "Last 7 days"),
                 ("30d", "Last 30 days"), ("all_time", "All-time"))


def local_date(value, include_seconds=False):
    when = timestamp(value).astimezone(LOCAL)
    date_fmt = "%b %d, %Y %I:%M:%S %p %Z" if include_seconds else "%b %d, %Y %I:%M %p %Z"
    return when.strftime(date_fmt)


def signed(value):
    return f"+{value:,}" if value > 0 else f"−{abs(value):,}" if value < 0 else "0"


def percent(value):
    return f"{value:.1f}%" if value is not None else "—"


def ratio_color(value):
    if value is None:
        return MUTED
    if value >= 40:
        return DARK_GREEN
    if value >= 30:
        return GREEN
    if value >= 25:
        return YELLOW
    return RED


def label(x, y, value, size=15, color=TEXT, anchor="start", bold=False):
    weight = " font-weight=\"700\"" if bold else ""
    return (f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" text-anchor="{anchor}"'
            f'{weight}>{escape(str(value))}</text>')


def rect(x, y, w, h, color, radius=0):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{color}" rx="{radius}"/>'


def svg(title, height, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{escape(title, quote=True)}" '
            f'width="{WIDTH}" height="{height}" viewBox="0 0 {WIDTH} {height}">'
            f'<title>{escape(title)}</title>{rect(0, 0, WIDTH, height, BG, 14)}'
            f'<g font-family="system-ui, Segoe UI, sans-serif">{"".join(body)}</g></svg>\n')


def overview(report):
    net = (report["changes"]["previous"] or {}).get("net", {})
    totals = report["totals"]
    cards = [(title, f"{totals[key]:,}",
              f"{signed(net[key])} vs previous" if key in net else "No previous snapshot",
              GREEN if net.get(key, 0) > 0 else RED if net.get(key, 0) < 0 else MUTED)
             for key, title in METRICS]
    cards += [("Conversion", percent(totals["conversion_pct"]), "Subscribers ÷ item visitors", MUTED),
              ("Tracked mods", report["count"], "Published DayZ items", MUTED)]
    body = []
    for index, (title, count, sub, color) in enumerate(cards):
        x = 18 + index * 190
        body.extend([rect(x, 18, 180, 116, PANEL, 10), label(x + 14, 43, title, 14, MUTED, bold=True),
                     label(x + 14, 83, count, 33, bold=True), label(x + 14, 110, sub, 12, color)])
    return svg("Workshop overview and net changes", 152, body)


def conversion(report):
    rows = report["rows"]
    upper = max(100, ceil(max((row["conversion_pct"] or 0 for row in rows), default=0) / 25) * 25)
    body = [label(26, 33, "Conversion by mod", 22, bold=True)]
    legend = [(DARK_GREEN, "≥ 40%"), (GREEN, "30–39.9%"), (YELLOW, "25–29.9%"), (RED, "< 25%")]
    for index, (color, title) in enumerate(legend):
        x = 28 + index * 128
        body.extend([rect(x, 55, 11, 11, color, 2), label(x + 17, 65, title, 12, MUTED)])
    for index, row in enumerate(rows):
        y = 94 + index * 31
        value = row["conversion_pct"]
        color = ratio_color(value)
        body.extend([label(27, y + 14, row["name"], 15), rect(282, y, 525, 17, PANEL, 4)])
        if value:
            body.append(rect(282, y, round(525 * value / upper, 2), 17, color, 4))
        body.append(label(824, y + 14, percent(value), 15, bold=True))
        if row["visitors"] < MIN_VISITORS:
            body.append(label(894, y + 14, f'{row["visitors"]} views', 11, MUTED))
    return svg("Subscriber-to-visitor ratios for every tracked mod", len(rows) * 31 + 114, body)


def milestone_chart(report):
    goals = report["milestones"]
    entries = [(f'{goals["leader"]} · First mod to 100', goals["individual"])]
    entries.extend((f'Portfolio · {goal["target"]:,} subscriptions', goal) for goal in goals["portfolio"])
    body = [label(26, 34, "Milestones", 22, bold=True)]
    for index, (title, goal) in enumerate(entries):
        y = 50 + index * 88
        reached = goal["first_observed_at"]
        description = f'First observed {local_date(reached)}' if reached else f'{goal["remaining"]:,} to go'
        body.extend([
            rect(18, y, 940, 76, PANEL, 9), label(32, y + 23, title, 15, bold=True),
            label(940, y + 23, f'{goal["current"]:,} / {goal["target"]:,} · {percent(goal["percent"])}',
                  15, anchor="end", bold=True),
            rect(32, y + 34, 908, 10, GRID, 4),
            rect(32, y + 34, round(908 * min(goal["percent"], 100) / 100, 2), 10,
                 GREEN if reached else ACCENT, 4),
            label(32, y + 64, description, 12, MUTED),
        ])
    return svg("Portfolio and individual subscriber milestone progress", 414, body)


def line_chart(frames, name, metric, x, y, width, height, item_id=None):
    body = [rect(x, y, width, height, PANEL, 9), label(x + 14, y + 27, name, 15, bold=True)]
    points = [(frame.when, frame.totals[metric] if item_id is None else
               frame.items.get(item_id, {}).get(metric)) for frame in frames]
    values = [value for _, value in points if value is not None]
    if not values:
        return body + [label(x + 14, y + 66, "No verified observations", 13, MUTED)]
    body.append(label(x + width - 14, y + 27, f"{values[-1]:,}", 17, anchor="end", bold=True))
    start, end = frames[0].when, frames[-1].when
    elapsed = max((end - start).total_seconds(), 1)
    spread = max(2, max(values) - min(values))
    step = max(1, ceil(spread / 3))
    low = max(0, floor((min(values) - step / 2) / step) * step)
    high = ceil((max(values) + step / 2) / step) * step
    plot_x, plot_y = x + 51, y + 40
    plot_w, plot_h = width - 67, height - 65
    for tick in dict.fromkeys((low, (low + high) // 2, high)):
        line_y = round(plot_y + plot_h - (tick - low) * plot_h / (high - low), 1)
        body.extend([rect(plot_x, line_y, plot_w, 1, GRID),
                     label(plot_x - 7, line_y + 4, f"{tick:,}", 10, MUTED, "end")])
    # When a pixel contains several observations, preserve its first, last and both extrema.
    for missing, segment in groupby(points, lambda point: point[1] is None):
        if missing:
            continue
        coordinates = [(round(plot_x + (when - start).total_seconds() * plot_w / elapsed),
                        round(plot_y + plot_h - (value - low) * plot_h / (high - low), 1))
                       for when, value in segment]
        compact = []
        for _, group in groupby(coordinates, key=lambda point: point[0]):
            pixel = list(group)
            indices = {0, len(pixel) - 1, min(range(len(pixel)), key=lambda i: pixel[i][1]),
                       max(range(len(pixel)), key=lambda i: pixel[i][1])}
            compact.extend(pixel[i] for i in sorted(indices))
        path = " ".join(f"{px},{py}" for px, py in compact)
        if len(compact) == 1:
            px, py = compact[0]
            body.append(f'<circle cx="{px}" cy="{py}" r="2.8" fill="{ACCENT}"/>')
        else:
            body.append(f'<polyline points="{path}" fill="none" stroke="{ACCENT}" stroke-width="2.4"/>')
    start_text = start.astimezone(LOCAL).strftime("%b %d %H:%M")
    end_text = end.astimezone(LOCAL).strftime("%b %d %H:%M")
    body.extend([label(plot_x, y + height - 8, start_text, 10, MUTED),
                 label(plot_x + plot_w, y + height - 8, end_text, 10, MUTED, "end")])
    return body


def history_chart(frames, report):
    count = len(report["rows"])
    body = [label(24, 31, "Portfolio history", 22, bold=True)]
    for index, (metric, title) in enumerate(METRICS):
        body.extend(line_chart(frames, title, metric, 18 + 316 * index, 48, 308, 168))
    body.extend([label(24, 251, "Individual subscriber history", 22, bold=True),
                 label(950, 251, "Each mod uses its own scale · Newfoundland local time", 12, MUTED, "end")])
    for index, row in enumerate(report["rows"]):
        body.extend(line_chart(frames, row["name"], "subscribers", 18 + 316 * (index % 3),
                               266 + 143 * (index // 3), 308, 134, row["id"]))
    return svg("Historical portfolio totals and individual subscriber trends", 271 + 143 * ceil(count / 3), body)


def markdown_clean(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "&#124;").replace("\n", " ")


def count_cell(value, delta=None):
    return f"{value:,} ({signed(delta)})" if delta else f"{value:,}"


def triplet(values, sign=False):
    if values is None:
        return "—"
    return " / ".join(signed(values[key]) if sign else f"{values[key]:,}" for key, _ in METRICS)


def markdown_report(report):
    previous = report["changes"]["previous"]
    net = previous["net"] if previous else {}
    totals = report["totals"]
    freshness = "This report is stale. " if datetime.now(timezone.utc) > timestamp(report["fresh_until"]) else ""
    lines = [
        "# MTVM Workshop Growth", "",
        f'**Collected {local_date(report["collected_at"], True)}** · {report["source"]}', "",
        f'{freshness}Treat this snapshot as stale after {local_date(report["fresh_until"], True)}.',
        "", "![Subscription, visitor, favorite, conversion and tracked mod cards](overview.svg)", "",
        "## Full statistics", "",
        f'Changes are compared with {local_date(previous["reference_at"], True)}.' if previous else "No previous verified snapshot is available.",
        "", "| Mod | Visitors | Subscribers | Favorites | Conversion |",
        "|---|---:|---:|---:|---:|",
    ]
    for row in report["rows"]:
        delta = row["delta"] or {}
        marked = " · new" if row["newly_tracked"] else ""
        lines.append(f'| [{markdown_clean(row["name"])}](https://steamcommunity.com/sharedfiles/filedetails/?id={row["id"]}){marked} '
                     f'| {count_cell(row["visitors"], delta.get("visitors"))} '
                     f'| {count_cell(row["subscribers"], delta.get("subscribers"))} '
                     f'| {count_cell(row["favorites"], delta.get("favorites"))} | {percent(row["conversion_pct"])} |')
    lines.extend([
        f'| **Combined · {report["count"]} mods** | **{count_cell(totals["visitors"], net.get("visitors"))}** '
        f'| **{count_cell(totals["subscribers"], net.get("subscribers"))}** '
        f'| **{count_cell(totals["favorites"], net.get("favorites"))}** | **{percent(totals["conversion_pct"])}** |',
        "", "Portfolio counts sum Workshop items. The same person can contribute to several items.",
        "", "## Conversion", "",
        "Current subscriptions divided by cumulative unique item visitors. This ratio does not measure cohort conversion.",
        "", "![Horizontal ratio chart using the same order as the table](conversion.svg)",
        "", "## Historical growth", "", "![Combined subscriptions, visitors, favorites and individual subscriber history](growth.svg)",
        "", "Growth is shown as subscriptions / visitors / favorites. The all-time comparison starts at the first verified snapshot.",
        "", "| Window | Reference in Newfoundland | Net growth | Existing mods | Opening counts from new mods | Later growth of new mods |",
        "|---|---|---|---|---|---|",
    ])
    for key, title in SHORT_PERIODS:
        change = report["changes"][key]
        if not change:
            lines.append(f"| {title} | Insufficient history | — | — | — | — |")
        else:
            lines.append(f'| {title} | {local_date(change["reference_at"])} | {triplet(change["net"], True)} '
                         f'| {triplet(change["same_mods"], True)} | {triplet(change["added_first_counts"], True)} '
                         f'| {triplet(change["added_later_growth"], True)} |')
    lines.extend([
        "", "<details>", "<summary>Individual comparisons by window</summary>", "",
        "Cells show subscriber / visitor / favorite changes. New means the item started tracking during that window.",
        "", "| Mod | Previous | 24h | 7d | 30d | All-time |", "|---|---|---|---|---|---|",
    ])
    for row in report["rows"]:
        values = []
        for key, _ in SHORT_PERIODS:
            change = report["changes"][key]
            item_id = row["id"]
            if change and item_id in change["added_ids"]:
                values.append("New")
            else:
                values.append(triplet(change["per_mod"].get(item_id) if change else None, True))
        lines.append(f'| {markdown_clean(row["name"])} | {" | ".join(values)} |')
    lines.extend(["", "</details>"])
    lines.extend(["", "## Milestones", "", "![Progress bars for the four subscriber milestones](milestones.svg)", ""])
    goals = report["milestones"]
    target = goals["next_portfolio_target"]
    lines.append(f'Closest to 100 now is **{markdown_clean(goals["leader"])}** at **{goals["individual"]["current"]:,}**.')
    if goals["individual"]["first_mods"]:
        lines.append("First mod(s) observed at 100 " + ", ".join(map(markdown_clean, goals["individual"]["first_mods"])) + ".")
    if target:
        lines.append(f"Next portfolio target is **{target:,}**.")
    lines.extend(["", "## Performance highlights", ""])
    highlights = report["highlights"]
    highlights_labels = {
        "subscriber_gains": "Biggest subscriber gains", "visitor_gains": "Biggest visitor gains",
        "subscriber_losses": "Subscriber losses", "peaks": "New all-time subscriber peaks",
        "top_ratios": "Highest ratios on 30+ visitors", "low_ratios": "Below 25% on 30+ visitors",
        "small_samples": "Small samples",
    }
    for key, title in highlights_labels.items():
        entries = []
        for name, amount in highlights[key]:
            value = percent(amount) if key.endswith("ratios") else f"{amount:,} visitors" if key == "small_samples" else f"{amount:,}" if key == "peaks" else signed(amount)
            entries.append(f"{markdown_clean(name)} {value}")
        lines.append(f"- **{title}** · " + (", ".join(entries) if entries else "None in the latest collection") + ".")
    overall = report["changes"]["all_time"]
    if overall:
        lines.append(f'- **Portfolio trend** · {triplet(overall["net"], True)} since the first verified snapshot '
                     '(subscriptions / visitors / favorites).')
    lines.extend(["", "## Release and update timeline", "",
                  "| Mod | Event | Newfoundland date and time | Evidence |",
                  "|---|---|---|---|"])
    for event in report["events"]:
        at = local_date(event["at"]) if event["at"] else "Unverified"
        lines.append(f'| {markdown_clean(event["name"])} | {event["type"]} · {markdown_clean(event["label"])} '
                     f'| {at} | {event["timing"]} |')
    lines.extend(["", "Post-update values are changes in subscriptions / visitors / favorites from the last verified baseline. "
                  "Timing uses a confirmed Steam timestamp or the labeled first observation. A dash marks unavailable data.",
                  "", "| Mod and update | Pre-update snapshot | Since baseline | 24h | 48h | 72h | 7d | 30d |",
                  "|---|---|---|---|---|---|---|---|"])
    for event in report["events"]:
        if event["type"] == "Release":
            continue
        baseline = local_date(event["previous_at"], True) if event["baseline"] else "Unavailable"
        windows = [triplet((event["windows"][key] or {}).get("delta"), True) for key in AFTER_UPDATE]
        lines.append(f'| {markdown_clean(event["name"])} · {markdown_clean(event["label"])} | {baseline} '
                     f'| {triplet(event["latest_delta"], True)} | {" | ".join(windows)} |')
    lines.extend(["", "[Latest source snapshot](../data/latest.json) · [Verified history](../data/history.jsonl) · [Original baseline](../data/baseline.json)", ""])
    return "\n".join(lines)


def main():
    root = Path(__file__).resolve().parents[1]
    frames, _, report = build_report(root / "data")
    files = {
        "latest.md": markdown_report(report),
        "summary.json": json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        "overview.svg": overview(report),
        "conversion.svg": conversion(report),
        "milestones.svg": milestone_chart(report),
        "growth.svg": history_chart(frames, report),
    }
    target = root / "reports"
    target.mkdir(exist_ok=True)
    for name, content in files.items():
        (target / name).write_text(content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
