"""wi projects: list the git repositories found under your project roots, or find one by name."""
import argparse
import os

from wi import projects, render
from wi.result import OK, USAGE, WiError, emit, envelope, fail

COLUMNS = [{"key": "name", "label": "NAME"}, {"key": "kind", "label": "KIND"},
           {"key": "remote", "label": "REMOTE"}, {"key": "shown", "label": "PATH"}]


def show(items, home):
    return [{**p, "shown": "~" + p["path"][len(home):] if home and p["path"].startswith(home + "/") else p["path"]}
            for p in items]


def run(argv, prog="projects"):
    p = argparse.ArgumentParser(prog="wi projects", description=__doc__)
    p.add_argument("words", nargs="*", help="find TEXT to resolve a name or phrase to a project")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    home, style = os.environ.get("HOME", ""), render.style_for()
    try:
        if args.words and args.words[0] != "find":
            raise WiError("invalid_argument", "Use wi projects or wi projects find TEXT.", "", USAGE)
        if args.words:
            text = " ".join(args.words[1:])
            if not text.strip():
                raise WiError("invalid_argument", "Say what to find.", "For example: wi projects find acme api", USAGE)
            r = projects.resolve_all(text)
            result = {"match": r["project"], "how": r["how"], "strength": r["strength"], "candidates": r["candidates"]}
            if r["project"]:
                shown = show([r["project"]], home)
                lines = [f"{render.clean(shown[0]['name'], True)}  ({r['how']}, {r['strength']})  {render.clean(shown[0]['shown'], True)}"]
            elif r["candidates"]:
                lines = ["Ambiguous:"] + render.table(COLUMNS, show(r["candidates"], home), style)
            else:
                lines = ["No project matches."]
            text_out = "\n".join(lines)
        else:
            found = projects.scan()
            result = {"projects": found}
            text_out = "\n".join(render.table(COLUMNS, show(found, home), style)) if found else "No repositories found."
    except WiError as e:
        return fail("projects", e, args.json)
    emit(envelope("projects", result), args.json, text_out)
    return OK
