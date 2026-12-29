"""Recent commits and uncommitted changes of the repository in the current directory."""
import os
import re

from wi.queries.system import plural
from wi.registry import Arg, Operation
from wi.result import FAILURE, USAGE, WiError

# Plain log and status only: no pager, no signature check (runs gpg), no fsmonitor hook, no index lock.
GIT = ["git", "--no-optional-locks", "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.pager=cat",
       "-c", "log.showSignature=false"]
SINCE = r"today|yesterday|last week|last month|\d{1,3} (?:hours?|days?|weeks?)"
FIXED = {"today": "midnight", "yesterday": "yesterday.midnight", "last week": "1.week.ago", "last month": "1.month.ago"}
LOG_FORMAT = "--pretty=format:%h%x09%ad%x09%an%x09%s"
SUBJECT = 70


def since_words(question):
    """Reduce free words to one phrase of the closed vocabulary. No span means yesterday; an unknown one is refused."""
    if hit := re.search(r"\b(?:last|past|previous) (\d{1,3}) (hour|day|week)s?\b|\b(\d{1,3}) (hour|day|week)s? ago\b", question):
        number, unit = (hit.group(1), hit.group(2)) if hit.group(1) else (hit.group(3), hit.group(4))
        return {"since": f"{int(number)} {unit}{'' if int(number) == 1 else 's'}"}
    if re.search(r"\d|\byears?\b|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", question):
        return {"since": "unsupported"}
    for words, value in (("week", "last week"), ("month", "last month"), ("today", "today"), ("yesterday", "yesterday")):
        if re.search(rf"\b{words}\b", question):
            return {"since": value}
    return {"since": "unsupported" if re.search(r"\bsince\b", question) else "yesterday"}


def git_since(value):
    """The only text that reaches git: a fixed string built from the vocabulary, or an error."""
    if value in FIXED:
        return "--since=" + FIXED[value]
    hit = re.fullmatch(r"([1-9]\d{0,2}) (hour|day|week)s?", value)
    if not hit:
        raise WiError("invalid_argument", "That time span is not supported.",
                      "Use today, yesterday, last week, last month or a number of hours, days or weeks.", USAGE)
    return f"--since={hit.group(1)}.{hit.group(2)}s.ago"


def run(args, ctx):
    since = args["since"]
    flag = git_since(since)
    top = ctx.run(GIT + ["rev-parse", "--show-toplevel"], timeout=10)
    if top.returncode != 0 or not top.stdout.strip():
        why = "Git does not trust this directory's owner." if "dubious ownership" in top.stderr else \
            "This directory is not inside a git repository."
        raise WiError("not_a_repository", why, "Change into a repository first, then ask again.", USAGE)
    repo = os.path.basename(top.stdout.strip()) or "/"
    done = ctx.run(GIT + ["log", flag, "--no-merges", "--max-count=50", "--date=short", LOG_FORMAT], timeout=15)
    if done.returncode != 0 and "does not have any commits" not in done.stderr:
        raise WiError("failed", "git log failed: " + (done.stderr.strip().splitlines() or ["unknown error"])[0][:200], "", FAILURE)
    rows = []
    for line in done.stdout.splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            subject = parts[3] if len(parts[3]) <= SUBJECT else parts[3][:SUBJECT - 1] + "…"
            rows.append({"commit": parts[0], "date": parts[1], "author": parts[2], "subject": subject})
    status = ctx.run(GIT + ["status", "--porcelain=v1", "-uno"], timeout=15)
    changed = len(status.stdout.splitlines()) if status.returncode == 0 else None
    label = since if since in FIXED else since + " ago"
    heading = ["Git", repo, f"{plural(len(rows), 'commit')} since {label}"]
    if changed is not None:
        heading.append(plural(changed, "uncommitted file") if changed else "working tree clean")
    notes = ["Merge commits are left out. Showing at most 50."] if len(rows) == 50 else []
    return {"heading": heading,
            "columns": [{"key": k, "label": k.upper()} for k in ("commit", "date", "author", "subject")],
            "rows": rows, "empty": f"No commits since {label}.", "uncommitted": changed, "notes": notes}


OPERATIONS = (
    Operation("git.changes", "Show recent commits and uncommitted changes in the current repository.", "Git", run,
              args=(Arg("since", "str", "yesterday", pattern=SINCE, help="today, yesterday, last week, last month, or N hours, days or weeks."),),
              patterns=(
                  r"\bgit (?:changes|log|history|commits|activity)\b",
                  r"\b(?:changed|changes|commits?|history|activity) (?:in|on|for|of) (?:this |the |my )?(?:git|repo|repository)\b",
                  r"\bwhat (?:did i|have i|was) (?:commit|committed)\b",
                  r"\b(?:recent|latest|last) (?:git )?commits\b",
                  r"\bcommits? (?:since|from|today|yesterday|this week|last week)\b"),
              defaults=since_words,
              examples=("what changed in git since yesterday", "recent commits"),
              command=lambda a: [GIT + ["log", git_since(a["since"]), "--no-merges", "--max-count=50", "--date=short", LOG_FORMAT],
                                 GIT + ["status", "--porcelain=v1", "-uno"]],
              target=lambda a, ctx: ctx.cwd),
)
