"""wi voice: press a key, speak, release. Recorded and transcribed on this machine; the words go where typing would.

start begins recording (--then ask, type, copy or print; default voice_then), stop transcribes and acts on that mode,
toggle does whichever fits, cancel discards, status is for a status bar. Off unless voice_enabled is set, and while
Intelligence is paused.
"""
import argparse
import json

from wi import voice
from wi.result import OK, WiError, emit, envelope, fail


def said(result):
    if result.get("cancelled") or not result["text"]:
        return result["note"]
    return result["text"] if result["then"] == "print" else f"Heard: {result['text']}"


def run(argv, prog="voice"):
    p = argparse.ArgumentParser(prog="wi voice", description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    for name, text in (("start", "begin recording and return at once"), ("stop", "stop, transcribe and act on the words"),
                       ("toggle", "start when idle, stop when listening: for a single key"), ("cancel", "stop and discard"),
                       ("status", "print the state: off, idle, starting, listening or transcribing (always exit 0)")):
        one = sub.add_parser(name, help=text)
        one.add_argument("--json", action="store_true")
        if name in ("start", "toggle"):
            one.add_argument("--then", choices=voice.MODES, help="what this recording's words are for (default: voice_then)")
    args = p.parse_args(argv)
    if args.action == "status":
        state = voice.status()
        print(json.dumps(state) if args.json else state["note"] or state["state"] + (f" {state['seconds']} s" if state["seconds"] else ""))
        return OK
    try:
        then = {"then": args.then} if args.action in ("start", "toggle") else {}
        result = {"start": voice.start, "stop": voice.finish, "toggle": voice.toggle, "cancel": voice.cancel}[args.action](**then)
    except WiError as e:
        return fail("voice", e, args.json)
    if "text" in result:
        text = said(result)
    else:
        text = "" if result.get("already") else "Listening" if result["state"] != "idle" else "Cancelled" if result["cancelled"] else "Nothing to cancel"
    emit(envelope("voice", result), args.json, text)
    return OK
