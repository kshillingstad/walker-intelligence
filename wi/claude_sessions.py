"""On-demand, local Claude Code resume metadata. No CLI invocation or WI index."""
import heapq
import json
import os
from pathlib import Path
import re
import stat

from wi import logs, render, tmux


_NAME = re.compile(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\.jsonl")
_EDGE = 64 * 1024
_LIMIT = 512


def _root(env):
    folder = env.get("CLAUDE_CONFIG_DIR") or Path(env.get("HOME") or "") / ".claude"
    path = Path(folder)
    return path if path.is_absolute() else None


def _entries(folder):
    try:
        if not folder.is_symlink():
            with os.scandir(folder) as entries:
                yield from entries
    except OSError:
        pass


def _open(path):
    # A transcript or a sidecar must never redirect the reader or block on a FIFO.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError
    return os.fdopen(fd, "rb")


def _object(path):
    try:
        with _open(path) as stream:
            data = stream.read(_EDGE + 1)
    except FileNotFoundError:
        return None
    if len(data) <= _EDGE:
        obj = json.loads(data)
        if isinstance(obj, dict):
            return obj
    raise ValueError


def live(ident, env):
    """Best-effort duplicate guard for processes in Claude's local PID registry."""
    base = _root(env)
    if not base:
        return False
    for entry in _entries(base / "sessions"):
        match = re.fullmatch(r"([1-9][0-9]{0,9})\.json", entry.name)
        if not match:
            continue
        try:
            record = _object(entry.path)
            pid = int(match[1])
            if not record or record.get("sessionId") != ident or record.get("pid", pid) != pid:
                continue
            proc = Path(f"/proc/{pid}")
            if proc.stat().st_uid != os.getuid():
                continue
            # Linux start time is field 22. Ignore records left by a reused PID.
            fields = (proc / "stat").read_bytes().rsplit(b")", 1)[1].split()
            start = record.get("procStart")
            if fields[0] not in (b"X", b"Z") and (start is None or str(start) == fields[19].decode()):
                return True
        except (OSError, ValueError, IndexError, RecursionError):
            continue
    return False


def _files(base):
    for project in _entries(base / "projects"):
        if project.name.startswith(".") or project.name.lower() in ("archive", "archived", "trash", "deleted"):
            continue
        try:
            if not project.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        for entry in _entries(Path(project.path)):
            match = _NAME.fullmatch(entry.name)
            if not match:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_size:
                    yield info.st_mtime_ns, match[1], Path(entry.path)
            except OSError:
                continue


def _records(path):
    # Only sample complete records near the ends, as the SDK session picker
    # does. Never use a first prompt, tool output or message as a title.
    with _open(path) as stream:
        size = os.fstat(stream.fileno()).st_size
        if size <= 2 * _EDGE:
            data = stream.read(2 * _EDGE)
        else:
            head = stream.read(_EDGE).rpartition(b"\n")[0]
            stream.seek(size - _EDGE)
            data = head + b"\n" + stream.read(_EDGE).partition(b"\n")[2]
    for line in data.split(b"\n"):
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(obj, dict):
            yield obj


def _session(ident, path, updated):
    sidecars = path.with_suffix("")
    if sidecars.is_symlink():
        return
    # A local archive keeps its transcript in place. Treat unreadable marks
    # as private, and never inspect prompts to override a positive mark.
    mark = _object(sidecars / "archived.json")
    if mark is not None and mark.get("archived") is not False:
        return
    cwd, titles = None, {}
    for row in _records(path):
        if row.get("isSidechain") or row.get("teamName") or row.get("archived") or row.get("deleted"):
            return
        if row.get("sessionId", ident) != ident:
            continue
        if not cwd and row.get("type") in ("assistant", "user") and not row.get("isMeta"):
            cwd = row.get("cwd")
        for key in ("customTitle", "aiTitle", "summary"):
            if key == "summary" and row.get("type") != "summary":
                continue
            if isinstance(row.get(key), str) and row[key].strip():
                titles[key] = row[key]
    if not isinstance(cwd, str) or not tmux._safe(cwd) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
        return
    custom = (_object(sidecars / "custom-title.json") or {}).get("customTitle")
    if isinstance(custom, str) and custom.strip():
        titles["customTitle"] = custom
    title = titles.get("customTitle") or titles.get("aiTitle") or titles.get("summary") or ""
    title = logs.redact(render.clean(title[:512], True))[0][:120]
    if not tmux._safe(title):
        title = ""
    return {"id": ident, "title": title or f"Claude Code · {ident[:8]}", "directory": cwd, "updated": updated}


def sessions(env):
    """Newest local CLI conversations, including active ones, once per UUID."""
    base = _root(env)
    if not base:
        return []
    result, seen = [], set()
    for modified, ident, path in heapq.nlargest(_LIMIT, _files(base)):
        if ident in seen:
            continue
        seen.add(ident)
        try:
            row = _session(ident, path, modified // 1_000_000_000)
        except (OSError, ValueError, RecursionError):
            continue
        if row:
            result.append(row)
    return result
