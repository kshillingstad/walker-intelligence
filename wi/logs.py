"""Read, normalise and redact captured command output. Bounded in memory; prints and stores nothing."""
import os
import re
import stat

from wi import render
from wi.result import NO_ANSWER, USAGE, WiError

LIMIT = 8 << 20     # more than this and only the head and the tail are kept
HEAD = TAIL = 1 << 20
CHUNK = 256 << 10
LONG = 2000         # characters kept per line
PRE_CUT = 20000     # bound regex work on one huge line; the rest is never shown

REDACTED = "[redacted]"
SAFE_VALUE = re.compile(r"\[redacted\][\]}).]*|\*+|\$(?:\{\w+\}|[A-Z_]\w*)|true|false|null|none|yes|no|required|optional|string", re.I)
# A numeric credential looks exactly like a counter. Keep numbers only in known
# metric contexts, and give an explicit credential label priority over a unit.
METRIC_NAME = r"(?:tokens(?:[_.-](?:used|total|remaining))?|count|ttl|size|limit|length|bytes|attempts|passed|failed)"
METRIC = re.compile(r"(?:^|[_.-])" + METRIC_NAME + "$", re.I)
COUNTER_BEFORE = re.compile(
    r"\b(?:build(?:[ _-]?(?:id|number))?|commit|line|bytes|rows|items|steps|samples|records|packets|files|requests|"
    r"pid|errors|tests|(?:[\w.-]+[_.-])?" + METRIC_NAME + r""")\b["']?[ \t]*[:=#]?[ \t]*["']?$""", re.I)
COUNTER_AFTER = re.compile(r"[ \t]+(?:[kmgt]i?b|bytes|rows|items|steps|samples|records|packets|files|requests|errors|tests|tokens)\b", re.I)
CODE_LABEL = (r"(?:pin|[th]?otp|[2m]fa|passcode|(?:verification|security|confirmation|login|auth(?:entication)?|"
              r"one[ _-]?time)[ _-]?(?:code|pin|password))")
WG_LABEL = r"(?:(?:pre[ _-]?shared|private)[ _-]?key|psk)"
ASSIGN_SEP = r"""["']?[ \t]*[:=][ \t]*(?:\r?\n[ \t]*(?![\w.-]+[ \t]*[:=][ \t]))?"""
LABEL_SEP = (r"""["']?(?:[ \t]+(?:for[ \t]+[^:=,;\n]{1,96}?|\([^\n)]{1,96}\)))?"""
             r"(?:[ \t]*[:=#][ \t]*(?:\r?\n[ \t]*)?|[ \t]+(?:(?:is|was)\b(?:[ \t]*[:=#])?[ \t]*(?:\r?\n[ \t]*)?)?)")
VALUE = r"""(?P<value>"(?:[^"\\\n]|\\.)*"?|'[^'\n]*'?|\d+(?:[ \t]+\d+){1,7}(?!\w)|[^\s"',;&]+)"""


def _assignment(m):
    # Browser field descriptions carry a reference and deliberately omit the value.
    if m.start() and m.string[m.start() - 1] == "{" and re.fullmatch(r"Password: password\}\(F[0-9]+\)", m[0]):
        return m[0]
    value = m["value"].strip("\"'")
    if not value or SAFE_VALUE.fullmatch(value):
        return m[0]
    if METRIC.search(m["key"]) and re.fullmatch(r"[\d.,]+[a-zA-Z%]{0,3}", value):
        return m[0]
    return m["key"] + m["sep"] + REDACTED


def _code(m):
    before = m.string[max(0, m.start() - 64):m.start()]
    after = m.string[m.end():m.end() + 24]
    if COUNTER_BEFORE.search(before) or COUNTER_AFTER.match(after):
        return m[0]
    return REDACTED


def _pem(m):
    return REDACTED + "\n" * m[0].count("\n")


# (needles that must occur for the pattern to run, regex, replacement). Prefixes are anchored so that
# hashes and /nix/store paths survive: sk- must not follow a word character or a dash.
REDACTIONS = (
    (("PRIVATE KEY",), re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), _pem),
    (("gh", "github_pat_"), re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), REDACTED),
    (("AKIA", "ASIA"), re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"), REDACTED),
    (("xox",), re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), REDACTED),
    (("sk-",), re.compile(r"(?<![\w-])sk-[A-Za-z0-9_-]{20,}"), REDACTED),
    (("glpat-", "npm_", "AIza", "hf_", "sk_live_", "sk_test_", "rk_live_", "pypi-", "dop_v1_"),
     re.compile(r"(?<![A-Za-z0-9])(?:glpat-[\w-]{16,}|npm_[A-Za-z0-9]{20,}|AIza[\w-]{30,}|hf_[A-Za-z0-9]{20,}"
                r"|[sr]k_(?:live|test)_[A-Za-z0-9]{12,}|pypi-[\w-]{20,}|dop_v1_[a-f0-9]{20,})"), REDACTED),
    (("eyJ",), re.compile(r"\beyJ[\w-]{6,}\.eyJ[\w-]{6,}\.[\w-]*"), REDACTED),
    (("earer", "asic"), re.compile(r"\b(Bearer|Basic)([ \t]+)[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1\2" + REDACTED),
    (("://",), re.compile(r"(\b[A-Za-z][\w+.-]*://)[^/\s:@]*:[^/\s@]*@"), r"\1" + REDACTED + "@"),
    (("authorization", "cookie", "x-api-key", "x-auth-token"),
     re.compile(r"\b((?:proxy-)?authorization|(?:set-)?cookie|x-api-key|x-auth-token)([\"']?[ \t]*[:=][ \t]*)[^\n]+", re.I),
     r"\1\2" + REDACTED),
    ((" -u ", "--user "), re.compile(r"((?:^|\s)(?:-u|--user)[ =])[^\s:]+:[^\s]+"), r"\1" + REDACTED),
    # A secret can be part of a longer variable name (clientSecret, DB_PASS).
    # Start once per field and look ahead for the label to avoid repeated scans of long keys.
    (("pass", "pwd", "secret", "token", "key", "credential", "pin", "otp", "code", "2fa", "mfa", "psk"),
     re.compile(r"(?<![\w.-])(?=[\w.-]*(?:pass|pwd|secret|token|credentials?|(?:api|access|auth|signing)[_-]?key|"
                + WG_LABEL + "|" + CODE_LABEL + r"\b))(?P<key>[\w.-]+)(?P<sep>" + ASSIGN_SEP + ")" + VALUE, re.I), _assignment),
    # Also catch multiword labels and prompts such as "Your PIN is 0123".
    (("pin", "otp", "code", "2fa", "mfa", "pass", "pwd"),
     re.compile(r"(?<![a-z0-9])(?P<key>" + CODE_LABEL + r"(?:[ _-]?code)?|pass(?:word|wd|phrase)|pwd)"
                r"(?P<sep>" + LABEL_SEP + r")(?=[\"']?\d)" + VALUE, re.I), _assignment),
    (("key", "psk"),
     re.compile(r"(?<![a-z0-9])(?P<key>" + WG_LABEL + r")(?P<sep>" + ASSIGN_SEP +
                r"|[ \t]+(?:is[ \t]+|(?=[\w+/=-]{16})))" + VALUE, re.I), _assignment),
    (("password ", "passwd ", "passphrase "),
     re.compile(r"\b(pass(?:word|wd|phrase)(?: is| was)?[ \t]+)(?![:=\[])(?=\S*\d|\S*[^\w\s])(\S{6,})", re.I), r"\1" + REDACTED),
    (("--",), re.compile(r"(?<![\w-])(--[\w-]*(?:password|token|secret|api-key)[ =])(?!\[redacted\])[^\s\-][^\s]*", re.I), r"\1" + REDACTED),
    # Codes can arrive without any label, e.g. a copied second factor.
    (("",), re.compile(r"\b(?:\d{6}|\d{3}[ -]\d{3})\b"), _code),
)


def _note(repl, m, changed):
    out = repl(m)
    changed.append(out != m[0])
    return out


def redact(text):
    """Return (text, count). Replacements never swallow a newline, so line numbers stay correct."""
    count = 0
    lowered = text.lower()
    for needles, regex, repl in REDACTIONS:
        if any(n.lower() in lowered for n in needles):
            changed = []
            text, n = regex.subn(repl if isinstance(repl, str) else lambda m: _note(repl, m, changed), text)
            n = sum(changed) if changed else n
            count += n
            if n:
                lowered = text.lower()
    return text, count


class Log:
    """Normalised, redacted lines with their original numbers. `gap` is the index where omitted lines were."""

    def __init__(self, lines, first_tail, gap, source):
        self.lines, self.first_tail, self.gap, self.source = lines, first_tail, gap, source
        self.bytes = self.total_lines = self.omitted_bytes = self.omitted_lines = 0
        self.redactions = self.long_lines = 0
        self.malformed = self.truncated = False

    def number(self, index):
        return index + 1 if self.gap is None or index < self.gap else self.first_tail + index - self.gap

    def bounds(self, index):
        """First and last index of the contiguous run containing `index`."""
        if self.gap is None:
            return 0, len(self.lines) - 1
        return (0, self.gap - 1) if index < self.gap else (self.gap, len(self.lines) - 1)

    def as_input(self):
        return {"bytes": self.bytes, "lines": self.total_lines, "truncated": self.truncated,
                "redactions": self.redactions, "omitted_bytes": self.omitted_bytes, "omitted_lines": self.omitted_lines}

    def warnings(self):
        out = []
        if self.truncated:
            out.append(f"Input was {self.bytes:,} bytes: lines {self.gap_range()} ({self.omitted_lines:,} lines, "
                       f"{self.omitted_bytes:,} bytes) were skipped and only the first and last megabyte were read.")
        if self.malformed:
            out.append("Some bytes were not valid UTF-8 and were replaced.")
        if self.long_lines:
            out.append(f"{self.long_lines} very long line{'s were' if self.long_lines > 1 else ' was'} shortened to {LONG} characters.")
        if self.redactions:
            out.append(f"{self.redactions} likely secret{'s were' if self.redactions > 1 else ' was'} redacted.")
        return out

    def gap_range(self):
        return f"{self.gap + 1:,}-{self.first_tail - 1:,}" if self.gap is not None else ""


def read_stream(stream):
    """Read to the end (so the upstream command never sees SIGPIPE) but keep only the head and tail of a huge stream."""
    read = getattr(stream, "read1", None) or stream.read
    buf, tail, total, newlines, last = bytearray(), None, 0, 0, b"\n"
    while chunk := read(CHUNK):
        total += len(chunk)
        newlines += chunk.count(b"\n")
        last = chunk[-1:]
        if tail is None:
            buf += chunk
            if len(buf) > LIMIT:
                tail = bytearray(buf[-TAIL:])
                del buf[HEAD:]
        else:
            tail += chunk
            if len(tail) > 2 * TAIL:
                del tail[:len(tail) - TAIL]
    if tail is not None and len(tail) > TAIL:
        del tail[:len(tail) - TAIL]
    return bytes(buf), None if tail is None else bytes(tail), total, newlines, last == b"\n"


def decode(data):
    try:
        return data.decode("utf-8"), False
    except UnicodeDecodeError:
        return data.decode("utf-8", "replace"), True


def normalise(lines):
    """Strip escape sequences, keep the final state of a carriage-return redraw, drop other controls."""
    text = "\n".join(lines)
    if "\x1b" in text or "\r" in text:
        for i, line in enumerate(lines):
            if "\x1b" in line:
                line = render.ESCAPES.sub("", line)
            if "\r" in line:
                line = next((p for p in reversed(line.split("\r")) if p.strip()), "")
            lines[i] = line
        text = "\n".join(lines)
    return render.CONTROLS.sub("", text)


def contains_credentials(text):
    """Check a whole clipboard or index candidate, including overwritten terminal lines."""
    return bool(redact(normalise(text.replace("\r\n", "\n").replace("\r", "\n").split("\n")))[1])


def load(stream, source="stdin"):
    head, tail, total, newlines, ends_nl = read_stream(stream)
    if not total or (not head.strip() and not (tail or b"").strip()):
        raise WiError("no_input", "There is nothing to explain: the input was empty.",
                      "Pipe the command's output in, for example: some-command 2>&1 | wi explain", NO_ANSWER)
    sample = head[:65536] + (tail or b"")[-65536:]
    if b"\x00" in sample or len(sample.translate(None, bytes(range(32, 256)) + b"\n\r\t\x08\x0c")) > len(sample) * 0.3:
        raise WiError("binary_input", "The input looks like binary data, not text.",
                      "wi explain reads text logs. Capture text output, for example with 2>&1.", USAGE)
    total_lines = newlines + (0 if ends_nl else 1)
    gap = first_tail = None
    omitted_bytes = 0
    if tail is None:
        text, bad = decode(head)
        lines = text.split("\n")
        if ends_nl:
            lines.pop()
    else:
        head_cut = head[:head.rfind(b"\n") + 1] or head
        tail_cut = tail[tail.find(b"\n") + 1:] if b"\n" in tail else b""
        (htext, bad_h), (ttext, bad_t) = decode(head_cut), decode(tail_cut)
        bad = bad_h or bad_t
        hlines, tlines = htext.split("\n"), ttext.split("\n")
        if htext.endswith("\n"):
            hlines.pop()
        if ends_nl and tlines and tlines[-1] == "":
            tlines.pop()
        gap, first_tail = len(hlines), total_lines - len(tlines) + 1
        lines = hlines + tlines
        omitted_bytes = total - len(head_cut) - len(tail_cut)
    log = Log([], first_tail, gap, source)
    log.long_lines = sum(len(line) > LONG for line in lines)
    lines = [line[:PRE_CUT] for line in lines]
    text, log.redactions = redact(normalise(lines))
    log.lines = [line[:LONG] for line in text.split("\n")]
    if not any(line.strip() for line in log.lines):
        raise WiError("no_input", "There is nothing to explain: the input held no readable text.",
                      "Pipe the command's output in, for example: some-command 2>&1 | wi explain", NO_ANSWER)
    if bad and text.count("�") > len(text) * 0.3:
        raise WiError("binary_input", "The input looks like binary data, not text.",
                      "wi explain reads text logs. Capture text output, for example with 2>&1.", USAGE)
    log.bytes, log.total_lines, log.malformed, log.truncated = total, total_lines, bad, tail is not None
    log.omitted_bytes = omitted_bytes
    log.omitted_lines = (first_tail - 1 - gap) if tail is not None else 0
    return log


def load_file(path):
    name = render.clean(os.path.basename(path) or path, True)[:80]
    try:
        info = os.stat(path)
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISFIFO(info.st_mode)):
            raise WiError("invalid_input", f"{name} is not a regular file.", "Name a log file, or pipe the output in.", USAGE)
        with open(path, "rb") as handle:
            return load(handle, name)
    except FileNotFoundError:
        raise WiError("file_not_found", f"{name} does not exist.", "Check the path, or pipe the output in.", USAGE) from None
    except PermissionError:
        raise WiError("file_unreadable", f"{name} cannot be read: permission denied.", "Check the file's permissions.", USAGE) from None
    except OSError:
        raise WiError("file_unreadable", f"{name} could not be read.", "Check the path, or pipe the output in.", USAGE) from None
