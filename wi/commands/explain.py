"""wi explain: read a piped log or one file and say what failed, with the lines that show it."""
import argparse
import re
import sys
from textwrap import fill

from core import understand
from wi import config, logs, render
from wi.result import FAILURE, NO_ANSWER, OK, UNAVAILABLE, USAGE, WiError, emit, envelope, fail

EPILOG = """\
examples:
  nix build 2>&1 | wi explain
  journalctl --user -u example.service | wi explain
  cargo test 2>&1 | wi explain --json
  wi explain build.log        ("-" reads stdin)

Capture stderr too (2>&1 |): most tools print their errors there. The pipeline's exit status is wi's,
not the build's; use `set -o pipefail` (bash, zsh) or ${pipestatus[1]} in zsh to keep the build's status.
Secrets are redacted before anything is shown. Nothing is stored; no network or model is used unless --deep.
Exit status: 0 explanation (including success), 1 no input or nothing to point at, 2 invalid input or usage,
3 --deep requested but local Ollama is not configured, 4 operational failure."""

MAX_BLOCKS, MAX_BLOCK_LINES, DEEP_CHARS = 3, 6, 3200

HOT = re.compile(r"error|fail|panic|denied|refused|not found|no such|no space|timed out|could not|traceback|warn|deprecat|"
                 r"pass|finish|succe|done|exit|missing|undefined|does not|infinite|syntax|mismatch|exception|fatal|"
                 r"killed|status=|disk full|ENOSPC|EACCES|ECONNREFUSED|^\s*/nix/store/\S+$|cannot|unable|recursion", re.I)
JOURNAL = re.compile(r"^(?:(?:[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d|\d{4}-\d\d-\d\d[T ][\d:.,+-]+Z?) \S+ [\w@.\\/-]+(?:\[\d+\])?: "
                     r"|[\w@.\\/-]+\[\d+\]: )")
LOC = re.compile(r"(?<![\w./+@-])([\w./+@-]*[\w+@-]\.[A-Za-z]\w{0,7}:\d+(?::\d+)?)(?![\w])")
NIX_ERR = re.compile(r"\berror:\s*(undefined variable|attribute .+ missing|infinite recursion|syntax error|cannot coerce|"
                     r"assertion .+ failed|the option .+ does not exist|a definition for option|hash mismatch|"
                     r"flake .+ does not provide attribute|path .+ does not exist|.+ is not of type|"
                     r"function .+ called (?:without|with)|value is .+ while)", re.I)
NIX_AT = re.compile(r"^\s*at (\S+?:\d+:\d+):?\s*$")
NIX_BUILD = re.compile(r"builder for '(/nix/store/[0-9a-z]{32}-[\w+.?=-]+\.drv)' failed with exit code (\d+)")
NIX_LOG = re.compile(r"nix log (/nix/store/[0-9a-z]{32}-[\w+.?=-]+\.drv)")
RUST_ERR = re.compile(r"^error(?:\[(E\d{4})\])?: (?!could not compile|aborting)(.+)$")
RUST_ARROW = re.compile(r"^\s*--> (\S+?:\d+:\d+)")
RUST_FAILED_TEST = re.compile(r"^test ([\w:]+) \.\.\. FAILED")
RUST_RESULT = re.compile(r"test result: FAILED\. (\d+) passed; (\d+) failed")
PANIC = re.compile(r"panicked at (?:'(.*)', )?([^\s:'\"]+:\d+(?::\d+)?)")
FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+)')
CHAIN = re.compile(r"During handling of the above exception|direct cause of the following exception")
UNIT = re.compile(r"(?<![\w@.\\-])([\w@.\\:-]{1,100}\.(?:service|socket|timer|mount))\b")
SYSTEMD = re.compile(r"Failed with result '([\w-]+)'|Main process exited, code=(\w+), status=(\w+)(?:/(\w+))?|"
                     r"Failed to start |entered failed state|start request repeated too quickly")
EXIT = re.compile(r"\bexit(?:ed)?(?: with)?\s+(?:status|code)\s*[:=]?\s*[1-9]\d*|returned non-zero exit status|"
                  r"process completed with exit code [1-9]|\bcommand failed\b|\*\*\*.*\berror [1-9]|\bfailed with exit code", re.I)
WARNING = re.compile(r"\bwarning\b\s*[:\[]|\bdeprecat(?:ed|ion)\b", re.I)
NOT_FAILURE = re.compile(r"^\s*(?:warning|note|info|debug|trace)\b", re.I)
SUCCESS = re.compile(r"\b(?:build succeeded|built successfully|successfully (?:built|installed|completed)|test result: ok|"
                     r"all (?:tests|checks) passed|completed successfully|\d+ passed; 0 failed|\d+ tests? passed|"
                     r"exit(?:ed)?(?: with)? (?:status|code) 0\b)|^\s*finished\b.*\btarget|^\s*/nix/store/[0-9a-z]{32}-\S+\s*$|^done\.?$", re.I)
SAFE_NAME = re.compile(r"[\w.+@:\\-]{1,80}")
# DIAGNOSTICS entries below this index name a specific cause; the rest are generic build or error lines.
SPECIFIC_DIAG = 5
DIAGNOSTIC_RULES = [re.compile(rule[0], re.I) for rule in understand.DIAGNOSTICS]


def body(line):
    return JOURNAL.sub("", line, 1)


def quote(text, width=100):
    return "“" + understand.brief(render.clean(text, True).strip(), width) + "”"


def name(value):
    return value if value and SAFE_NAME.fullmatch(value) else ""


def at(loc):
    return f" at {loc}" if loc else ""


def first_loc(lines, start, end):
    for line in lines[start:end + 1]:
        if m := LOC.search(line):
            return m[1]
    return None


def span(log, start, end):
    """Clamp to one contiguous run, trim blank edges, and keep at most MAX_BLOCK_LINES."""
    lo, hi = log.bounds(start)
    start, end = max(lo, start), min(hi, end)
    while start < end and not log.lines[start].strip():
        start += 1
    while end > start and not log.lines[end].strip():
        end -= 1
    return start, min(end, start + MAX_BLOCK_LINES - 1)


# Each analyser returns dict(title, lead, cause, step, loc, span) for the line it was started on.

def nix_eval(log, i, m):
    lines, kind = log.lines, m[1].lower()
    end, loc = i, None
    for j in range(i + 1, min(i + 12, len(lines))):
        if at_m := NIX_AT.match(body(lines[j])):
            loc, end = at_m[1], j
            while end + 1 < len(lines) and end - i < 5 and re.match(r"^\s*\d+\|", lines[end + 1]):
                end += 1
            break
    message = re.sub(r"^.*?\berror:\s*", "", body(lines[i]), count=1).strip()
    var = re.search(r"undefined variable '([^']+)'", message)
    var = name(var[1]) if var else ""
    title, cause, step = "Nix evaluation failed", None, (
        f"Start at {loc} and read the evaluator message and the trace above it." if loc
        else "Re-run with --show-trace and read the evaluation trace.")
    if kind.startswith("undefined variable"):
        title = "Nix evaluation failed: undefined variable"
        if var:
            cause = f"{var} is used{at(loc)} but not defined in scope."
            step = f"Start at {loc} and check where {var} enters the scope." if loc else f"Check where {var} should enter the scope."
    elif "missing" in kind:
        title, cause = "Nix evaluation failed: missing attribute", "An attribute set does not contain the attribute that was requested."
        step = f"Start at {loc} and compare the attribute name with the set it is read from." if loc else \
            "Check the attribute name against the set it is read from."
    elif "does not provide attribute" in kind:
        title, cause = "Nix flake output not found", "The flake does not define an output with that name for this system."
        step = "Check the attribute's spelling and that the flake exposes it for your system."
    elif "option" in kind:
        title, cause = "Nix option problem", "The configuration sets or reads an option that the module system does not define."
        step = "Check the option's spelling and that the module defining it is imported."
    elif "hash mismatch" in kind:
        title, cause = "Nix fixed-output hash mismatch", "The downloaded source differs from the hash pinned in the expression."
        step = "Compare the specified and got hashes shown, and confirm the source change is intended."
    elif "infinite recursion" in kind:
        title = "Nix evaluation failed: infinite recursion"
        step = f"Start at {loc} and look for a value that refers to itself." if loc else "Re-run with --show-trace to see the cycle."
    elif "syntax" in kind:
        title = "Nix syntax error"
        step = f"Start at {loc} and check the brackets, semicolons and quotes just before it." if loc else step
    return dict(title=title, lead=f"The Nix evaluator reported {quote(message, 110)}.", cause=cause, step=step,
                loc=loc, span=(i, end))


def python_error(log, i):
    lines, n = log.lines, len(log.lines)
    frame = exc = None
    while True:
        j, frame = i + 1, frame
        while j < n and j - i < 500:
            b = body(lines[j])
            if m := FRAME.match(b):
                frame = (j, m)
            elif not (b[:1] in (" ", "\t") or not b.strip()):
                break
            j += 1
        exc = j
        # A chained traceback ends in the exception that finally escaped, which is the one to report.
        nxt = next((k for k in range(exc + 1, min(exc + 5, n)) if CHAIN.search(lines[k])), None)
        again = next((k for k in range(nxt + 1, min(nxt + 5, n)) if "Traceback (most recent" in lines[k]), None) if nxt else None
        if again is None or exc >= n:
            break
        i = again
    exc = min(exc, n - 1)
    text = body(lines[exc]).strip()
    m = re.match(r"([\w.]+)(?::\s*(.*))?$", text)
    kind, msg = (m[1], m[2] or "") if m else ("exception", text)
    loc = f"{frame[1][1]}:{frame[1][2]}" if frame else None
    cause = step = None
    mod = re.search(r"No module named '([\w.]+)'", msg)
    if mod and name(mod[1]):
        cause = f"The module {mod[1]} is not available to the Python that ran this."
        step = f"Check which Python environment ran the command and whether it provides {mod[1]}."
    elif loc:
        step = f"Open {loc} and check what the code does just before that line."
    return dict(title=f"Python exception: {name(kind) or 'error'}",
                lead=f"The program stopped with an uncaught {name(kind) or 'exception'}" + (f": {quote(msg, 110)}." if msg else "."),
                cause=cause, step=step or "Read the lines above the exception for the call that raised it.",
                loc=loc, span=(max(frame[0] if frame else exc, exc - 4), exc))


def rust_compile(log, i, m, arrow):
    lines = log.lines
    code, message = m[1], m[2].strip()
    loc = RUST_ARROW.match(lines[arrow])[1]
    cause = {"E0308": "A value's type does not match what the code expects.",
             "E0425": "A name is used that is not defined in this scope.",
             "E0382": "A value is used after it was moved."}.get(code)
    return dict(title="Rust compile error" + (f" {code}" if code else ""), lead=f"rustc rejected the code: {quote(message, 110)}.",
                cause=(cause + f" See {loc}.") if cause else None,
                step=f"Start at {loc} and read the compiler's note under the message.", loc=loc,
                span=(i, arrow + 4))


def rust_test(log, hits):
    lines, i = log.lines, min(hits.values())
    panic = hits.get("panic")
    loc = msg = None
    if panic is not None:
        pm = PANIC.search(lines[panic])
        loc, msg = pm[2], pm[1]
        if msg is None and panic + 1 < len(lines):
            msg = lines[panic + 1].strip()
    tf = RUST_FAILED_TEST.match(lines[hits["test"]]) if "test" in hits else None
    result = RUST_RESULT.search(lines[hits["result"]]) if "result" in hits else None
    counts = f" ({result[1]} passed, {result[2]} failed)" if result else ""
    test = name(tf[1]) if tf else ""
    in_test = bool(tf or result)
    title = "Rust test failed" + (f": {test}" if test else "") if in_test else "Rust program panicked"
    lead = ("cargo test reports a failing test" + counts + ("." if not msg else f": {quote(msg, 110)}.")) if in_test else \
        f"The program panicked: {quote(msg or 'no message', 110)}."
    step = f"Start at {loc} and compare the values or condition the failing check reports." if loc else \
        "Open the failures section of the test output and read the first failing test."
    return dict(title=title, lead=lead, cause=None, step=step, loc=loc, span=(panic if panic is not None else i, (panic if panic is not None else i) + 1),
                extra=[hits[k] for k in ("test", "result") if k in hits])


def nix_build(log, i, m):
    lines, drv = log.lines, m[1]
    pname = re.sub(r"^[0-9a-z]{32}-|\.drv$", "", drv.rsplit("/", 1)[-1])
    shown = next((lines[j] for j in range(i + 1, min(i + 8, len(lines))) if NIX_LOG.search(lines[j])), None)
    cmd = NIX_LOG.search(shown)[0] if shown else None
    last = None
    for j in range(i + 1, min(i + 40, len(lines))):          # the "last N log lines" nix prints under the failure
        if lines[j].startswith(">") and re.search(r"error|fail|not found|undefined", lines[j], re.I):
            last = j
    lead = f"The build of {pname} failed with exit code {m[2]}."
    step = (f"Run {cmd} to read the full build log, then look for the first error above the exit status."
            if cmd else "Read the build log above this line for the first error before the exit status.")
    if last is not None:
        lead += f" The last build output says {quote(lines[last].lstrip('> '), 100)}."
    return dict(title="Nix build failed", lead=lead, cause=None, step=step, loc=first_loc(lines, i, i + 12) if last else None,
                span=(i, i), extra=[last] if last is not None else [])


SYSTEMD_CAUSES = {"203": "systemd could not execute the unit's configured command: the binary is missing, not executable or not allowed.",
                  "217": "systemd could not switch to the user the unit is configured to run as.",
                  "200": "systemd could not enter the unit's configured working directory.",
                  "9": "The process was killed by a signal, often the out-of-memory killer or a manual stop."}


def systemd_failure(log, i, last):
    lines = log.lines
    window = [body(lines[j]) for j in range(max(0, i - 2), min(last + 3, len(lines)))]
    text = "\n".join(window)
    unit = next((name(m[1]) for m in UNIT.finditer(text) if name(m[1])), "")
    status = re.search(r"code=(\w+), status=(\w+)(?:/(\w+))?", text)
    result = re.search(r"Failed with result '([\w-]+)'", text)
    what = []
    if status:
        verb = "exited with" if status[1] == "exited" else f"ended ({status[1]}) with"
        what.append(f"its main process {verb} status {status[2]}" + (f"/{status[3]}" if status[3] else ""))
    elif "start request repeated too quickly" in text:
        what.append("it was restarted too often and systemd stopped retrying")
    else:
        what.append("systemd marked it failed")
    if result:
        what.append(f"result '{result[1]}'")
    cause = SYSTEMD_CAUSES.get(status[2]) if status else None
    if "repeated too quickly" in text:
        cause = "The unit kept failing right after it started, so systemd stopped restarting it."
    step = (f"Read what {unit} logged just before this failure; the application's own error is usually there."
            if unit else "Read what the service logged just before this failure; the application's own error is usually there.")
    return dict(title="systemd unit failed" + (f": {unit}" if unit else ""),
                lead=f"{unit or 'A unit'} stopped: " + ", ".join(what) + ".", cause=cause, step=step, loc=None,
                span=(i, max(i, min(last, i + 5))))


def diagnostic(log, i, idx):
    """Delegate to core.understand for the common messages it already words well."""
    window = log.lines[i:i + 4]
    found = understand.summarize("\n".join(window))
    loc = first_loc(log.lines, i, i + 4)
    step = found["next_step"] if loc else re.sub(r"^Start at \S+\. ", "", found["next_step"])
    return dict(title=found["title"], lead=found["summary"], cause=None, step=step, loc=loc,
                span=(i, i + (1 if loc and len(window) > 1 and loc in window[1] else 0)))


def exit_status(log, i):
    return dict(title="Command failed", lead=f"The output reports a non-zero exit: {quote(log.lines[i], 110)}.", cause=None,
                step="Read the lines above this one for the first error; the exit status only says that something failed.",
                loc=None, span=(i, i))


def scan(log):
    """One pass: first hit per family, plus every generic failure line, warnings and success markers."""
    found, generic, warns, success = {}, [], [], []
    lines = log.lines
    for i, line in enumerate(lines):
        if not HOT.search(line):
            continue
        b = body(line)
        calm = bool(NOT_FAILURE.match(b))
        if WARNING.search(b):
            warns.append(i)
        if SUCCESS.search(b):
            success.append(i)
        if calm:
            continue
        if "Traceback (most recent call last)" in b:
            found.setdefault("python", i)
        elif m := NIX_ERR.search(b):
            found.setdefault("nix_eval", (i, m))
        elif (m := RUST_ERR.match(b)) and (arrow := next((j for j in range(i + 1, min(i + 5, len(lines)))
                                                          if RUST_ARROW.match(lines[j])), None)):
            found.setdefault("rust_compile", (i, m, arrow))
        elif "panicked at" in b:
            found.setdefault("rust_test", {}).setdefault("panic", i)
        elif RUST_FAILED_TEST.match(b):
            found.setdefault("rust_test", {}).setdefault("test", i)
        elif RUST_RESULT.search(b):
            found.setdefault("rust_test", {}).setdefault("result", i)
        elif m := NIX_BUILD.search(b):
            found.setdefault("nix_build", (i, m))
            generic.append(i)
        elif SYSTEMD.search(b):
            found.setdefault("systemd", [i, i])[1] = i
            generic.append(i)
        else:
            for idx, pattern in enumerate(DIAGNOSTIC_RULES):
                if pattern.search(b):
                    found.setdefault(f"diag{idx}", (i, idx))
                    if idx >= SPECIFIC_DIAG:
                        generic.append(i)
                    break
            else:
                if EXIT.search(b):
                    found.setdefault("exit", i)
                    generic.append(i)
    return found, generic, warns, success


def first_index(family, value):
    if family in ("python", "exit"):
        return value
    if family == "rust_test":
        return min(value.values())
    return value[0]


def analyse(log):
    found, generic, warns, success = scan(log)
    last_ok = success[-1] if success else -1
    specific, plain = [], []
    for fam, value in found.items():
        idx = first_index(fam, value)
        if fam.startswith("diag") and value[1] >= SPECIFIC_DIAG or fam in ("nix_build", "systemd", "exit"):
            if idx > last_ok:
                plain.append((idx, fam))
        else:
            specific.append((idx, fam))
    pick = min(specific) if specific else min(plain) if plain else None
    if pick is None:
        return quiet(log, warns, success)
    idx, fam = pick
    value = found[fam]
    if fam == "python":
        f = python_error(log, idx)
    elif fam == "nix_eval":
        f = nix_eval(log, *value)
    elif fam == "rust_compile":
        f = rust_compile(log, *value)
    elif fam == "rust_test":
        f = rust_test(log, value)
    elif fam == "nix_build":
        f = nix_build(log, *value)
    elif fam == "systemd":
        f = systemd_failure(log, *value)
    elif fam == "exit":
        f = exit_status(log, idx)
    else:
        f = diagnostic(log, *value)
    f["outcome"] = "failure"
    f["span"] = span(log, *f["span"])
    spans = [f["span"]] + [span(log, k, k) for k in f.get("extra", [])]
    later = [g for g in generic if g > f["span"][1]]
    for g in (later[:1] + later[-1:]):
        spans.append(span(log, g, g))
    f["blocks"] = spans
    return f


def quiet(log, warns, success):
    lines = log.lines
    if warns or success:
        marker = success[-1] if success else None
        spans = ([span(log, warns[0], warns[0])] if warns else []) + ([span(log, marker, marker)] if marker is not None else [])
        if warns:
            plural = "s" if len(warns) > 1 else ""
            lead = f"No errors were found, but the output has {len(warns)} warning{plural}. The first reads {quote(lines[warns[0]], 110)}."
            lead += " The output also reports success." if marker is not None else " No final success marker was found."
            return dict(outcome="warning", title="Completed with warnings" if marker is not None else "Warnings only, no errors found",
                        lead=lead, cause=None, loc=first_loc(lines, warns[0], warns[0]), blocks=spans,
                        step="Check whether the first warning affects what you rely on before changing anything.")
        return dict(outcome="success", title="Completed successfully", cause=None, loc=None, blocks=spans,
                    lead=f"No errors were found and the output reports success: {quote(lines[marker], 110)}.",
                    step="Nothing in this output needs fixing. If something still misbehaves, capture the output of that step.")
    tail = [i for i, line in enumerate(lines) if line.strip()][-MAX_BLOCK_LINES:]
    return dict(outcome="uncertain", title="No error or result found", cause=None, loc=None,
                lead=f"{log.total_lines:,} lines were read, but none matches a known error, warning or success pattern.",
                step="Capture more of the output, including stderr (some-command 2>&1 | wi explain), or the lines just before the failure.",
                blocks=[(tail[0], tail[-1])] if tail else [])


def evidence(log, blocks):
    """Primary block first; drop blocks that overlap one already chosen; show them in file order."""
    chosen = []
    for a, b in blocks:
        if all(b < c or a > d for c, d in chosen) and len(chosen) < MAX_BLOCKS:
            chosen.append((a, b))
    return [{"id": f"e{n}", "source": log.source, "lines": [log.number(a), log.number(b)],
             "text": "\n".join(log.lines[a:b + 1])} for n, (a, b) in enumerate(sorted(chosen), 1)]


def build(log):
    f = analyse(log)
    ev = evidence(log, f["blocks"])
    return {"title": render.clean(f["title"], True), "summary": render.clean(f["lead"], True), "outcome": f["outcome"],
            "likely_cause": render.clean(f["cause"], True) if f["cause"] else None, "next_step": render.clean(f["step"], True),
            "location": f["loc"], "evidence": ev, "method": "rules", "input": log.as_input()}


def excerpt(result):
    return "\n".join(e["text"] for e in result["evidence"])[:DEEP_CHARS]


def deepen(result):
    """Ask the local model about the redacted excerpt only. Its answer is untrusted text."""
    cfg = config.load()
    if not cfg["ollama_port"] or not cfg["ollama_model"]:
        raise WiError("ollama_not_configured", "--deep needs a local Ollama model, and none is configured.",
                      "Set ollama_port and ollama_model in the wi config, or WI_OLLAMA_PORT and WI_OLLAMA_MODEL.", UNAVAILABLE)
    try:
        from providers import ollama
    except ImportError:
        raise WiError("ollama_unavailable", "The local Ollama provider is not installed with this wi.", "", UNAVAILABLE) from None
    try:
        answer = ollama.refine(cfg["ollama_port"], cfg["ollama_model"], excerpt(result))
    except ValueError as exc:
        raise WiError("deep_failed", "The local model could not refine this: " + render.clean(str(exc), True)[:200],
                      "The rules result above still stands.", FAILURE) from None
    return {key: render.clean(answer[key], True) for key in ("title", "summary", "next_step")}


def text(result, style):
    wrap = min(style.width, 100)
    pad = " " * 14

    def prose(label, value):
        body_text = fill(render.clean(value, True), width=wrap, initial_indent="", subsequent_indent=pad)
        return style.dim(f"{label:<14}") + body_text

    out = [style.bold(render.clean(result["title"], True)), "", fill(render.clean(result["summary"], True), width=wrap)]
    if result["likely_cause"]:
        out.append(prose("Likely cause", result["likely_cause"]))
    if result["location"]:
        out.append(prose("Location", result["location"]))
    out.append(prose("Next step", result["next_step"]))
    if deep := result.get("deep"):
        out += ["", style.bold("Deeper reading") + style.dim(" (local model, unverified)"),
                fill(deep["title"] + ". " + deep["summary"], width=wrap), prose("Next step", deep["next_step"])]
    if result["evidence"]:
        top = max(e["lines"][1] for e in result["evidence"])
        size = len(str(top))
        out += ["", style.bold("Evidence") + style.dim(" · " + render.clean(result["evidence"][0]["source"], True))]
        for n, block in enumerate(result["evidence"]):
            if n:
                out.append(style.dim(" " * (size + 1) + "⋮"))
            for number, line in enumerate(block["text"].split("\n"), block["lines"][0]):
                shown = render.clean(line).rstrip()
                room = max(20, wrap - size - 5)
                if len(shown) > room:
                    shown = shown[:room - 1] + "…"
                out.append("  " + style.dim(f"{number:>{size}} │ ") + shown)
    return "\n".join(out)


def parser():
    p = argparse.ArgumentParser(prog="wi explain", description="Explain a piped log or one file: what failed, the evidence and "
                                "one next check. Read-only; nothing is run, stored or sent. Likely secrets are "
                                "replaced before output; that is best effort, so check before sharing.", epilog=EPILOG,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", nargs="?", help="a log file; omit or use - to read standard input")
    p.add_argument("--json", action="store_true", help="print one JSON value instead of text")
    p.add_argument("--deep", action="store_true", help="also ask the configured local Ollama model (explicit, redacted excerpt only)")
    return p


def run(argv, prog="explain"):
    args = parser().parse_args(argv)
    try:
        if args.file and args.file != "-":
            log = logs.load_file(args.file)
        else:
            stdin = sys.stdin
            if stdin.isatty():
                raise WiError("no_input", "Nothing was piped in.", "Pipe a command's output: nix build 2>&1 | wi explain\n"
                              "or name a file: wi explain build.log", USAGE)
            buffer = getattr(stdin, "buffer", None)
            if buffer is None:
                import io
                buffer = io.BytesIO(stdin.read().encode("utf-8", "replace"))
            log = logs.load(buffer, "stdin")
    except WiError as error:
        return fail("explain", error, args.json)
    result = build(log)
    warnings, error = log.warnings(), None
    if args.deep:
        try:
            result["deep"], result["method"] = deepen(result), "rules+ollama"
        except WiError as exc:
            error = exc
    style = render.style_for(sys.stdout)
    emit(envelope("explain", result, warnings, error), args.json, text(result, style))
    return error.exit if error else NO_ANSWER if result["outcome"] == "uncertain" else OK
