"""Catch-up briefing: what is new in Mako's history since the last explicit review.

    workstation-intelligence catchup [--json] [--all] [--since 90m] [--from FILE]
    workstation-intelligence catchup --mark

Read-only. Viewing never dismisses a notification or touches Do Not Disturb. Only --mark writes, and it stores
a marker (daemon token, highest id seen, time) in $XDG_STATE_HOME/workstation-intelligence/reviewed.json, never text.

Mako's ListHistory has id, app-name, summary, body, urgency and category but no timestamp, so order comes from the
id and times are shown only for items that carry an optional numeric "timestamp" (seconds), as fixtures may.

--from FILE reads a list of Mako items, or {"owner": "...", "items": [...]}. A list has no daemon token.

JSON is one object:
  version   1
  since     {mode: marker|all|range, after_id, marked_at, window}  after_id/marked_at null when not applied
  total     notifications in scope
  groups[]  {key, app, kind, critical, count, example, last_id, last_time, resolved, unresolved, ids}
            critical groups first, then newest. last_time is epoch seconds or null. resolved/unresolved count
            failing subjects (Failures groups only, else null).
  pairs[]   {app, subject, failure_id, recovery_id}: a recovery with the same app and subject as a failure
  gaps[]    {kind, message, count}: history-start, missing-ids, marker-stale, no-timestamps, some-timestamps,
            unverifiable-range, no-daemon-token, bounded-history (always present: events may be missing)
  reviewed  {present, stale, reason, max_id, marked_at}
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
import time

from . import intelligence
from .intelligence import TYPES, compact, groups, kind, summarize, token

FAILURE, RECOVERY = TYPES[0][1], TYPES[1][1]
FILLER = {"a", "an", "the", "is", "are", "was", "has", "have", "been", "now", "again", "back", "after"}
clock = time.time


def state_file():
    return Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "workstation-intelligence" / "reviewed.json"


def load_marker():
    try:
        data = json.loads(state_file().read_text())
        owner, high, at = data["owner"], data["max_id"], data["marked_at"]
        if (owner is None or isinstance(owner, str)) and type(high) is int and type(at) in (int, float):
            return dict(owner=owner, max_id=high, marked_at=at)
    except (OSError, ValueError, KeyError, TypeError):
        pass


def save_marker(owner, items, now):
    marker = dict(version=1, owner=owner, max_id=max((i["id"] for i in items), default=0), marked_at=now)
    path = state_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as handle:
        json.dump(marker, handle)
    tmp.replace(path)
    return marker


def stamp(item):
    value = item.get("timestamp")
    ok = type(value) in (int, float) and math.isfinite(value) and value > 0
    return float(value) if ok else None


def role(item):
    """Failure or recovery by the title alone. A title with both, or neither, takes no part in pairing."""
    title = compact(item["summary"])
    bad, good = (re.search(p, title, re.I) for p in (FAILURE, RECOVERY))
    return "failure" if bad and not good else "recovery" if good and not bad else None


def identity(item):
    """Same app plus the title with failure, recovery and filler words removed. Empty means unidentifiable."""
    title = re.sub(f"{FAILURE}|{RECOVERY}", " ", compact(item["summary"]).lower(), flags=re.I)
    subject = " ".join(w for w in re.findall(r"\w+", title) if w not in FILLER)
    return (item["app-name"] or "Notification", subject) if subject else None


def pair(items):
    """Walk ids upward. A recovery closes the latest open failure of the same identity, else it stands alone."""
    openings, pairs = {}, []
    for item in sorted(items, key=lambda i: i["id"]):
        who = identity(item)
        if who and role(item) == "failure":
            openings[who] = item["id"]
        elif who and role(item) == "recovery" and who in openings:
            pairs.append(dict(app=who[0], subject=who[1], failure_id=openings.pop(who), recovery_id=item["id"]))
    return pairs, set(openings)


def holes(low, high, present):
    return sum(1 for n in range(low, high + 1) if n not in present)


def duration(text):
    found = re.fullmatch(r"(\d+)([mhd])", text)
    if not found or not int(found[1]):
        raise ValueError("Use a duration such as 30m, 2h or 1d")
    return int(found[1]) * {"m": 60, "h": 3600, "d": 86400}[found[2]]


def build(owner, items, marker=None, scores=None, mode="marker", window=None, now=None):
    present = {i["id"] for i in items}
    newest = max(present, default=None)
    reason = None
    if marker and mode == "marker":
        if marker["owner"] != owner:
            reason = "the notification daemon restarted since the last review"
        elif newest is not None and newest < marker["max_id"]:
            reason = "notification ids are lower than the marker, so history was reset"
    after = marker["max_id"] if marker and mode == "marker" and not reason else None
    scope = [i for i in items if after is None or i["id"] > after]
    gaps = []

    def gap(name, message, count=None):
        gaps.append(dict(kind=name, message=message, count=count))

    if reason:
        gap("marker-stale", f"The review marker is stale because {reason}. Showing all retained history.")
    if owner is None:
        gap("no-daemon-token", "This source has no daemon token, so a daemon restart cannot be detected.")
    if present:
        low = after + 1 if after is not None else 1
        first = min(present)
        if first > low:
            what = "since the last review" if after is not None else "at the start of history"
            gap("history-start", f"{first - low} notifications {what} (ids {low} to {first - 1}) are no longer "
                f"in Mako's history.", first - low)
        if lost := holes(first, newest, present):
            gap("missing-ids", f"{lost} ids between {first} and {newest} are absent: dismissed, expired or hidden.", lost)
    stamps = [stamp(i) for i in scope]
    missing = stamps.count(None)
    if scope and missing == len(scope):
        gap("no-timestamps", "Times are unavailable: Mako records none. Events are ordered by notification id.", missing)
    elif missing:
        gap("some-timestamps", f"{missing} of {len(scope)} notifications have no time.", missing)
    if window:
        if missing:
            gap("unverifiable-range", f"{missing} notifications without a time could not be checked against the "
                "time range and are included.", missing)
        scope = [i for i, t in zip(scope, stamps) if t is None or t >= (now or clock()) - window]
    gap("bounded-history", "Mako keeps a bounded history. Events not shown here may have happened.")

    pairs, still_open = pair(items)
    ids = {i["id"] for i in scope}
    pairs = [p for p in pairs if ids & {p["failure_id"], p["recovery_id"]}]
    result = []
    for (critical, app, category), entries in groups(scope):
        key = token(owner, critical, app, category)
        failing = {identity(i) for i in entries if role(i) == "failure"} - {None}
        last = entries[0]
        result.append(dict(
            key=key, app=compact(app), kind=category, critical=critical, count=len(entries),
            example=summarize(entries, (scores or {}).get(key)), last_id=last["id"], last_time=stamp(last),
            resolved=len([w for w in failing if w not in still_open]) if category == "Failures" else None,
            unresolved=len([w for w in failing if w in still_open]) if category == "Failures" else None,
            ids=[i["id"] for i in entries]))
    present_marker = bool(marker)
    return dict(
        version=1, since=dict(mode="range" if window else mode if mode == "all" else "marker", after_id=after,
                              marked_at=marker["marked_at"] if after is not None else None, window=window),
        total=len(scope), groups=result, pairs=pairs, gaps=gaps,
        reviewed=dict(present=present_marker, stale=bool(reason), reason=reason,
                      max_id=marker["max_id"] if marker else None, marked_at=marker["marked_at"] if marker else None))


def clock_text(value):
    return time.strftime("%H:%M", time.localtime(value))


def render(brief):
    groups_, since = brief["groups"], brief["since"]
    critical = sum(g["critical"] for g in groups_)
    when = (f"since the review at {clock_text(since['marked_at'])}" if since["marked_at"] else
            f"in the last {since['window'] // 60} minutes" if since["window"] else "in all retained history")
    lines = [f"Catch-up · {len(groups_)} groups · {brief['total']} notifications · {critical} critical · {when}"]
    if not groups_:
        lines.append("Nothing new.")
    for group in groups_:
        lines += ["", f"{'Critical · ' if group['critical'] else ''}{group['app']} · {group['kind']}  ×{group['count']}"
                  f" · last {clock_text(group['last_time']) + ' ' if group['last_time'] else ''}#{group['last_id']}",
                  f"  {group['example']}"]
        if group["resolved"] or group["unresolved"]:
            lines.append(f"  {group['resolved']} recovered, {group['unresolved']} still failing "
                         "(paired by app and subject)")
    lines += ["", "Limits"] + [f"  {g['message']}" for g in brief["gaps"]]
    return "\n".join(lines)


def entry(owner, items):
    """The Intelligence menu row, or None when nothing is new."""
    brief = build(owner, items, load_marker())
    if not brief["total"]:
        return None
    count, critical = len(brief["groups"]), sum(g["critical"] for g in brief["groups"])
    marked = brief["since"]["marked_at"]
    when = f"since {clock_text(marked)}" if marked else "in retained history"
    return dict(Text="Catch up", Icon="view-list-symbolic", SubMenu="catchup-groups",
                Subtext=f"{count} group{'s' * (count != 1)} {when}" + (f" · {critical} critical" if critical else ""))


def rows(owner, items, view, selected="", scores=None):
    brief = build(owner, items, load_marker())
    fresh = {i for g in brief["groups"] for i in g["ids"]}
    scope = [i for i in items if i["id"] in fresh]
    if view == "catchup-messages":
        return intelligence.rows(owner, scope, "alert-messages", selected)
    if not scope:
        marked = brief["since"]["marked_at"]
        return [dict(Text="Nothing new" + (f" since {clock_text(marked)}" if marked else ""),
                     Subtext="Originals stay in Mako", Icon="object-select-symbolic")]
    result = intelligence.rows(owner, scope, "alert-groups", scores=scores)
    for row in result:
        row["SubMenu"] = "catchup-messages"
    return result + [dict(Text="Mark as reviewed", Value="mark", Icon="object-select-symbolic",
                          Subtext=f"Hide these {len(scope)} from Catch up. Notifications and Do Not Disturb stay as they are")]


def load_fixture(path):
    data = json.loads(Path(path).read_text())
    owner, items = (data.get("owner"), data["items"]) if isinstance(data, dict) else (None, data)
    try:
        found = {}
        for i in items:
            found[i["id"]] = dict(i, **{k: (i.get(k) or "") for k in ("app-name", "summary", "body")},
                                  urgency=i.get("urgency", 1))
        assert all(type(n) is int for n in found) and (owner is None or isinstance(owner, str))
    except (KeyError, TypeError, AttributeError, AssertionError):
        raise ValueError("Not a list of Mako notifications with integer ids")
    return owner, list(found.values())


def run(argv):
    parser = argparse.ArgumentParser(prog="workstation-intelligence catchup", description="Briefing of recent notifications")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--all", action="store_true", help="ignore the reviewed marker")
    parser.add_argument("--since", metavar="30m|2h|1d", help="explicit time range, for items that carry a time")
    parser.add_argument("--from", dest="source", metavar="FILE", help="read exported Mako items instead of Mako")
    parser.add_argument("--mark", action="store_true", help="record everything now in history as reviewed")
    args = parser.parse_args(argv)
    try:
        window = duration(args.since) if args.since else None
        if args.source:
            owner, items = load_fixture(args.source)
        else:
            owner, items = intelligence.snapshot()
    except (OSError, ValueError) as error:
        raise SystemExit(f"Cannot read notifications: {error}")
    except Exception:
        # No PyGObject, no session bus or no Mako all mean the same to the reader.
        raise SystemExit("Notification source unavailable: Mako is not running or not reachable on the session bus")
    if args.mark:
        marker = save_marker(owner, items, clock())
        print(json.dumps(dict(marked=marker)) if args.json else
              f"Marked {len(items)} notifications as reviewed up to #{marker['max_id']}. Nothing was dismissed.")
        return
    scores = {} if args.source else intelligence.load_scores()
    brief = build(owner, items, load_marker(), scores, "all" if args.all else "marker", window)
    print(json.dumps(brief, ensure_ascii=False) if args.json else render(brief))
