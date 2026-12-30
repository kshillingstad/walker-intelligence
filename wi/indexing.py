"""Per-user opt-outs shared by the desktop collector, tmux watcher and assistant.

The absence of a marker only permits a source already enabled by the host.
No service, data store or model is opened by these functions.
"""
import os
from pathlib import Path
import stat

SOURCES = ("clipboard", "terminal")


def _marker(source, env):
    if source not in SOURCES:
        raise ValueError("Unknown indexing source")
    env = os.environ if env is None else env
    base = env.get("XDG_CONFIG_HOME") or (os.path.join(env["HOME"], ".config") if env.get("HOME") else "")
    if not os.path.isabs(base):
        raise OSError("Missing configuration folder")
    return Path(base) / "wi" / f"no-{source}-index"


def enabled(source, env=None):
    """Check at collection time. An unreadable marker must not enable collection."""
    try:
        _marker(source, env).lstat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def set_enabled(source, active, env=None):
    """Only remove our empty marker. Refuse symlinks and unrelated files."""
    path = _marker(source, env)
    if active == enabled(source, env):
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        if active:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if not (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1 and info.st_size == 0):
                raise OSError("Unexpected indexing marker")
            os.unlink(path.name, dir_fd=fd)
        else:
            os.close(os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd))
    finally:
        os.close(fd)
