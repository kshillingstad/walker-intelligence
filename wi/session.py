"""One short-lived result per terminal session, in the runtime directory (tmpfs) only.

Nothing is written when XDG_RUNTIME_DIR is missing. Follow-ups then say there is no earlier result.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

TTL = 600
LIMIT = 256 * 1024
SNAPSHOT = re.compile(r"[0-9a-f]{20}\.json")


class Session:
    def __init__(self, env=None, now=time.time):
        env = os.environ if env is None else env
        self.now = now
        runtime = env.get("XDG_RUNTIME_DIR") or ""
        ident = env.get("WI_SESSION") or ""
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", ident):
            try:
                ident = f"sid{os.getsid(0)}"
            except OSError:
                ident = ""
        usable = runtime and ident and os.path.isdir(runtime) and os.access(runtime, os.W_OK)
        self.dir = Path(runtime) / "wi" if usable else None
        self.file = self.dir / (hashlib.sha256(ident.encode()).hexdigest()[:20] + ".json") if usable else None

    @property
    def available(self):
        return self.file is not None

    def load(self):
        """Return the stored snapshot, or None when missing, expired, foreign or damaged."""
        if not self.file:
            return None
        try:
            info = self.file.lstat()
            if info.st_uid != os.getuid() or info.st_size > LIMIT or not self.file.is_file() or self.file.is_symlink():
                return None
            data = json.loads(self.file.read_text())
            if not isinstance(data, dict) or self.now() - float(data["created"]) > TTL:
                self.clear()
                return None
            return data
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, operation, args, target, result, commands, view=None, created=None):
        if not self.file:
            return False
        data = {"created": created or self.now(), "operation": operation, "args": args, "target": target,
                "result": result, "view": view, "commands": commands}
        text = json.dumps(data)
        if len(text.encode()) > LIMIT:
            self.clear()
            return False
        try:
            self.dir.mkdir(mode=0o700, exist_ok=True)
            if self.dir.is_symlink() or self.dir.stat().st_uid != os.getuid():
                return False
            # The engine, asks, voice and tmux also keep JSON in this directory.
            for old in self.dir.glob("*.json"):
                if not SNAPSHOT.fullmatch(old.name):
                    continue
                try:
                    info = old.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and self.now() - info.st_mtime > TTL:
                    old.unlink(missing_ok=True)
            tmp = self.file.with_suffix(f".{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(text)
            tmp.replace(self.file)
            return True
        except OSError:
            return False

    def clear(self):
        if self.file:
            try:
                self.file.unlink(missing_ok=True)
            except OSError:
                pass
