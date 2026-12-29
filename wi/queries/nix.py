"""The last failed Nix build, guessed from build logs whose outputs never reached the store."""
import bz2
import os
import re
import time

from wi import render
from wi.queries.system import NOT_CONTAINER
from wi.registry import Operation
from wi.result import UNAVAILABLE, WiError

LOG_DIR = "/nix/var/log/nix/drvs"
STORE = "/nix/store/"
CANDIDATES = 40
TAIL_BYTES = 64 * 1024
TAIL_LINES = 12
DECOMPRESS_LIMIT = 512 * 1024 * 1024
DRV = re.compile(r"/nix/store/[0-9a-z]{32}-[A-Za-z0-9._+?=-]+\.drv")
path_exists = os.path.exists          # replaced in tests


def newest_logs(log_dir):
    found = []
    try:
        with os.scandir(log_dir) as top:
            for sub in top:
                if len(sub.name) != 2 or not sub.is_dir(follow_symlinks=False):
                    continue
                with os.scandir(sub.path) as entries:
                    for entry in entries:
                        if entry.name.endswith(".drv.bz2") and entry.is_file(follow_symlinks=False):
                            found.append((entry.stat().st_mtime, entry.path, STORE + sub.name + entry.name[:-4]))
    except OSError:
        raise WiError("unavailable", "No Nix build logs were found on this machine.",
                      f"Expected them under {log_dir}.", UNAVAILABLE) from None
    return sorted(found, reverse=True)[:CANDIDATES]


def log_tail(path):
    """The last lines of a bz2 log, decompressing in chunks and keeping only the final 64 KiB."""
    decoder, tail, total = bz2.BZ2Decompressor(), b"", 0
    try:
        with open(path, "rb") as handle:
            while not decoder.eof and (chunk := handle.read(64 * 1024)):
                data = decoder.decompress(chunk)
                total += len(data)
                tail = (tail + data)[-TAIL_BYTES:]
                if total > DECOMPRESS_LIMIT:
                    break
    except (OSError, EOFError, ValueError):
        pass                           # a truncated log still has a useful tail
    lines = tail.decode("utf-8", "replace").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines[-TAIL_LINES:]


def failed(drv, ctx):
    """True when the derivation still exists and at least one of its outputs is missing from the store."""
    if not DRV.fullmatch(drv) or not path_exists(drv):
        return False
    done = ctx.run(["nix-store", "--query", "--outputs", drv], timeout=10)
    outputs = [p for p in done.stdout.split() if p.startswith(STORE)] if done.returncode == 0 else []
    return any(not path_exists(p) for p in outputs)


def run(args, ctx):
    logs = newest_logs(ctx.env.get("WI_NIX_LOG_DIR", LOG_DIR))
    basis = (f"Nix keeps no failure list. wi checks the {CANDIDATES} newest build logs for outputs that never reached "
             "the store, so a garbage-collected output can look like a failure.")
    notes = [basis]
    for mtime, path, drv in logs:
        if failed(drv, ctx):
            name = drv[len(STORE) + 33:-4]
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
            return {"heading": ["Nix", "last failed build", name],
                    "columns": [{"key": "derivation", "label": "DERIVATION"}, {"key": "when", "label": "WHEN"},
                                {"key": "drv", "label": "PATH"}],
                    "rows": [{"derivation": name, "when": when, "timestamp": int(mtime), "drv": drv}],
                    "log_tail": log_tail(path), "notes": notes + [f"Full log: nix log {drv} | wi explain"]}
    return {"heading": ["Nix", "last failed build", f"{len(logs)} logs checked"], "rows": [], "notes": notes,
            "empty": f"No failed build among the {CANDIDATES} most recent build logs."}


def render_failure(result, style):
    if not result.get("rows"):
        return render.render_result(result, style)
    row = result["rows"][0]
    out = [render.heading(result["heading"], style), ""]
    out += [f"{style.dim(label.ljust(11))}{render.clean(row[key], True)}"
            for label, key in (("Derivation", "derivation"), ("When", "when"), ("Path", "drv"))]
    out += ["", style.bold(f"Last {len(result['log_tail'])} log lines") if result["log_tail"] else style.dim("The log is empty.")]
    out += [style.dim("  " + render.clean(line)) for line in result["log_tail"]]
    out += [""] + [style.dim(render.clean(n)) for n in result["notes"]]
    return "\n".join(out)


OPERATIONS = (
    Operation("nix.lastfailure", "Show the last failed Nix build and the end of its log.", "Nix", run,
              patterns=tuple(NOT_CONTAINER + p for p in (
                  r"\b(?:last|latest|recent|previous) (?:failed|failing|broken) (?:nix(?:os)? )?(?:build|derivation)s?\b",
                  r"\b(?:failed|failing) nix(?:os)? (?:build|derivation|rebuild)s?\b",
                  r"\bwhy did (?:my |the |a )?(?:nix(?:os)? )?(?:build|derivation|rebuild)\b.*\bfail",
                  r"\bnix(?:os)? (?:build |rebuild )?fail(?:ed|ure|ures)\b",
                  r"\b(?:last |latest )?failed derivations?\b")),
              examples=("show me the last failed nix build", "why did my nix build fail"),
              command=lambda a: [["nix-store", "--query", "--outputs", "<derivation>"]],
              render=render_failure),
)
