"""Map a question to a catalog entry with rules. The question is data; it is never executed."""
from dataclasses import dataclass
import re

LIMIT = 400
POLITE = re.compile(r"^(?:(?:hey|ok|okay|please|pls|so|and|now|then|also|just)[, ]+)*"
                    r"(?:(?:can|could|would|will) you (?:please )?|i(?: would|'d) like to |i want to |i need to |let me )?"
                    r"(?:please )?")
# An imperative that changes state. wi answers questions; it never performs these.
CHANGES = re.compile(r"^(?:stop|start|restart|reload|kill|terminate|remove|rm|delete|drop|prune|purge|wipe|"
                     r"install|uninstall|upgrade|update|reboot|shutdown|poweroff|enable|disable|mount|unmount|"
                     r"umount|format|chmod|chown|mv|move|rename|push|commit|merge|reset|revert|deploy|run|exec|"
                     r"execute|create|make|build|pull|clean|free up|fix)\b")
# Qualifiers no query can honour. Answering anyway would report on the wrong machine or directory.
ELSEWHERE = re.compile(r"\b(?:on|at|from|in|inside|for) (?:my |the |our |a )?(?:remote |other |another )?"
                       r"(?:hosts?|servers?|clusters?|vms?|nodes?|prod(?:uction)?|staging|kubernetes|k8s|pods?)\b"
                       r"|\b(?:over|via|through) ssh\b|\bremote(?:ly)?\b|\w@[\w.-]+")
PATHS = re.compile(r"(?:^| )(?:~|\.{1,2})?/[\w.+-]")
AND_CHANGE = re.compile(r"\b(?:and|then|, ?)(?: then)?(?: please)? (?:" + CHANGES.pattern[5:-3] + r")\b")
GENERIC = (
    ("command", r"\b(?:underlying|exact|actual|shell)? ?commands?\b.*\b(?:that|this|it|ran|run|used|use|behind)\b|"
                r"^(?:show|what|which|print|reveal|give)\b.*\bcommands?$|^how did you (?:get|do) (?:that|this|it)$|^command$"),
    ("json", r"\bjson\b"),
    ("refresh", r"^(?:refresh|rerun|re-run|reload|again|run (?:it|that) again|update (?:it|that))(?: (?:it|that|please))?$"),
    ("copy", r"^copy(?: (?:that|it|this|the (?:result|table|output|answer)))?(?: (?:to|into) (?:the |my )?clipboard)?$"),
    ("clear", r"^(?:clear|forget|discard|drop)(?: (?:it|that|this|the (?:result|snapshot)))?$"),
)


@dataclass
class Match:
    op: object
    args: dict
    score: int
    method: str = "rules"


def normalize(text):
    """Lower-case, single-spaced, without control characters or trailing punctuation."""
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(text))[:LIMIT]
    text = " ".join(text.replace("’", "'").replace("‘", "'").split()).strip(" ?!.").lower()
    return POLITE.sub("", text, count=1).strip()


def changes_state(question):
    return bool(CHANGES.match(question))


def unsupported(question):
    """Why a question cannot be answered as asked, or an empty string."""
    if AND_CHANGE.search(question):
        return "wi answers questions. It does not start, stop or change anything."
    if ELSEWHERE.search(question):
        return "wi reads this machine only."
    if PATHS.search(question):
        return "Queries read the current directory. Change into the directory and ask again."
    return ""


def generic_followup(question):
    return next((name for name, pattern in GENERIC if re.search(pattern, question)), None)


def candidates(question, ops):
    found = []
    for op in ops.values():
        best = None
        for pattern in op.patterns:
            if hit := re.search(pattern, question):
                args = {k: v for k, v in hit.groupdict().items() if v is not None}
                score = hit.end() - hit.start() + 5 * len(args)
                if best is None or score > best.score:
                    best = Match(op, args, score)
        if best:
            if op.defaults:
                best.args = {**(op.defaults(question) or {}), **best.args}
            found.append(best)
    return sorted(found, key=lambda m: (-m.score, m.op.name))


def match(question, ops):
    """Return (Match, []) for a clear winner, (None, [tied matches]) when ambiguous, else (None, [])."""
    found = candidates(question, ops)
    if not found:
        return None, []
    if len(found) > 1 and found[0].score == found[1].score:
        return None, [m for m in found if m.score == found[0].score]
    return found[0], []


def nearest(question, ops, count=3):
    """Catalog examples sharing the most words with the question, for a did-you-mean hint."""
    words = set(re.findall(r"[a-z0-9]{3,}", question)) - {"the", "what", "which", "show", "are", "all", "for", "and"}
    scored = []
    for op in ops.values():
        for example in op.examples[:1]:
            overlap = len(words & set(re.findall(r"[a-z0-9]{3,}", (example + " " + op.purpose).lower())))
            if overlap:
                scored.append((-overlap, op.name, example))
    return [example for _, _, example in sorted(scored)[:count]]
