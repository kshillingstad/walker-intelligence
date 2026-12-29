"""Report direct picture turns to the bar while the engine itself can be idle."""
import contextlib
import fcntl
import os
import re
import stat

from wi import asks


@contextlib.contextmanager
def track(ident, env=None):
    """One lock per turn, including overlapping turns in the same conversation. Never block generation."""
    base = asks.folder(env, create=True)
    if not base or not asks.SESSION.fullmatch(ident):
        yield
        return
    path = base / f"direct-{os.urandom(8).hex()}.{ident}"
    tmp = base / ("." + path.name)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError:
        yield
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tmp.rename(path)  # Readers can only see a marker after the lock is held.
    except OSError:
        os.close(fd)
        with contextlib.suppress(OSError):
            tmp.unlink()
        yield
        return
    try:
        asks.changed(env)
        yield
    finally:
        os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()
        asks.changed(env)


def sessions(env=None):
    """Live conversation IDs. A killed producer releases its lock, so a leftover marker never counts."""
    base, active = asks.folder(env), set()
    if not base:
        return active
    for path in base.glob("direct-*.ses*"):
        token, _, ident = path.name.partition(".")
        if not re.fullmatch(r"direct-[a-f0-9]{16}", token) or not asks.SESSION.fullmatch(ident):
            continue
        with contextlib.suppress(OSError):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size or info.st_uid != os.getuid() or info.st_mode & 0o077:
                continue
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                path.unlink()  # Stale. Shared locks keep simultaneous readers from counting each other.
            except BlockingIOError:
                active.add(ident)
            finally:
                os.close(fd)
    return active
