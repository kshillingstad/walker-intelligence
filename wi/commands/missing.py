"""wi missing: a typo fix or a temporary Nix command for a program that is not installed.

Nothing is installed, built or downloaded. Provider lookups read the nix-index database and store state
comes from `nix path-info --offline` and `nix build --dry-run`, which fetch metadata only.
Zsh protocol (--zsh): one line per candidate, `kind<TAB>label<TAB>text`, kind typo|run|shell. `text` is the
fixed prefix to put before the original line (run), the replacement first word (typo) or the whole command (shell).
"""
import argparse
from dataclasses import dataclass, field
import json
import os
import re
import shlex
import sys
import time

from wi import registry, render
from wi.result import NO_ANSWER, OK, USAGE, WiError, emit, envelope, fail

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
ATTRIBUTE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*")
REF = re.compile(r"[A-Za-z0-9_.:/+-]+")
STALE_DAYS = 30
MAX_NAMES = 20000
MAX_ATTRIBUTES = 5
STORE_CANDIDATES = 3
STORE_BUDGET = 4.0
STATES = {"cached": "already in store", "download": "will download first", "build": "will build first",
          "unknown": "store state unknown"}
ENABLE = "Enable programs.nix-index or nix-index-database to get package suggestions."


def join(argv):
    """shlex.join, except that a flake reference such as nixpkgs#name is not quoted: # only starts a comment at a word's start."""
    return " ".join(a if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/+-]*#[A-Za-z0-9_.+-]+", a) else shlex.quote(a) for a in argv)


def listing(env):
    """Executable-looking names on PATH, first directory wins. Names only; no file is opened."""
    seen = {}
    for directory in dict.fromkeys(d for d in env.get("PATH", "").split(os.pathsep) if d):
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    seen.setdefault(entry.name, directory)
                    if len(seen) >= MAX_NAMES:
                        return seen
        except OSError:
            continue
    return seen


@dataclass
class Deps:
    """Everything that touches the machine, so tests can replace it."""
    ctx: registry.Ctx = field(default_factory=registry.Ctx)
    names: object = None           # names(env) -> {name: directory}
    executable: object = None      # executable(directory, name) -> bool
    exists: object = os.path.exists
    index_mtime: object = None     # index_mtime(path) -> float | None
    now: object = time.time
    monotonic: object = time.monotonic

    def __post_init__(self):
        self.names = self.names or listing
        self.executable = self.executable or (lambda d, n: os.access(os.path.join(d, n), os.X_OK))
        self.index_mtime = self.index_mtime or (lambda p: os.stat(p).st_mtime if os.path.isfile(p) else None)


def distance(a, b, limit):
    """Optimal string alignment distance (adjacent swaps count once). Stops early above `limit`."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    rows = [list(range(len(b) + 1))]
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            cost = min(rows[-1][j] + 1, row[j - 1] + 1, rows[-1][j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, rows[-2][j - 2] + 1)
            row.append(cost)
        rows.append(row)
        if min(row) > limit and (i < 2 or min(rows[-2]) > limit):
            return limit + 1
    return rows[-1][-1]


def typos(name, deps, env):
    """At most two close names that are really executable. Strict for short names."""
    if len(name) < 3:
        return []
    limit = 2 if len(name) >= 6 else 1
    found = []
    for other, directory in deps.names(env).items():
        if other == name or len(other) < 2 or not NAME.fullmatch(other):
            continue
        d = distance(name, other, limit)
        if d > limit:
            continue
        swap = len(name) == len(other) and sorted(name) == sorted(other) and d == 1
        same = name[0] == other[0]
        if len(name) <= 3 and not swap:
            continue
        if d == 2 and not same:
            continue
        if len(name) <= 5 and d == 1 and not (swap or same):
            continue
        found.append((not swap, not same, d, len(other), other, directory))
    found.sort()
    found = [f for f in found if deps.executable(f[5], f[4])]
    return [f[4] for f in found if f[:3] == found[0][:3]][:2]


def index_location(env):
    candidates = [env.get("NIX_INDEX_DATABASE"),
                  os.path.join(env.get("XDG_CACHE_HOME") or os.path.join(env.get("HOME", ""), ".cache"), "nix-index")]
    for base in filter(None, candidates):
        yield base if os.path.basename(base) == "files" else os.path.join(base, "files")


def rank(name, attrs):
    return sorted(attrs, key=lambda a: (a != name, "." in a, a.count("."), len(a), a))


def providers(name, deps, warnings):
    """Attributes that provide /bin/NAME, best first, plus the index description."""
    env, ctx = deps.ctx.env, deps.ctx
    index = {"path": "", "age_days": None, "state": "unknown_age"}
    for path in index_location(env):
        mtime = deps.index_mtime(path)
        if mtime is not None:
            age = max(0, int((deps.now() - mtime) // 86400))
            index = {"path": path, "age_days": age, "state": "stale" if age > STALE_DAYS else "ok"}
            if age > STALE_DAYS:
                warnings.append(f"The nix-index database is {age} days old. Package suggestions may be outdated.")
            break
    if not ctx.which("nix-locate"):
        warnings.append("nix-locate is not installed, so no package suggestions. " + ENABLE)
        return [], dict(index, state="unavailable")
    argv = ["nix-locate", "--minimal", "--no-group", "--type", "x", "--type", "s", "--whole-name", "--at-root",
            "/bin/" + name]
    try:
        done = ctx.run(argv, timeout=5)
    except WiError as error:
        warnings.append(f"Package lookup failed: {error.message}")
        return [], dict(index, state="unavailable")
    if done.returncode != 0:
        if re.search(r"database|index|No such file", done.stderr, re.I):
            warnings.append("The nix-index database is missing, so no package suggestions. " + ENABLE)
            return [], dict(index, state="missing")
        warnings.append("Package lookup failed.")
        return [], dict(index, state="unavailable")
    attrs = []
    for line in done.stdout.splitlines():
        line = line.strip().strip("()")
        attr = line.rsplit(".", 1)[0] if "." in line else line
        if attr and ATTRIBUTE.fullmatch(attr) and attr not in attrs:
            attrs.append(attr)
    return rank(name, attrs)[:MAX_ATTRIBUTES], index


def parse_paths(stdout):
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if isinstance(data, dict) and isinstance(data.get("info"), dict):
        data = data["info"]
    return data if isinstance(data, dict) and data else None


def store_state(ref, attr, deps, network, deadline):
    """cached | download | build | unknown for `ref#attr`. Local metadata first, then a dry run."""
    target = f"{ref}#{attr}"
    ctx = deps.ctx

    def left():
        return deadline - deps.monotonic()

    if left() < 0.2:
        return {"state": "unknown"}
    try:
        done = ctx.run(["nix", "path-info", "--offline", "--json", "--json-format", "1", target],
                       timeout=min(3, left()))
        if done.returncode != 0 and "json-format" in done.stderr:
            done = ctx.run(["nix", "path-info", "--offline", "--json", target], timeout=min(3, left()))
    except WiError:
        return {"state": "unknown"}
    paths = parse_paths(done.stdout) if done.returncode == 0 else None
    if paths and all(info is not None and deps.exists(path) for path, info in paths.items()):
        return {"state": "cached"}
    if not network or left() < 0.5:
        return {"state": "unknown"}
    try:
        done = ctx.run(["nix", "build", "--dry-run", "--json", target], timeout=min(3.5, left()))
    except WiError:
        return {"state": "unknown"}
    if done.returncode != 0:
        return {"state": "unknown"}
    err = done.stderr
    if "will be built" in err:
        return {"state": "build"}
    if "will be fetched" in err:
        size = re.search(r"\(([\d.]+ \w+) download", err)
        return {"state": "download", "download": size.group(1) if size else ""}
    return {"state": "cached"}


def label_for(attr_ref, state):
    return f"{attr_ref} · {STATES[state['state']]}" + (f" ({state['download']})" if state.get("download") else "")


def candidates(name, args, deps, network, warnings):
    env = deps.ctx.env
    out = [{"kind": "typo", "label": f"{word} · did you mean this?", "attribute": "", "state": None,
            "command": [word, *args], "prefix": word} for word in typos(name, deps, env)]
    attrs, index = providers(name, deps, warnings)
    ref = env.get("WI_NIXPKGS_REF") or "nixpkgs"
    if not REF.fullmatch(ref):
        warnings.append("WI_NIXPKGS_REF is not a valid flake reference and was ignored.")
        ref = "nixpkgs"
    deadline = deps.monotonic() + STORE_BUDGET
    for i, attr in enumerate(attrs):
        state = store_state(ref, attr, deps, network, deadline) if i < STORE_CANDIDATES else {"state": "unknown"}
        out.append({"kind": "run", "label": f"{name} · {label_for(f'{ref}#{attr}', state)}", "attribute": attr,
                    "state": state["state"], "download": state.get("download", ""),
                    "command": ["nix", "shell", f"{ref}#{attr}", "--command", name, *args],
                    "prefix": f"nix shell {ref}#{attr} --command"})
    if attrs:
        top = out[len(out) - len(attrs)]
        out.append({"kind": "shell", "label": f"temporary shell · {ref}#{attrs[0]} · " + STATES[top["state"]],
                    "attribute": attrs[0], "state": top["state"], "download": top["download"],
                    "command": ["nix", "shell", f"{ref}#{attrs[0]}"], "prefix": f"nix shell {ref}#{attrs[0]}"})
    return out, index


def analyse(name, args, deps, network=True):
    """Return (result, warnings). `result` follows the documented shape; candidates keep an extra `prefix`."""
    warnings = []
    if deps.ctx.which(name):
        return {"name": name, "kind": "present", "candidates": [], "index": None}, warnings
    found, index = candidates(name, args, deps, network, warnings)
    return {"name": name, "kind": "suggestions" if found else "none", "candidates": found, "index": index}, warnings


def public(result):
    """The JSON shape: no internal `prefix`, command text quoted with shlex."""
    items = [{"kind": c["kind"], "label": c["label"], "attribute": c["attribute"], "state": c["state"],
              "command": c["command"], "text": join(c["command"])} for c in result["candidates"]]
    return dict(result, candidates=items)


def text(result, style):
    c = result["candidates"]
    if result["kind"] == "present":
        return f"{result['name']} is installed."
    if not c:
        return render.heading([result["name"], "not found"], style) + "\n\nNo typo or package suggestion."
    first = c[0]
    lines = [render.heading(first["label"].split(" · "), style), "", style.dim("$ ") + join(first["command"])]
    if first["state"] in ("download", "build"):
        lines += ["", f"Running it will {'build' if first['state'] == 'build' else 'download'} the package first."]
    others = [x for x in c[1:] if x["kind"] != "shell"]
    shell = next((x for x in c if x["kind"] == "shell"), None)
    if others or shell:
        lines.append("")
    for x in others:
        lines.append("Also " + ("provided by " + x["command"][2] if x["kind"] == "run" else "possible: " + x["command"][0]))
    if shell:
        lines.append("Temporary shell: " + join(shell["command"]))
    if first["kind"] != "typo" or shell:
        lines.append(style.dim("Nothing is installed. Store paths may stay cached after the command exits."))
    return "\n".join(lines)


def ascii_clean(value):
    return re.sub(r"[^\x20-\x7e]", "?", value.replace("·", "|"))


def zsh_lines(result, env):
    utf8 = "utf-8" in (env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or "").lower().replace("utf8", "utf-8")
    lines = []
    for c in result["candidates"]:
        label = re.sub(r"[\x00-\x1f\x7f]", " ", c["label"])
        label = label if utf8 else ascii_clean(label)
        lines.append(f"{c['kind']}\t{label}\t{c['prefix']}")
    return "\n".join(lines)


def run(argv, prog="missing", deps=None):
    p = argparse.ArgumentParser(prog="wi missing", description=__doc__.splitlines()[0])
    p.add_argument("--json", action="store_true")
    p.add_argument("--zsh", action="store_true", help="line protocol for the zsh integration")
    p.add_argument("--no-network", action="store_true", help="skip the binary cache dry run")
    p.add_argument("words", nargs="+", metavar="NAME [ARGS...]")
    try:
        args = p.parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)
    name, rest = args.words[0], args.words[1:]
    as_json = args.json and not args.zsh
    if not NAME.fullmatch(name):
        return fail("missing", WiError("invalid_name", "That is not a plain program name.",
                                       "Use letters, digits and . _ + - only.", USAGE), as_json)
    deps = deps or Deps()
    result, warnings = analyse(name, rest, deps, not args.no_network)
    code = OK if result["kind"] != "none" else NO_ANSWER
    if args.zsh:
        out = zsh_lines(result, deps.ctx.env)
        if out:
            sys.stdout.write(out + "\n")
        return code
    shown = public(result)
    emit(envelope("missing", shown, warnings), as_json, text(result, render.style_for(sys.stdout)))
    return code
