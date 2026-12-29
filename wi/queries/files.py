"""The biggest subdirectories of the current directory, from one bounded du call."""
import os

from wi.queries.system import NOT_CONTAINER, human, plural
from wi.registry import Arg, Operation
from wi.result import FAILURE, WiError

DU = ["du", "-x", "-k", "-d", "1", "."]


def short(path, ctx):
    home = ctx.env.get("HOME", "")
    if home and path == home:
        return "~"
    return "~" + path[len(home):] if home and path.startswith(home + "/") else path


def run(args, ctx):
    done = ctx.run(DU, timeout=20)
    total, found = 0, []
    for line in done.stdout.splitlines():
        size, _, name = line.partition("\t")
        if not size.isdigit():
            continue
        if name == ".":
            total = int(size) * 1024
        elif name:
            found.append({"directory": name.removeprefix("./"), "size_bytes": int(size) * 1024})
    if done.returncode not in (0, 1) or not total:
        raise WiError("failed", "du could not measure this directory: " + (done.stderr.strip()[:200] or f"exit {done.returncode}"),
                      "", FAILURE)
    if done.returncode == 1:
        ctx.warn("Some directories could not be read (permission denied), so sizes are partial.")
    found.sort(key=lambda r: (-r["size_bytes"], r["directory"]))
    rows = [dict(r, size=human(r["size_bytes"])) for r in found[:args["limit"]]]
    loose = total - sum(r["size_bytes"] for r in found)
    return {"heading": ["Files", short(ctx.cwd, ctx), f"{human(total)} in {plural(len(found), 'directory', 'directories')}"],
            "columns": [{"key": "size", "label": "SIZE", "align": "right"}, {"key": "directory", "label": "DIRECTORY"}],
            "rows": rows, "empty": "There are no subdirectories here.", "total_bytes": total,
            "notes": [f"Files directly in this directory: {human(loose)}."] if rows and loose >= 1024 * 1024 else []}


OPERATIONS = (
    Operation("files.biggest", "Show the biggest subdirectories of the current directory.", "Files", run,
              args=(Arg("limit", "int", 10, minimum=1, maximum=50, help="Between 1 and 50."),),
              patterns=tuple(NOT_CONTAINER + p for p in (
                  r"\b(?:biggest|largest|fattest|heaviest) (?:sub)?(?:directories|directory|dirs?|folders?)\b",
                  r"\b(?:taking|using|eating|hogging) (?:up )?(?:the )?(?:disk )?space (?:here|in this (?:dir|directory|folder)"
                  r"|in the current (?:dir|directory|folder))\b",
                  r"\bdisk usage (?:here|of this (?:dir|directory|folder)|by (?:dir|directory|folder))\b")),
              examples=("find the biggest directories here", "what's taking up space here"),
              command=lambda a: [DU],
              target=lambda a, ctx: ctx.cwd),
)
