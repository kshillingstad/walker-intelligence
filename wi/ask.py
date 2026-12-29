"""One question in, one displayable answer out. Shared by the desktop ask panel and anything else
that wants an answer as data instead of terminal output."""
import os
import subprocess

from wi import assistant, config, intent, registry, render
from wi.result import WiError

OUTPUT_LIMIT = 256 * 1024
EFFECTS = {"read": "Reads only", "change": "Changes the system", "unknown": "Review before running"}


def message(title, detail="", code=""):
    return {"kind": "message", "title": title, "detail": detail, "code": code}


def answer(text, ctx=None, env=None, ask=None, summarize=True):
    """Return a dict with kind result, draft or message. Never raises for an ordinary failure, never runs a draft."""
    env = os.environ if env is None else env
    question = intent.normalize(text)
    if not question:
        return message("Ask a question about this computer", "For example: what containers are up?")
    ops, cfg = registry.load(), config.load(env)
    ctx = ctx or registry.Ctx()
    try:
        decision = assistant.interpret(question, ops, cfg, ctx, ask=ask)
        if decision.kind == "draft":
            return {"kind": "draft", "command": decision.command, "explanation": decision.explanation,
                    "effect": decision.effect, "effect_label": EFFECTS[decision.effect], "warnings": ctx.warnings}
        if decision.kind == "ambiguous":
            return message("That could mean more than one thing",
                           " · ".join(m.op.examples[0] for m in decision.tied if m.op.examples), "ambiguous")
        if decision.kind != "query":
            near = intent.nearest(question, ops)
            return message(decision.reason or "I don't have a way to answer that",
                           ("Try: " + " · ".join(near)) if near else "", decision.code or "no_match")
        op = decision.op
        if not config.enabled(cfg, op.name):
            return message(f"{op.purpose.rstrip('.')} is turned off",
                           f"Enable the {op.name} query to let this run without asking.", "not_enabled")
        result = op.run(op.validate(decision.args), ctx)
    except WiError as error:
        return message(error.message, error.hint, error.code)
    plain = (op.render or render.render_result)(result, render.Style(False, 100))
    heading, _, body = plain.partition("\n")
    summary = ""
    if summarize and not config.paused(cfg) and (ask or (assistant.configured(cfg) and cfg.get("ollama_auto"))):
        summary = assistant.summarize(question, result, ask or assistant.provider(cfg))
    return {"kind": "result", "operation": op.name, "source": op.source, "method": decision.method, "heading": heading,
            "body": body.strip("\n"), "summary": summary, "result": result, "warnings": ctx.warnings,
            "commands": ctx.commands or op.commands(op.validate(decision.args))}


def run_reviewed(command, cwd=None, timeout=30):
    """Run command text the user has just read and approved. Returns (exit status, cleaned output).

    This is the only place generated text reaches a shell, and only on an explicit action for that exact text.
    Anything that needs a password or a terminal is declined so it cannot hang unseen.
    """
    command = command.strip()
    if not command:
        return 2, "Nothing to run."
    if assistant.CHANGERS.search(command) and any(w in command.split() for w in ("sudo", "doas", "su")):
        return 2, "This needs a password. Copy it and run it in a terminal."
    try:
        done = subprocess.run(["sh", "-c", command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=timeout, cwd=cwd or os.path.expanduser("~"), check=False)
    except subprocess.TimeoutExpired as slow:
        partial = (slow.stdout or b"")[:OUTPUT_LIMIT].decode("utf-8", "replace")
        return 124, render.clean(partial) + f"\n(stopped after {timeout} seconds)"
    except OSError as error:
        return 127, f"Could not start a shell: {error.strerror}"
    text = done.stdout[:OUTPUT_LIMIT].decode("utf-8", "replace")
    if len(done.stdout) > OUTPUT_LIMIT:
        text += "\n(output truncated)"
    return done.returncode, render.clean(text).rstrip("\n") or "(no output)"
