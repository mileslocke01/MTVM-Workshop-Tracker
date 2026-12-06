"""Publish a verified Workshop report and compact, dark-mode SVG charts."""
import json
from datetime import date, datetime, timezone
from html import escape
from itertools import groupby
from math import ceil, floor
from pathlib import Path

if __package__:
    from .collect_workshop import timestamp
    from .workshop_report_data import checkpoint_text, AFTER_UPDATE, LOCAL, MIN_VISITORS, build_report
else:
    from collect_workshop import timestamp
    from workshop_report_data import checkpoint_text, AFTER_UPDATE, LOCAL, MIN_VISITORS, build_report

WIDTH = 976
BG, PANEL, GRID, TEXT, MUTED, ACCENT = "#101721", "#192432", "#35465a", "#edf3f9", "#aebdcd", "#79bfff"
DARK_GREEN, GREEN, BLUE, YELLOW, RED = "#24875a", "#81db9e", "#4da6ff", "#f4cf70", "#f37c86"
METRICS = (("subscribers", "Subscriptions"), ("visitors", "Item visitors"), ("favorites", "Favorites"))
SHORT_PERIODS = (("previous", "Previous collection"), ("24h", "Last 24 hours"), ("7d", "Last 7 days"),
                 ("30d", "Last 30 days"), ("all_time", "Since first tracker snapshot"))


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
        return BLUE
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
    legend = [(DARK_GREEN, "Green ≥ 40%"), (BLUE, "Blue 30–39.9%"), (YELLOW, "Yellow 25–29.9%"), (RED, "Red < 25%")]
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
        description = f'{goal["remaining"]:,} to go'
        if reached:
            description += f" · First observed {local_date(reached)}"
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


def reported_date(observation, short=False):
    day = date.fromisoformat(observation["date"])
    clock = observation.get("time")
    period = (datetime.strptime(clock, "%H:%M").strftime("%I:%M %p").lstrip("0")
              if clock else observation["period"])
    return f'{day.strftime("%b %d" if short else "%b %d, %Y")} {period}'


def chart_points(frames, reported, metric, item_id):
    verified_values = [frame.totals[metric] if item_id is None else
                       frame.items.get(item_id, {}).get(metric) for frame in frames]
    if reported:
        old_values = [row["totals"][metric] if item_id is None else
                      row.get("subscribers_by_id", {}).get(item_id) for row in reported]
        # Observation order keeps day-part-only snapshots off an exact time axis.
        final_index = len(old_values) + len(verified_values) - 1
        return [(index / final_index, value, index < len(old_values))
                for index, value in enumerate(old_values + verified_values)]
    first = frames[0].when
    elapsed = max((frames[-1].when - first).total_seconds(), 1)
    return [((frame.when - first).total_seconds() / elapsed, value, False)
            for frame, value in zip(frames, verified_values)]


def line_chart(frames, reported, name, metric, x, y, width, height, item_id=None):
    body = [rect(x, y, width, height, PANEL, 9), label(x + 14, y + 27, name, 15, bold=True)]
    points = chart_points(frames, reported, metric, item_id)
    values = [value for _, value, _ in points if value is not None]
    if not values:
        return body + [label(x + 14, y + 66, "No observations", 13, MUTED)]
    body.append(label(x + width - 14, y + 27, f"{values[-1]:,}", 17, anchor="end", bold=True))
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
    # Break the line at gaps and whenever the source changes.
    for (is_reported, missing), segment in groupby(points, lambda point: (point[2], point[1] is None)):
        if missing:
            continue
        coordinates = [(round(plot_x + position * plot_w),
                        round(plot_y + plot_h - (value - low) * plot_h / (high - low), 1))
                       for position, value, _ in segment]
        compact = []
        # Keep the extrema when several observations fall on one pixel.
        for _, group in groupby(coordinates, key=lambda point: point[0]):
            pixel = list(group)
            indices = {0, len(pixel) - 1, min(range(len(pixel)), key=lambda i: pixel[i][1]),
                       max(range(len(pixel)), key=lambda i: pixel[i][1])}
            compact.extend(pixel[i] for i in sorted(indices))
        color = YELLOW if is_reported else ACCENT
        if len(compact) == 1:
            px, py = compact[0]
            body.append(f'<circle cx="{px}" cy="{py}" r="2.8" fill="{color}"/>')
        else:
            path = " ".join(f"{px},{py}" for px, py in compact)
            dash = ' stroke-dasharray="5 4"' if is_reported else ""
            body.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2.4"{dash}/>')
    start_text = (reported_date(reported[0], short=True) if reported else
                  frames[0].when.astimezone(LOCAL).strftime("%b %d %H:%M"))
    end_text = frames[-1].when.astimezone(LOCAL).strftime("%b %d %H:%M")
    body.extend([label(plot_x, y + height - 8, start_text, 10, MUTED),
                 label(plot_x + plot_w, y + height - 8, end_text, 10, MUTED, "end")])
    return body


def history_chart(frames, report):
    count = len(report["rows"])
    reported = (report.get("reported_history") or {}).get("observations", [])
    body = [label(24, 31, "Portfolio history", 22, bold=True)]
    if reported:
        body.extend([label(590, 31, "User-reported", 13, YELLOW),
                     label(737, 31, "Workshop tracker", 13, ACCENT)])
    for index, (metric, title) in enumerate(METRICS):
        body.extend(line_chart(frames, reported, title, metric, 18 + 316 * index, 48, 308, 168))
    axis = "Observation order" if reported else "Newfoundland local time"
    body.extend([label(24, 251, "Individual subscriber history", 22, bold=True),
                 label(950, 251, f"Each mod uses its own scale · {axis}", 12, MUTED, "end")])
    for index, row in enumerate(report["rows"]):
        body.extend(line_chart(frames, reported, row["name"], "subscribers", 18 + 316 * (index % 3),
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


def signed_decimal(value, unit="%"):
    return f"{value:+.1f}{unit}".replace("-", "−") if value is not None else "—"


def reported_growth_section(report):
    history = report.get("reported_history") or {}
    comparison = history.get("comparison")
    if not comparison:
        return []
    reference = comparison["reference"]
    totals = report["totals"]
    reference_label = reported_date(reference)
    lines = [
        "", f"### Growth since {reference_label}", "",
        f"Baseline supplied by the author. The latest column uses the {local_date(report['collected_at'], True)} tracker snapshot.",
        "", "| Metric | Reported baseline | Latest | Net change | Growth |",
        "|---|---:|---:|---:|---:|",
    ]
    for key, title in METRICS:
        lines.append(f'| {title} | {reference["totals"][key]:,} | {totals[key]:,} '
                     f'| {signed(comparison["net"][key])} | {signed_decimal(comparison["percent_change"][key])} |')
    lines.extend([
        f'| Published mods | {reference["mods"]} | {report["count"]} | {signed(comparison["mod_count_change"])} '
        f'| {signed_decimal(comparison["mod_count_percent_change"])} |',
        f'| Conversion | {percent(comparison["baseline_conversion_pct"])} | {percent(totals["conversion_pct"])} '
        f'| {signed_decimal(comparison["conversion_change_pp"], " pp")} | — |',
    ])
    split = comparison["subscriber_growth"]
    if split:
        net = comparison["net"]["subscribers"]
        existing, new = split["existing_mods"], split["new_releases"]
        existing_share = f" ({percent(existing / net * 100)})" if net > 0 and min(existing, new) >= 0 else ""
        new_share = f" ({percent(new / net * 100)})" if existing_share else ""
        lines.extend(["", f"Subscriber growth came from **{signed(existing)} on existing mods{existing_share}** "
                      f"and **{signed(new)} on new releases{new_share}**."])
    lines.extend([
        "", "<details>", "<summary>Reported observations and individual subscriber growth</summary>", "",
        "| Reported observation (Newfoundland) | Mods | Subscriptions | Visitors | Favorites |",
        "|---|---:|---:|---:|---:|",
    ])
    for observation in history["observations"]:
        counts = observation["totals"]
        lines.append(f'| {reported_date(observation)} | {observation["mods"]} | {counts["subscribers"]:,} '
                     f'| {counts["visitors"]:,} | {counts["favorites"]:,} |')
    lines.extend(["", f"| Mod | {reference_label} | Latest subscribers | Change |", "|---|---:|---:|---:|"])
    for row in report["rows"]:
        result = comparison["per_mod_subscribers"].get(row["id"])
        baseline = "—" if result is None else "Unreleased" if result["baseline"] is None else result["baseline"]
        delta = signed(result["net"]) if result is not None else "—"
        lines.append(f'| {markdown_clean(row["name"])} | {baseline} | {row["subscribers"]:,} | {delta} |')
    lines.extend(["", "</details>"])
    return lines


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
        "",
        *(["Gold marks user-reported observations. Blue marks tracker snapshots. The chart uses observation order.",
           ""] if (report.get("reported_history") or {}).get("observations") else []),
        "Growth is shown as subscriptions / visitors / favorites. These comparisons use tracker snapshots.",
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
        "", "| Mod | Previous | 24h | 7d | 30d | Since first tracker snapshot |", "|---|---|---|---|---|---|",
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
    lines.extend(reported_growth_section(report))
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
    timeline = []
    for event in report["events"]:
        at = local_date(event["at"]) if event["at"] else "Unverified"
        day = timestamp(event["at"] or event["previous_at"]).astimezone(LOCAL).date()
        timeline.append((day, f'| {markdown_clean(event["name"])} | {event["type"]} · {markdown_clean(event["label"])} '
                         f'| {at} | {event["timing"]} |'))
    for event in (report.get("reported_history") or {}).get("events", []):
        day = date.fromisoformat(event["date"])
        timeline.append((day, f'| Portfolio | {markdown_clean(event["label"])} '
                         f'| {day:%b %d, %Y} | User-reported date |'))
    lines.extend(row for _, row in sorted(timeline, key=lambda entry: entry[0], reverse=True))
    lines.extend(["", "Post-update values are changes in subscriptions / visitors / favorites from the last verified baseline. "
                  "Timing uses a confirmed Steam timestamp or the labeled first observation. A dash marks unavailable data.",
                  "", "| Mod and update | Pre-update snapshot | Since baseline | 24h | 48h | 72h | 7d | 30d |",
                  "|---|---|---|---|---|---|---|---|"])
    for event in report["events"]:
        if event["type"] == "Release":
            continue
        baseline = local_date(event["previous_at"], True) if event["baseline"] else "Unavailable"
        windows = [checkpoint_text(point, triplet((point or {}).get("delta"), True))
                   for point in event["windows"].values()]
        lines.append(f'| {markdown_clean(event["name"])} · {markdown_clean(event["label"])} | {baseline} '
                     f'| {triplet(event["latest_delta"], True)} | {" | ".join(windows)} |')
    sources = "[Latest source snapshot](../data/latest.json) · [Verified history](../data/history.jsonl) · [Original baseline](../data/baseline.json)"
    if report.get("reported_history"):
        sources += " · [User-reported history](../data/reported_history.json)"
    lines.extend(["", sources, ""])
    return "\n".join(lines)


def render_reports(data, target):
    frames, _, report = build_report(data)
    files = {
        "growth_details.md": markdown_report(report),
        "latest.md": markdown_report(report),
        "summary.json": json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        "overview.svg": overview(report),
        "conversion.svg": conversion(report),
        "milestones.svg": milestone_chart(report),
        "growth.svg": history_chart(frames, report),
    }
    target.mkdir(exist_ok=True)
    for name, content in files.items():
        (target / name).write_text(content, encoding="utf-8", newline="\n")


def main():
    root = Path(__file__).resolve().parents[1]
    render_reports(root / "data", root / "reports")


if __name__ == "__main__":
    main()
