"""Version 1 result envelope, typed errors and exit codes shared by every command."""
import json
import sys

VERSION = 1
OK, NO_ANSWER, USAGE, UNAVAILABLE, FAILURE, INTERRUPTED = 0, 1, 2, 3, 4, 130


class WiError(Exception):
    """A failure that is safe to show. `code` is stable; `message` and `hint` may be reworded."""

    def __init__(self, code, message, hint="", exit=FAILURE):
        super().__init__(message)
        self.code, self.message, self.hint, self.exit = code, message, hint, exit

    def as_dict(self):
        return {"code": self.code, "message": self.message, "hint": self.hint}


def envelope(operation, result=None, warnings=(), error=None, meta=None):
    value = {"version": VERSION, "operation": operation, "result": result,
             "warnings": list(warnings), "error": error.as_dict() if error else None}
    if meta:
        value["meta"] = meta
    return value


def emit(value, as_json, text="", style=None, stdout=None, stderr=None):
    """Write one JSON value, or text with warnings and errors on stderr. Return nothing."""
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    if as_json:
        json.dump(value, stdout, indent=2, ensure_ascii=False)
        stdout.write("\n")
        return
    if text:
        stdout.write(text.rstrip("\n") + "\n")
    stdout.flush()
    from wi import render
    style = style or render.style_for(stderr)
    for warning in value["warnings"]:
        stderr.write(style.dim("note: " + render.clean(warning)) + "\n")
    if error := value["error"]:
        stderr.write(style.paint("wi: ", "red") + render.clean(error["message"]) + "\n")
        if error.get("hint"):
            for line in error["hint"].splitlines():
                stderr.write(style.dim("    " + render.clean(line)) + "\n")


def fail(operation, error, as_json, warnings=(), meta=None):
    emit(envelope(operation, None, warnings, error, meta), as_json)
    return error.exit
