"""Read-only, local notification digests for Walker and Elephant."""
from collections import Counter, defaultdict
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from textwrap import shorten

# Order matters. Keep an error or recovery visible even among routine events.
TYPES = [
    ("Failures", r"\b(fail(?:ed|ure|ing|ures)?|errors?|crash(?:ed)?|fatal|unreachable|offline|timed out|denied)\b"),
    ("Recoveries", r"\b(resolved|restored|recovered|back online)\b"),
    ("Warnings", r"\b(warning|degraded|low battery|expir(?:ing|es)|almost full)\b"),
    ("Reminders", r"\b(reminder|appointment|meeting|calendar|alarm)\b"),
    ("Mentions", r"\b(mentioned|mention|tagged)\b"),
    ("Replies", r"\b(replied|reply|commented|responded)\b"),
    ("Messages", r"\b(messages?|chat|direct message|new mail)\b"),
    ("Downloads", r"\b(download(?:ed|s|ing)?)\b"),
    ("Completions", r"\b(finished|done|complete[d]?|succeeded|successful|ready)\b"),
    ("Updates", r"\b(updates?|upgrades?)\b"),
]


def compact(value):
    return " ".join(html.unescape(re.sub(r"</?(?:b|i|u|a|img|span)\b[^>]*>", "", value or "")).split())


def kind(item):
    category = item.get("category") or ""
    title = compact(item["summary"])
    for field in (title, category.replace(".", " "), compact(item["body"])[:160]):
        for name, pattern in TYPES:
            if re.search(pattern, field, re.I):
                return name
    return category or "Activity"


def token(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def clip(value, width):
    result = shorten(value, width=width, placeholder="…")
    return value[:width-1] + "…" if result == "…" else result


def excerpt(item):
    title, body = map(compact, (item["summary"], item["body"]))
    # Include a short action or outcome when the first sentence is boilerplate.
    sentences = re.split(r"(?<=[.!?])\s+", body)
    relevant = next((s for s in sentences if re.search(
        r"\b(failed|action required|due|blocked|resolved|deadline|please|expires)\b", s, re.I)), sentences[0])
    return " — ".join(dict.fromkeys(filter(None, [title, relevant]))) or "Untitled notification"


def summarize(items, preferred=None):
    snippets = Counter(excerpt(i) for i in items)
    latest = next(iter(snippets))
    if len(snippets) == 1:
        return clip(latest, 135) + (f" · repeated {len(items)} times" if len(items) > 1 else "")
    # Pick the most frequent distinct example alongside the latest one.
    second = max((s for s in snippets if s != latest), key=lambda s: (token(s) == preferred, snippets[s]))
    others = len(snippets) - 2
    return "  /  ".join(clip(s, 62) for s in (latest, second)) + (f"  +{others} more" if others else "")


def groups(items):
    buckets = defaultdict(list)
    for item in sorted(items, key=lambda i: i["id"], reverse=True):
        app = item["app-name"] or "Notification"
        buckets[(item["urgency"] == 2, app, kind(item))].append(item)
    return sorted(buckets.items(), key=lambda p: (not p[0][0], -p[1][0]["id"]))


def rows(owner, items, view, selected="", scores=None):
    grouped = groups(items)
    if view == "intelligence":
        count = sum(i["urgency"] == 2 for i in items)
        sources = Counter(i["app-name"] or "Notification" for i in items)
        top = " · ".join(f"{k} ×{v}" for k, v in sources.most_common(3))
        return [dict(Text=f"Alert digest · {len(items)} alerts in {len(grouped)} groups",
                     Subtext=(f"{count} critical · " if count else "") + (top or "No recent notifications"),
                     Icon="notifications-symbolic", SubMenu="alert-groups")]
    result = []
    for (critical, app, category), entries in grouped:
        key = token(owner, critical, app, category)
        prefix = "Critical · " if critical else ""
        if view == "alert-groups":
            result.append(dict(Text=f"{prefix}{compact(app)} · {compact(category)}  ×{len(entries)}",
                               Subtext=summarize(entries, (scores or {}).get(key)), Value=key, SubMenu="alert-messages",
                               Icon="dialog-warning-symbolic" if critical else "mail-unread-symbolic",
                               Preview="\n\n".join(clip(excerpt(i), 350) for i in entries[:10]),
                               PreviewType="text"))
        elif key == selected:
            for item in entries:
                text = original(item)
                result.append(dict(Text=prefix + (compact(item["summary"]) or compact(app)),
                                   Subtext=clip(compact(item["body"]) or compact(app), 145),
                                   Preview=text, PreviewType="text", Value=token(owner, item["id"], text)))
    return result


def original(item):
    return "\n".join(filter(None, (item["summary"], item["body"]))) or "(Empty notification)"


def snapshot():
    from gi.repository import Gio
    proxy = Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_AUTO_START, None,
        "org.freedesktop.Notifications", "/fr/emersion/Mako", "fr.emersion.Mako", None)
    proxy.set_default_timeout(1500)
    owner = proxy.get_name_owner()
    active = proxy.ListNotifications()
    items = {i["id"]: i for i in proxy.ListHistory() + active}
    if not owner or owner != proxy.get_name_owner():
        raise RuntimeError("Notification daemon changed")
    # Optional integration with a host's dismissed-ID file. Never mark anything read.
    if path := os.getenv("INTELLIGENCE_SEEN"):
        try:
            daemon, _, *hidden = Path(path).read_text().split()
            if daemon == owner:
                for value in hidden:
                    items.pop(int(value), None)
        except (OSError, ValueError):
            pass
    return owner, list(items.values())


def load_scores():
    if os.getenv("INTELLIGENCE_SOCKET") and Path(os.environ["INTELLIGENCE_SOCKET"]).is_socket():
        try:
            return json.loads((Path(os.environ["XDG_RUNTIME_DIR"]) / "workstation-intelligence-rank.json").read_text())
        except (OSError, ValueError):
            pass
    return {}


def main(args):
    if not args:
        os.execlp("walker", "walker", "-m", "menus:intelligence")
    if args == ["rank"]:
        from .rank import run
        return run()
    if args[0] == "catchup":
        from .catchup import run
        return run(args[1:])
    if args[0] not in {"intelligence", "alert-groups", "alert-messages", "copy", "digest", "catchup-groups",
                       "catchup-messages"}:
        raise SystemExit("Usage: workstation-intelligence [digest]")
    from gi.repository import GLib
    try:
        owner, items = snapshot()
    except (GLib.Error, RuntimeError):
        if args[0] in ("digest", "copy"):
            raise SystemExit("Mako unavailable")
        print(json.dumps([dict(Text="Mako unavailable", Subtext="Start Mako and reopen Intelligence")]))
        return
    if args[0] == "copy":
        for item in items:
            text = original(item)
            if args[1:] == [token(owner, item["id"], text)]:
                subprocess.run(["wl-copy"], input=text.encode(), check=True)
                return
        raise SystemExit("This notification changed or expired")
    scores = load_scores()
    if args[0] == "digest":
        for row in rows(owner, items, "alert-groups", scores=scores):
            print(row["Text"], row["Subtext"], sep="\n  ")
        return
    from . import catchup
    if args[0].startswith("catchup-"):
        result = catchup.rows(owner, items, *args, scores=scores)
    else:
        result = rows(owner, items, *args, scores=scores)
        if args[0] == "intelligence" and (first := catchup.entry(owner, items)):
            result.insert(0, first)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
