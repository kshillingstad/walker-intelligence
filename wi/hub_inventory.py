"""Read-only model metadata. This module also runs by itself on the Hub cache host."""
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import re
import stat


MAX_ROWS, MAX_ENTRIES = 1024, 32768
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def _directory(parent, *parts):
    """Open each path component without following links, including the cache root."""
    fd = os.open(parts[0], _DIRECTORY, dir_fd=parent)
    try:
        for part in parts[1:]:
            child = os.open(part, _DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _weight(repo, folder, name, info, depth):
    digest = ""
    if stat.S_ISLNK(info.st_mode):
        # Check the exact relative layout. Stat the pinned repo's blob directly
        # so a replaced link cannot redirect the scan into another cache.
        link = os.readlink(name, dir_fd=folder)
        target = link.removeprefix("../" * (depth + 2) + "blobs/")
        if target == link or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", target):
            return None
        with _directory(repo, "blobs") as blobs:
            info = os.stat(target, dir_fd=blobs, follow_symlinks=False)
        if len(target) == 64:
            digest = target
    if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 2**40:
        return {"bytes": info.st_size, "modified": int(info.st_mtime), "sha256": digest}


def inventory(root: str):
    """List snapshot weights without reading file contents or contacting the Hub."""
    if (not isinstance(root, str) or not root.isprintable() or len(root) > 4096
            or not root.startswith("/") or len(Path(root).parts) < 2 or ".." in Path(root).parts):
        raise ValueError("Invalid hub folder")
    rows = []
    remaining = MAX_ENTRIES

    def entries(folder):
        nonlocal remaining
        with os.scandir(folder) as stream:
            for item in stream:
                if remaining <= 0 or len(rows) >= MAX_ROWS:
                    break
                remaining -= 1
                yield item.name

    def weights(folder, prefix=()):
        for name in entries(folder):
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}", name) or ".." in name:
                continue
            with suppress(OSError):
                info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                parts = (*prefix, name)
                if stat.S_ISDIR(info.st_mode) and len(parts) < 4:
                    with _directory(folder, name) as sub:
                        weights(sub, parts)
                elif name.lower().endswith((".gguf", ".safetensors")):
                    if data := _weight(repo, folder, name, info, len(prefix)):
                        file = "/".join(parts)
                        rows.append(dict(data, name=f"{model}@{revision[:12]}/{file}",
                                         repo=model, revision=revision, file=file))

    with _directory(None, *Path(root).parts) as hub:
        for name in entries(hub):
            parts = name.split("--")
            if len(parts) != 3 or parts[0] != "models" or any(
                    not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}", p)
                    or p.endswith((".", "-")) or ".." in p for p in parts[1:]):
                continue
            model = "/".join(parts[1:])
            with suppress(OSError), _directory(hub, name) as repo, _directory(repo, "snapshots") as snapshots:
                for revision in entries(snapshots):
                    if re.fullmatch(r"[a-f0-9]{40}", revision):
                        with suppress(OSError), _directory(snapshots, revision) as folder:
                            weights(folder)
    return sorted(rows, key=lambda row: row["name"])
