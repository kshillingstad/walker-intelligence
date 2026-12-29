"""wi agent: answer a question that needs looking around, through opencode with a local model."""
import argparse
import sys

from wi import agent, asks, ask as asking, render
from wi.result import OK, USAGE, WiError, emit, envelope, fail

MARKS = {"completed": "$", "error": "$ (failed)", "denied": "$ (not permitted)"}


def run(argv, prog="agent"):
    p = argparse.ArgumentParser(prog="wi agent", description=__doc__)
    p.add_argument("words", nargs="*", help="the question; read from stdin when omitted")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    words = " ".join(args.words)
    try:
        if not words and not sys.stdin.isatty():
            words = sys.stdin.read(4000).strip()
        if not words.strip():
            raise WiError("invalid_argument", "Ask a question.", 'For example: wi agent "what containers are up"', USAGE)
        style, live = render.style_for(sys.stderr), sys.stderr.isatty() and not args.json

        def progress(event):
            if live and event["kind"] == "command":
                mark = MARKS[event["status"]]
                sys.stderr.write(style.dim(f"{mark} {event['text']}") + "\n")

        ident = asks.begin(words, "cli")
        try:
            result = agent.run(words, progress=progress, ask=ident)
        except WiError as e:
            asks.finish(ident, asking.message(e.message, e.hint, e.code), seen=True)
            raise
        except BaseException as e:      # Ctrl-C or a bug must not leave it running until it goes stale
            title = "Cancelled" if isinstance(e, KeyboardInterrupt) else "Did not finish"
            asks.finish(ident, asking.message(title, "", "failure"), seen=True)
            raise
        asks.finish(ident, {"kind": "agent", **result}, seen=True)
    except WiError as e:
        return fail("agent", e, args.json)
    emit(envelope("agent", result), args.json, result["answer"])
    return OK
