"""wi queries, wi enable and wi disable."""
import argparse
import os
import sys

from wi import config, registry, render
from wi.result import OK, WiError, emit, envelope, fail


def listing(as_json):
    ops, cfg = registry.load(), config.load()
    rows = [{"name": op.name, "source": op.source, "purpose": op.purpose, "permission": op.permission,
             "enabled": config.enabled(cfg, op.name), "example": op.examples[0] if op.examples else "",
             "args": [{"name": a.name, "kind": a.kind, "default": a.default, "choices": list(a.choices)} for a in op.args]}
            for op in ops.values()]
    result = {"queries": rows, "enabled_patterns": cfg["enabled"], "config": str(config.path() or "")}
    style = render.style_for(sys.stdout)
    on = sum(r["enabled"] for r in rows)
    lines = [render.heading(["Queries", f"{on} of {len(rows)} enabled"], style), ""]
    columns = [{"key": "mark", "label": " "}, {"key": "name", "label": "QUERY"},
               {"key": "example", "label": "ASK"}, {"key": "purpose", "label": "PURPOSE"}]
    lines += render.table(columns, [dict(r, mark="●" if r["enabled"] else "○") for r in rows], style)
    lines += ["", style.dim("● enabled  ○ off · wi enable docker.ports · wi enable 'system.*' · wi enable '*'")]
    emit(envelope("queries", result), as_json, "\n".join(lines))
    return OK


def run(argv, prog="queries"):
    p = argparse.ArgumentParser(prog=f"wi {prog}")
    p.add_argument("--json", action="store_true")
    if prog != "queries":
        p.add_argument("names", nargs="+", help="query names or patterns such as docker.ports, system.* or *")
    args = p.parse_args(argv)
    try:
        if prog == "queries":
            return listing(args.json)
        ops = registry.load()
        from fnmatch import fnmatchcase
        for name in args.names:
            if not any(fnmatchcase(op, name) for op in ops):
                raise WiError("unknown_query", f"No query matches “{name[:64]}”.", "See wi queries.", 2)
        current = config.change(args.names, prog == "enable")
        text = ("Enabled " if prog == "enable" else "Disabled ") + ", ".join(args.names) + f" in {config.path()}"
        warnings = ["WI_ENABLE overrides this file in the current environment."] if "WI_ENABLE" in os.environ else []
        emit(envelope(prog, {"enabled_patterns": current}, warnings), args.json, text)
        return OK
    except WiError as error:
        return fail(prog, error, args.json)
