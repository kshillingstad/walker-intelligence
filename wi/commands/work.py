"""wi work: hand a task to an OpenCode run in a sandbox that can read the files you name, run code and write results.

`wi work models` lists the models it can use; `wi work stop` ends a run. A remote model only ever runs with
--remote-confirmed: that flag is your explicit yes to sending the task and the named files off this device."""
import argparse
import sys

from wi import render, work
from wi.result import OK, USAGE, WiError, emit, envelope, fail

MARKS = {"completed": "$", "error": "$ (failed)", "denied": "$ (not permitted)"}


def text(result, style):
    lines = [render.heading(["Work", work.where(result), f"{result['seconds']} s"], style), "", render.clean(result["answer"])]
    if result["files_written"]:
        lines += ["", style.bold("Files")] + [render.clean(p, True) for p in result["files_written"]]
        lines += [style.dim(f"and {result['files_omitted']} more in {result['output_dir']}")] if result["files_omitted"] else []
    return "\n".join(lines)


def run(argv, prog="work"):
    p = argparse.ArgumentParser(prog="wi work", description=__doc__)
    p.add_argument("words", nargs="*", help="the task, or one of: models, stop; read from stdin when omitted")
    p.add_argument("--file", "-f", action="append", default=[], metavar="PATH", help="a file the run may read (repeatable)")
    p.add_argument("--dir", "-d", metavar="PATH", help="a folder the run may read")
    p.add_argument("--model", metavar="NAME", help="one of `wi work models` (default: the first)")
    p.add_argument("--remote-confirmed", action="store_true", help="yes, send this task and these files to the remote model")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    words = " ".join(args.words)
    try:
        if words == "models":
            listed = work.listing()
            rows = [{"name": ("*" if m["default"] else "") + m["name"], "label": m["label"], "where": "REMOTE" if m["remote"] else "this device",
                     "available": "yes" if m["available"] else "no"} for m in listed]
            columns = [{"key": k, "label": k.capitalize()} for k in ("name", "label", "where", "available")]
            emit(envelope("work.models", {"models": listed, **work.available()}), args.json,
                 "\n".join(render.table(columns, rows, render.style_for(sys.stdout))) if rows else "No model is configured for work.")
            return OK
        if words == "stop":
            ended = work.stop()
            emit(envelope("work.stop", {"stopped": ended}), args.json, f"Stopped {ended} run" + ("" if ended == 1 else "s") if ended else "Nothing was running.")
            return OK
        if not words and not sys.stdin.isatty():
            words = sys.stdin.read(work.TASK_LIMIT).strip()
        if not words.strip():
            raise WiError("invalid_argument", "Say what the work is.", 'For example: wi work --file ~/data/samples.json "summarise this file"', USAGE)
        style, live = render.style_for(sys.stderr), sys.stderr.isatty() and not args.json

        def progress(event):
            if live and event["kind"] == "step":
                sys.stderr.write(style.dim(f"{MARKS[event['status']]} {event['summary']}") + "\n")
        result = work.run(words, args.dir, args.file, args.model, progress=progress, confirm_remote=args.remote_confirmed)
    except work.NeedsConfirmation as e:
        d = e.details
        sys.stderr.write("" if args.json else "Would send to " + render.clean(f"{d['label']} ({d['model']})", True) + ":\n"
                         + "".join("  " + render.clean(line, True) + "\n" for line in [d["task"][:400], *filter(None, [d["directory"]]), *d["files"]])
                         + (d["warning"] + "\n" if d.get("warning") else ""))
        return fail("work", e, args.json)
    except WiError as e:
        return fail("work", e, args.json)
    emit(envelope("work", result), args.json, text(result, render.style_for(sys.stdout)))
    return OK
