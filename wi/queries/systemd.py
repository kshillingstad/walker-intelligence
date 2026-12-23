"""Failed systemd units from the system and user managers."""
import json
import re

from wi.queries.system import NOT_CONTAINER, plural
from wi.registry import Operation
from wi.result import UNAVAILABLE, WiError

LIST = ["systemctl", "list-units", "--state=failed", "--no-pager", "--no-legend"]
UNIT = re.compile(r"[A-Za-z0-9@:._\\-]+")
BULLET = "●*×"


def argv(scope, form):
    manager = ["--user"] if scope == "user" else []
    return LIST[:1] + manager + LIST[1:] + (["--output=json"] if form == "json" else ["--plain"])


def parse_json(text):
    items = json.loads(text)
    return [(i["unit"], i.get("active", ""), i.get("sub", ""), i.get("description", "")) for i in items]


def parse_plain(text):
    out = []
    for line in text.splitlines():
        parts = line.strip().lstrip(BULLET).split(None, 4)
        if len(parts) >= 4:
            out.append((parts[0], parts[2], parts[3], parts[4] if len(parts) > 4 else ""))
    return out


def units(scope, ctx):
    """Return the failed units of one manager, or None when it cannot be asked."""
    done = ctx.run(argv(scope, "json"), timeout=10)
    if done.returncode == 0:
        try:
            return parse_json(done.stdout)
        except (ValueError, KeyError, TypeError):
            pass
    elif "output" not in done.stderr.lower():
        return None
    done = ctx.run(argv(scope, "plain"), timeout=10)   # older systemd without JSON output
    return parse_plain(done.stdout) if done.returncode == 0 else None


def run(args, ctx):
    rows = []
    system = units("system", ctx)
    if system is None:
        raise WiError("systemd_unavailable", "systemctl could not list the system manager's units.",
                      "Is systemd running on this machine?", UNAVAILABLE)
    user = units("user", ctx)
    if user is None:
        ctx.warn("The user service manager is not reachable here (no user session), so only system units are shown.")
    for scope, found in (("system", system), ("user", user or [])):
        rows += [{"scope": scope, "unit": u, "state": f"{a}/{s}", "description": d} for u, a, s, d in found]
    notes = []
    if rows and UNIT.fullmatch(rows[0]["unit"]):
        flag = "--user " if rows[0]["scope"] == "user" else ""
        notes.append(f"Next: journalctl {flag}-u {rows[0]['unit']} -b | wi explain")
    return {"heading": ["systemd", "system + user" if user is not None else "system", plural(len(rows), "failed unit")],
            "columns": [{"key": "scope", "label": "SCOPE"}, {"key": "unit", "label": "UNIT"},
                        {"key": "state", "label": "STATE"}, {"key": "description", "label": "DESCRIPTION"}],
            "rows": rows, "empty": "No failed units.", "notes": notes}


OPERATIONS = (
    Operation("systemd.failed", "List failed systemd units for the system and the user manager.", "systemd", run,
              patterns=tuple(NOT_CONTAINER + p for p in (
                  r"\bfailed (?:systemd |system )?(?:services?|units?)\b",
                  r"\b(?:services?|units?) (?:that |which |have |has |are |is |that have )?(?:failed|failing|broken|broke|down)\b",
                  r"\bsystemd (?:failures?|failed|problems?)\b",
                  r"\bany(?:thing)? (?:failed|broken) (?:in systemd)?\b.*\bsystemd\b")),
              examples=("show me failed systemd services", "which services failed"),
              command=lambda a: [argv("system", "json"), argv("user", "json")]),
)
