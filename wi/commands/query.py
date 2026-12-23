"""wi query: a question becomes one registered read-only operation, or nothing runs."""
import argparse
import base64
import re
import shlex
import shutil
import subprocess
import sys
import time

from wi import config, intent, registry, render
from wi.result import NO_ANSWER, OK, UNAVAILABLE, USAGE, WiError, emit, envelope, fail
from wi.session import Session

JSON_SUFFIX = re.compile(r"(?:^|[ ,])(?:(?:and )?(?:export|output|print|give|show)(?: (?:that|it|this))? )?(?:as|in|to) json$")


def parser(prog):
    p = argparse.ArgumentParser(prog=f"wi {prog}", description="Answer a question with a read-only query. "
                                "The text is matched against a fixed catalog (see wi queries) and never run as shell code.")
    p.add_argument("text", nargs="*", help="the question; read from stdin when omitted or “-”")
    p.add_argument("--json", action="store_true", help="print one JSON value")
    p.add_argument("--show-command", action="store_true", help="print the underlying command instead of running it")
    p.add_argument("--no-session", action="store_true", help="do not read or keep a follow-up snapshot")
    p.add_argument("--think", action="store_true",
                   help="let the configured local Ollama model pick a catalog entry when rules do not match")
    return p


def read_question(args):
    if args.text and args.text != ["-"]:
        text = " ".join(args.text)
    elif sys.stdin.isatty():
        raise WiError("no_question", "Ask a question, for example: wi query \"show me all docker ports\"",
                      "wi queries lists what can be answered.", USAGE)
    else:
        text = sys.stdin.buffer.read(4096).decode("utf-8", "replace")
    question = intent.normalize(text)
    if not question:
        raise WiError("no_question", "The question is empty.", "wi queries lists what can be answered.", USAGE)
    return question


def command_text(commands, style):
    return "\n".join(style.dim("$ ") + render.clean(shlex.join(argv), True) for argv in commands)


def show(op, result, as_json, warnings, meta):
    style = render.style_for(sys.stdout)
    text = "" if as_json else (op.render or render.render_result)(result, style)
    emit(envelope(op.name, result, warnings, None, meta), as_json, text)
    return OK


def execute(op, args, method, ctx, session, as_json):
    if method in ("embedding", "ollama"):       # say so when a model, not a rule, chose the query
        ctx.warn(f"Interpreted as {op.name}: {op.purpose}")
    result = op.run(args, ctx)
    commands = ctx.commands or op.commands(args)
    target = op.target(args, ctx) if op.target else ""
    if session:
        session.save(op.name, args, target, result, commands)
    meta = {"args": args, "method": method, "source": op.source, "commands": commands}
    return show(op, result, as_json, ctx.warnings, meta)


def copy(text, env):
    """Put text on the clipboard: wl-copy on Wayland, else the terminal's own clipboard escape (OSC 52)."""
    data = text.encode()[:100 * 1024]
    if env.get("WAYLAND_DISPLAY") and (tool := shutil.which("wl-copy", path=env.get("PATH", ""))):
        try:
            if subprocess.run([tool], input=data, timeout=3, check=False, stderr=subprocess.DEVNULL).returncode == 0:
                return "the Wayland clipboard"
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        with open("/dev/tty", "wb") as tty:
            tty.write(b"\x1b]52;c;" + base64.b64encode(data) + b"\x07")
        return "the terminal clipboard"
    except OSError:
        raise WiError("no_clipboard", "No clipboard is available in this session.",
                      "Ask “export that as json” and redirect it instead.", UNAVAILABLE) from None


def followup(kind, snap, op, ops, ctx, session, as_json):
    current = snap.get("view") or snap["result"]
    meta = {"args": snap["args"], "method": "follow-up", "source": op.source, "commands": snap["commands"]}
    if kind == "clear":
        session.clear()
        sys.stderr.write("Cleared the last result.\n")
        return OK
    if kind == "refresh":
        if not config.enabled(config.load(), op.name):
            raise WiError("not_enabled", f"{op.name} is no longer enabled.", f"Enable it with: wi enable {op.name}", UNAVAILABLE)
        return execute(op, op.validate(snap["args"]), "follow-up", ctx, session, as_json)
    if kind == "copy":
        where = copy((op.render or render.render_result)(current, render.Style(False)) + "\n", ctx.env)
        emit(envelope(op.name, {"copied": True, "to": where}, (), None, meta), as_json, f"Copied the last result to {where}.")
        return OK
    if kind == "json":
        emit(envelope(op.name, current, (), None, meta), True)
        return OK
    result = {"heading": [op.source, "underlying command"], "commands": snap["commands"]}
    if not snap["commands"]:
        result["notes"] = ["This result was read directly, without running a command."]
    style = render.style_for(sys.stdout)
    text = render.heading(result["heading"], style) + "\n\n" + (
        command_text(snap["commands"], style) or style.dim(result["notes"][0]))
    emit(envelope(op.name, result, (), None, meta), as_json, text)
    return OK


def answer(args, ctx=None, env=None):
    question = read_question(args)
    ops = registry.load()
    cfg = config.load(env)
    ctx = ctx or registry.Ctx()
    session = None if args.no_session else Session(env)
    as_json = args.json
    if (cut := JSON_SUFFIX.search(question)) and cut.start() > 0:
        question, as_json = question[:cut.start()].strip(" ,"), True

    snap = session.load() if session else None
    if snap and snap.get("operation") not in ops:
        snap = None
    if snap:
        op = ops[snap["operation"]]
        try:
            stale = bool(op.target) and op.target(op.validate(snap["args"]), ctx) != snap["target"]
        except WiError:
            stale = True
        if stale:                       # a different Docker context or directory: the old rows no longer apply
            session.clear()
            snap = None
    if snap and not args.show_command:
        op = ops[snap["operation"]]
        view = op.refine(question, snap["result"]) if op.refine else None
        if view is not None:
            view = dict(view, snapshot={"filtered": True, "taken": time.strftime("%H:%M:%S", time.localtime(snap["created"]))})
            session.save(op.name, snap["args"], snap["target"], snap["result"], snap["commands"], view, snap["created"])
            meta = {"args": snap["args"], "method": "follow-up", "source": op.source, "commands": []}
            return show(op, view, as_json, (), meta)

    kind = intent.generic_followup(question)
    if not kind and intent.changes_state(question):
        raise WiError("read_only", "wi answers questions. It does not start, stop or change anything.",
                      "Ask what you want to see, or run the command yourself.", USAGE)
    if not kind and (reason := intent.unsupported(question)):
        raise WiError("unsupported_scope", reason, "Run the query where the data lives, or use the command yourself.", USAGE)
    found, tied = intent.match(question, ops)
    method = "rules"
    if not found and not tied and not kind:
        found, method = assisted(question, ops, cfg, args.think, ctx)
    if not found and kind:
        if not snap:
            hint = "Ask a question first." if session and session.available else \
                "Follow-ups need XDG_RUNTIME_DIR. Ask the full question again."
            raise WiError("no_previous_result", "There is no recent result in this terminal to follow up on.", hint, NO_ANSWER)
        return followup(kind, snap, ops[snap["operation"]], ops, ctx, session, as_json)
    if tied:
        names = ", ".join(m.op.name for m in tied)
        raise WiError("ambiguous", "That could mean more than one query: " + names + ".",
                      "Be more specific, for example: " + " · ".join(m.op.examples[0] for m in tied if m.op.examples),
                      NO_ANSWER)
    if not found:
        near = intent.nearest(question, ops)
        hint = ("Closest: " + " · ".join(near) + "\n" if near else "") + "wi queries lists everything wi can answer."
        raise WiError("no_match", "No known query matches that question.", hint, NO_ANSWER)

    op = found.op
    values = op.validate(found.args)
    if args.show_command:
        commands = op.commands(values)
        result = {"heading": [op.source, "underlying command"], "commands": commands}
        style = render.style_for(sys.stdout)
        text = render.heading(result["heading"], style) + "\n\n" + (
            command_text(commands, style) or style.dim("This query reads files directly."))
        emit(envelope(op.name, result, (), None, {"args": values, "method": method, "source": op.source}), as_json, text)
        return OK
    if op.permission != "read":
        raise WiError("not_permitted", f"{op.name} is not a read-only query and cannot run from a question.", "", USAGE)
    if not config.enabled(cfg, op.name):
        would = "\n".join("It would run: " + shlex.join(c) for c in op.commands(values))
        raise WiError("not_enabled", f"{op.name} ({op.purpose}) is not enabled.",
                      f"Enable it with: wi enable {op.name}\n{would}".strip(), UNAVAILABLE)
    return execute(op, values, method, ctx, session, as_json)


def assisted(question, ops, cfg, think, ctx):
    """Optional local models choose a catalog entry. Their output is validated like any other input."""
    from wi import semantic
    if cfg["embedding_socket"]:
        if found := semantic.embedding_match(question, ops, cfg["embedding_socket"], ctx):
            return found, "embedding"
    if think:
        return semantic.ollama_match(question, ops, cfg, ctx), "ollama"
    return None, "rules"


def run(argv, prog="query"):
    args = parser(prog).parse_args(argv)
    try:
        return answer(args)
    except WiError as error:
        return fail("query", error, args.json)
