"""wi open: hand a piece of work to the OpenCode desktop app, in a session on the local model."""
import argparse
import os
import sys

from wi import handoff
from wi.render import clean
from wi.result import OK, USAGE, WiError, emit, envelope, fail


def run(argv, prog="open"):
    p = argparse.ArgumentParser(prog="wi open", description=__doc__)
    p.add_argument("words", nargs="*", help="the work to hand over; read from stdin when omitted")
    p.add_argument("--project", help="a project name (see wi projects) or a folder; otherwise a project named in the text is used")
    p.add_argument("--no-open", action="store_true", help="prepare the session but do not show the app")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    text = " ".join(args.words)
    try:
        if not text and not sys.stdin.isatty():
            text = sys.stdin.read(handoff.TEXT_LIMIT + 1)
        if not text.strip():
            raise WiError("invalid_argument", "Say what the work is.", 'For example: wi open "review the open pull requests in acme-api"', USAGE)
        project = handoff.explicit_project(args.project, os.environ) if args.project else None
        result = handoff.run(text, source="cli", project=project, show=not args.no_open)
    except WiError as e:
        return fail("open", e, args.json)
    warnings = [f"“{clean(result['suggestion'], True)}” might be a project. Use --project {clean(result['suggestion'], True)} to open it there."] \
        if result["suggestion"] else []
    emit(envelope("open", result, warnings), args.json, handoff.sentence(result, os.environ))
    return OK
