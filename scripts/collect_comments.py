"""Read only the public Workshop thread. Never infer deletion from missing rows."""
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from .collect_workshop import CREATOR, utc_stamp, valid_id
from .public_workshop import STEAM, main, safe

RULES = (
    ("repack request", r"\bre-?pack|permission to (?:use|include)"),
    ("compatibility question", r"compatib|conflict|work with"),
    ("bug report", r"\bbug\b|crash|broken|doesn.t work|error|not working"),
    ("suggestion", r"could you|please add|suggest|would love|should add"),
    ("feedback", r"thank|great|awesome|love|nice|cool"),
)


class Thread(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.rows = {}
        self.depth = 0
        self.current = None
        self.field = None
        self.hidden = False
        self.feed(body)
        self.close()
        if self.current is not None:
            raise ValueError("Truncated comment thread")
        if not self.rows and not re.search(r"commentthread_count[^>]*>\s*0\s*<|\b0\s+Comments\b", body, re.I):
            raise ValueError("No verified public thread")

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        classes = (attrs.get("class") or "").split()
        if tag in ("script", "style"):
            self.hidden = True
        if tag == "div":
            self.depth += 1
        if "commentthread_comment" in classes:
            cid = (attrs.get("id") or "").removeprefix("comment_")
            if not valid_id(cid) or self.current is not None:
                raise ValueError("Invalid public comment identifier")
            self.base = self.depth
            self.current = {"comment_id": cid, "author": "", "text": "", "developer": False,
                            "reply_to": attrs.get("data-parentcommentid"), "edited": False}
        row = self.current
        if row is None:
            return
        if "commentthread_comment_text" in classes:
            self.field = ("text", tag, self.depth)
        if "commentthread_author_link" in classes or "commentthread_comment_author_link" in classes:
            self.field = ("author", tag, self.depth)
        if tag == "a" and ((self.field and self.field[0] == "author") or "commentthread_author_avatar" in classes):
            href = (attrs.get("href") or "").rstrip("/")
            row["developer"] |= href == f"{STEAM}/profiles/{CREATOR}" or (
                attrs.get("data-miniprofile") == str(int(CREATOR) - 76561197960265728))
        if "commentthread_comment_timestamp" in classes and attrs.get("data-timestamp"):
            row["published_at"] = utc_stamp(datetime.fromtimestamp(int(attrs["data-timestamp"]), timezone.utc))
        if "commentthread_edited" in classes or "commentthread_comment_edited" in classes:
            row["edited"] = True
        if tag == "br":
            self.handle_data("\n")

    def handle_data(self, value):
        if self.current and self.field and not self.hidden:
            self.current[self.field[0]] += value

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        if self.field and self.field[1:] == (tag, self.depth):
            self.field = None
        if tag == "div":
            if self.current and self.depth == self.base:
                row = self.current
                row["text"] = row["text"].strip()
                row["author"] = row["author"].strip()
                if not row["author"] or not row["text"] or not row.get("published_at"):
                    raise ValueError("Incomplete comment markup")
                self.rows[row["comment_id"]] = row
                self.current = None
                self.field = None
            self.depth -= 1


def update_thread(registry, key, rows, received, url):
    comments = registry.setdefault("threads", {})
    initial = key not in comments
    known = comments.setdefault(key, {})
    last = max((r["published_at"] for r in known.values()), default=None)
    changes = []
    for cid, row in rows.items():
        previous = known.get(cid)
        edited = previous and previous["text"] != row["text"]
        kind = next((label for label, pattern in RULES if re.search(pattern, row["text"], re.I)), "other")
        known[cid] = {**row, "workshop_id": key, "source_url": url, "classification": kind,
                      "first_observed": previous["first_observed"] if previous else received,
                      "last_observed": received,
                      "edited": bool(edited or row["edited"] or previous and previous["edited"])}
        if edited or (not previous and not initial and (not last or row["published_at"] >= last)):
            changes.append(("edited" if edited else "new", cid))
    replies = {r["reply_to"] for r in known.values() if r["developer"] and r["reply_to"]}
    for cid, row in known.items():
        row["developer_reply"] = row["developer"] and row["reply_to"] in known
        row["possible_unanswered"] = not row["developer"] and "?" in row["text"] and cid not in replies
    return [{"change": change, **known[cid]} for change, cid in changes]


def scan(root, pages, items, registry, errors):
    coverage, changes, comments = [], [], []
    for key in items:
        url = f"{STEAM}/sharedfiles/filedetails/?id={key}&l=english"
        try:
            body, received, final = pages.get(url)
            if parse_qs(urlsplit(final).query).get("id") != [key]:
                raise ValueError("Item redirect")
            thread = Thread(body)
        except (OSError, ValueError, OverflowError) as error:
            errors.append(f"{key}: {error}")
            continue
        changes.extend(update_thread(registry, key, thread.rows, received, url))
        comments.extend(registry["threads"][key][cid] for cid in thread.rows)
        coverage.append({"id": key, "source_url": url, "retrieved_at": received,
                         "scope": "visible item page", "visible": len(thread.rows)})
    return {"coverage": coverage, "comments": comments, "changes": changes}


def render(folder, snapshot, registry):
    lines = ["# Public Workshop comments", "", snapshot["collected_at"], "",
             "Visible public comments only. Categories and possible unanswered questions are advisory.",
             "Developer replies require a verified creator identifier and an explicit parent comment.", "",
             f"**{len(snapshot['changes'])} new or edited comments**", ""]
    for key, thread in registry["threads"].items():
        title = snapshot["items"].get(key, {}).get("title", key)
        lines.extend([f"## {safe(title)}", ""])
        for row in sorted(thread.values(), key=lambda r: r["published_at"], reverse=True):
            status = [row["classification"]]
            for flag in ("edited", "developer", "developer_reply", "possible_unanswered"):
                if row[flag]:
                    status.append(flag.replace("_", " "))
            lines.extend([f"- [{row['published_at']}]({row['source_url']}) · {safe(row['author'])} · {', '.join(status)}",
                          f"  > {safe(row['text'])}", ""])
    lines.extend("- " + safe(e) for e in snapshot["errors"])
    (folder / "comments.md").write_text("\n".join(lines) + "\n", encoding="utf8")


if __name__ == "__main__":
    main("comments", scan, render)
