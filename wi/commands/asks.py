"""wi asks: recent launcher asks and active assistant conversations. The old ask history lasts two hours.
Use --activity for live approvals, chat and errand links, and WI's terminal agents."""
import argparse
import json
import os
import sys

from wi import asks
from wi.result import OK, USAGE, WiError, emit, envelope, fail

MARKS = {"done": "●", "failed": "!", "running": "…"}
STATES = {"done": "done", "failed": "failed", "running": "running"}


def age(seconds):
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} min" if seconds < 3600 else f"{seconds // 3600} h"


def bar(activity=False):
    """One JSON line for a status bar. Terminal alerts are separate from chat approval counts."""
    out = {"running": 0, "unseen": 0, "tooltip": ""}
    if activity:
        out.update(waiting=0, items=[])
    try:
        items = asks.entries()
        if activity:
            live, waiting, sessions = asks.engine_activity()
            out.update(waiting=waiting, items=sessions)
            lines = [asks.line(("Approval needed · " if s["state"] == "waiting" else "… ") + s["title"], 90)
                     for s in sessions[:asks.ENGINE_LINES] if s["state"] != "recent"]
        else:
            live, titles = asks.engine_running()
            lines = [asks.line(f"{MARKS['running']} {t}", 90) for t in titles]
        for a in items[:6]:
            text = f"{MARKS[a['state']]} {a['question']}" + (f" — {a['title']}" if a["state"] == "done" and a["title"] else "")
            lines.append(asks.line(text, 90))
        out.update(running=live + sum(a["state"] == "running" for a in items),
                   unseen=sum(a["state"] != "running" and not a["seen"] for a in items), tooltip="\n".join(lines))
    except Exception:
        pass
    if activity:
        # Either source can be unavailable while the other still has useful rows.
        try:
            from wi import tmux_agents
            if agents := tmux_agents.activity():
                out["agents"] = agents
        except Exception:
            pass
    print(json.dumps(out, ensure_ascii=False))
    return OK


def table(items, running, unseen):
    if not items:
        return "No recent asks."
    head = " · ".join(["Asks"] + [f"{n} {word}" for n, word in ((running, "running"), (unseen, "new")) if n])
    rows = [("STATE", "AGE", "SOURCE", "QUESTION")] + [tuple(asks.line(c, n) for c, n in ((STATES[a["state"]], 20), (age(a["age"]), 20), (a["source"], 20), (a["question"], 60)))
                                                      for a in items]
    widths = [max(len(r[i]) for r in rows) for i in range(3)]
    return head + "\n\n" + "\n".join("  ".join(c.ljust(w) for c, w in zip(r, widths)) + "  " + r[3] for r in rows)


def find(ident):
    if not asks.ID.fullmatch(ident):
        raise WiError("invalid_argument", "An ask id is 8 lowercase hex characters.", "See wi asks.", USAGE)
    for a in asks.listing():
        if a["id"] == ident:
            return a
    raise WiError("not_found", "No such ask. It may have expired.", "See wi asks.", USAGE)


def run(argv, prog="asks"):
    if argv in (["--bar"], ["--activity"]):
        return bar(activity=argv[0] == "--activity")
    p = argparse.ArgumentParser(prog="wi asks", description=__doc__)
    p.add_argument("--json", action="store_true")
    view = p.add_mutually_exclusive_group()
    view.add_argument("--bar", action="store_true", help="one JSON line for a status bar")
    view.add_argument("--activity", action="store_true", help="bar JSON plus approvals, session rows and terminal agents")
    sub = p.add_subparsers(dest="action")
    s = sub.add_parser("show", help="print what an ask answered, and mark it seen")
    s.add_argument("id")
    s.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    sub.add_parser("open", help="open an ask's answer menu, or its OpenCode session").add_argument("id")
    s = sub.add_parser("stop", help="end a running ask and its background work")
    s.add_argument("id", nargs="?")
    s.add_argument("--all", action="store_true", help="every running ask")
    s.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for name, text, ident in (("remove", "forget one ask", True), ("seen", "mark every ask seen", False),
                              ("clear", "forget every ask", False)):
        s = sub.add_parser(name, help=text)
        if ident:
            s.add_argument("id")
        s.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print the result as JSON")
    args = p.parse_args(argv)
    try:
        if args.bar or args.activity:
            return bar(activity=args.activity)
        if args.action == "show":
            ask = find(args.id)
            asks.mark_seen([ask["id"]])
            emit(envelope("asks", ask), args.json, ask["preview"] or "Still running.")
        elif args.action == "open":
            ask = find(args.id)
            data = asks.stored(ask["id"])
            if not data:
                raise WiError("no_answer", "That ask has no answer yet.", "", USAGE)
            if data["outcome"].get("kind") == "session":      # a hand-off: show its OpenCode session again, not the menu
                from wi import handoff
                handoff.reopen(data["outcome"])
                asks.mark_seen([ask["id"]])
                return OK
            from wi import launcher
            launcher.save(data["outcome"], str(data.get("question") or ""), os.environ, ident=ask["id"])
            asks.mark_seen([ask["id"]])
            launcher.open_menu()
        elif args.action == "stop":
            if bool(args.id) == args.all:
                raise WiError("invalid_argument", "Give one ask id, or --all.", "See wi asks.", USAGE)
            done = asks.stop(None if args.all else [find(args.id)["id"]])
            if not done and not args.all:
                raise WiError("not_running", "That ask is not running.", "", USAGE)
            n = sum(d["stopped"] for d in done)
            text = "\n".join(f"{d['title']}: {d['question']}" for d in done) or "No asks are running."
            emit(envelope("asks", {"stopped": n, "ended": done, "running": asks.running(), "unseen": asks.unseen()}), args.json, text)
        elif args.action == "remove":
            ask = find(args.id)
            asks.remove(ask["id"])
            emit(envelope("asks", {"removed": ask["id"], "running": asks.running(), "unseen": asks.unseen()}), args.json, "Ask removed.")
        elif args.action in ("seen", "clear"):
            getattr(asks, "mark_seen" if args.action == "seen" else "clear")()
            emit(envelope("asks", {"running": asks.running(), "unseen": asks.unseen()}), args.json,
                 "All asks marked seen." if args.action == "seen" else "Asks cleared.")
        else:
            items, (live, titles) = asks.listing(), asks.engine_running()
            result = {"running": live + sum(a["state"] == "running" for a in items),
                      "unseen": sum(a["state"] != "running" and not a["seen"] for a in items), "asks": items}
            working = "\n".join(f"{MARKS['running']} {t}" for t in titles)
            emit(envelope("asks", result), args.json, "\n\n".join(filter(None, [working, table(items, result["running"], result["unseen"])])))
    except WiError as e:
        return fail("asks", e, args.json)
    return OK
