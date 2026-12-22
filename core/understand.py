"""Explain visible text with local rules. Captured text is evidence, never a command."""
import re
from textwrap import shorten


# Specific diagnostics take precedence over generic exit codes and stack frames.
DIAGNOSTICS = (
    (r"\b(?:permission denied|access denied|operation not permitted|EACCES)\b",
     "Access denied", "The operation was blocked by a permission check.",
     "Check which account ran the operation and its access to the named resource."),
    (r"\b(?:no space left on device|disk full|ENOSPC)\b",
     "Storage limit reached", "The write could not finish because storage was unavailable.",
     "Check free space and inode usage on the filesystem containing the target."),
    (r"\b(?:connection refused|timed out|could not resolve host|ECONNREFUSED)\b",
     "Connection problem", "The output reports a failed connection attempt.",
     "Verify the hostname and port, then check whether the target service is listening."),
    (r"\b(?:command not found|no such file or directory|no module named|module not found)\b",
     "Missing dependency or path", "A referenced command, file or module could not be found.",
     "Check the spelling and location in the same shell or development environment."),
    (r"\b(?:undefined variable|attribute .+ missing|option .+ does not exist|unrecognized option)\b",
     "Unknown name or option", "The configuration references a name the evaluator cannot resolve.",
     "Check the name and where it is defined at the reported source location."),
    (r"\b(?:build failed|failed to build|builder for .+ failed|compilation failed)\b",
     "Build failure", "The build output reports a failed step.",
     "Open the failed build log and look for the first error before the exit status."),
    (r"\b(?:error|fatal|panic)\s*:|\b\w+(?:Error|Exception):|\b[1-9]\d* failed\b|\bexited [1-9]\d*\b",
     "Error reported", "The visible output includes an error.",
     "Check the first diagnostic and the source location immediately around it."),
)
LOCATION = re.compile(r"\b[\w./-]+\.\w+:\d+(?::\d+)?\b")
CHROME = re.compile(r"^(?:https?://\S+|(?:file|edit|view|history|bookmarks|window|help|tools|go|run|terminal|"
                    r"new tab|back|forward|reload|search|share|copy|sign in|log in|menu|home|settings|"
                    r"explorer|navigation|outline|timeline|chat|[|·•])\s*)+$", re.I)
CODE = re.compile(r"^\s*(?:\d+\s+)?(?:def |class |fn |function |(?:const|let|var) \w+\s*=|"
                  r"(?:async )?def |import |from .+ import |\w+\s*=\s*[{\[])")
QUESTION = re.compile(r"\b(?:how|what|where|when|why|who|which|can|should|could|would|do|is|are)\b.+\?", re.I)


def brief(line, width=140):
    return shorten(line, width=width, placeholder="…") if " " in line else line[:width]


def summarize(text, app=""):
    """Return UI-ready strings and at most two verbatim lines supporting the interpretation."""
    lines = []
    for raw in text.splitlines():
        clean = " ".join(raw.split()).strip(" |•·")
        if re.search(r"\w{3}", clean) and not CHROME.fullmatch(clean):
            lines.append((clean, raw))
    if not lines:
        return dict(title="Too little readable text", summary="There is no clear sentence or diagnostic here.",
                    next_step="Zoom in or capture a smaller region around the text.",
                    evidence="", query="")

    def find(pattern):
        return next((row for row in lines if re.search(pattern, row[0], re.I)), None)

    def report(title, summary, step, row, other=None):
        evidence = [row[1]]
        if other and other[1] != row[1]:
            evidence.append(other[1])
        return dict(title=title, summary=summary, next_step=step,
                    evidence="\n".join(evidence), query=brief(row[0], 110))

    nix = find(r"\b(?:nix(?:os)?(?:-rebuild)?|flake\.nix)\b|/nix/store/")
    location = next((row for row in lines if LOCATION.search(row[0])), None)
    for pattern, title, description, step in DIAGNOSTICS:
        if row := find(pattern):
            if nix and title == "Build failure":
                title = "Nix build failed"
                step = "Use nix log with the failed derivation path to locate the first failing step."
            if location:
                step = "Start at " + LOCATION.search(location[0])[0] + ". " + step.replace(" at the reported source location", "")
            return report(title, f"{description} “{brief(row[0], 104)}”", step, row, location or nix)

    for pattern, title, description, step in (
        (r"\b(?:warning|warn|deprecated)\s*:|\bis deprecated\b",
         "Warning to review", "The visible warning reads",
         "Check whether the warning affects the feature you use before changing the configuration."),
        (r"\b(?:all (?:tests|checks) passed|[1-9]\d* passed|build succeeded|built successfully)\b",
         "Successful result", "The visible status reports",
         "Check for skipped items and confirm the result covers the change you made."),
        (r"\b(?:todo|action item|next step|decision needed)\s*:|^\[ \]",
         "Open task", "The text flags a follow-up",
         "Confirm who owns this task and what would count as complete."),
        (r"\b(?:decision|agreed|resolved)\s*:|\bwe decided\b",
         "Decision recorded", "The text records a decision",
         "Check who will carry it out and whether the decision needs to be saved."),
    ):
        if row := find(pattern):
            return report(title, f"{description} “{brief(row[0])}”", step, row)

    if question := next((row for row in lines if QUESTION.search(row[0])), None):
        return report("Question on screen", f"“{brief(QUESTION.search(question[0])[0])}”",
                      "Search memory for this question and compare earlier answers before replying.", question)

    if code := next((row for row in lines if CODE.search(row[0])), None):
        return report("Source code", f"The visible code includes “{brief(code[0])}”.",
                      "Find references to this definition or import and check the nearest test.", code)

    if progress := find(r"\bbuilding (?:['/]|.*\.(?:drv|o)\b)|\bcopying path ['/]"):
        return report("Nix build output" if nix else "Build output",
                      f"The visible build step is “{brief(progress[0])}”. No final outcome is visible.",
                      "Check the final exit status before using the build output.", progress)

    # Favor an article heading and a nearby explanatory sentence over navigation labels.
    heading = next((r for r in lines if 8 <= len(r[0]) <= 78 and 2 <= len(r[0].split()) <= 12), lines[0])
    detail = next((r for r in lines if r != heading and len(r[0].split()) >= 6), None)
    title = brief(heading[0], 60)
    if detail:
        return report(title, brief(detail[0], 190),
                      f"Look up “{brief(heading[0], 65)}” in memory to compare it with earlier notes.",
                      heading, detail)
    return report("Visible text" + (f" in {app}" if app else ""), f"“{brief(heading[0])}”",
                  "Capture the surrounding paragraph or command output for more context.", heading)
