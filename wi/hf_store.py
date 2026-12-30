"""Pinned Hugging Face blobs for the optional SSH model cache.

This file also runs by itself on the cache host. Keep it stdlib-only. The
caller supplies one validated request and binary streams, never shell commands.
"""
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import urljoin, urlsplit, urlunsplit


CHUNK = 4 * 1024 * 1024
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
KEYS = {"root", "repo", "revision", "file", "sha256", "size", "mode"}


def _validate(spec):
    if not isinstance(spec, dict) or set(spec) - KEYS - {"auth"} or not KEYS <= set(spec):
        raise ValueError("Invalid cache request")
    if any(not isinstance(spec[key], str) for key in KEYS - {"size"}):
        raise ValueError("Invalid cache field")
    path = Path(spec["root"])
    if (not path.is_absolute() or path == path.parent or ".." in path.parts
            or not spec["root"].isprintable() or len(spec["root"]) > 4096):
        raise ValueError("Invalid hub folder")
    repo = spec["repo"].split("/")
    if (len(repo) != 2 or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}", part)
                             or part.endswith((".", "-")) or ".." in part or "--" in part for part in repo)):
        raise ValueError("Invalid repository")
    parts = spec["file"].split("/")
    if (len(parts) > 4 or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}", p) or ".." in p for p in parts)
            or not parts[-1].lower().endswith((".gguf", ".safetensors"))
            or not re.fullmatch("[a-f0-9]{40}", spec["revision"])
            or not re.fullmatch("[a-f0-9]{64}", spec["sha256"])
            or type(spec["size"]) is not int or not 0 < spec["size"] <= 2**40):
        raise ValueError("Invalid pinned model")
    if (spec["mode"] not in ("get", "seed", "fetch", "verify") or type(spec.get("auth", False)) is not bool
            or spec.get("auth") and spec["mode"] != "fetch"):
        raise ValueError("Invalid cache operation")


def _root(path):
    """Pin the mount and all its ancestors without creating a missing mount point."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid folder")
    fd = os.open("/", DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _child(stack, parent, name, create):
    made = False
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            made = True
        except FileExistsError:
            pass
    fd = os.open(name, DIRECTORY, dir_fd=parent)
    stack.callback(os.close, fd)
    # Shared ZFS datasets can inherit a more permissive ACL than mkdir requested.
    # Tighten only directories this invocation created and still owns.
    if made and os.fstat(fd).st_uid == os.getuid():
        os.fchmod(fd, 0o700)
    return fd


def _token():
    home = Path(os.environ.get("HF_HOME") or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "huggingface")
    path = Path(os.environ.get("HF_TOKEN_PATH") or home / "token")
    parent = _root(path.parent)
    try:
        with os.fdopen(os.open(path.name, READ, dir_fd=parent), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o022:
                raise ValueError
            raw = stream.read(1025)
            if len(raw) > 1024 or not re.fullmatch(rb"[A-Za-z0-9_\-]+", raw.strip()):
                raise ValueError
            return raw.strip().decode("ascii")
    finally:
        os.close(parent)


@contextmanager
def _download(spec):
    """Only the original Hub request may receive the cache host's credential."""
    url = "https://huggingface.co/{repo}/resolve/{revision}/{file}".format(**spec)
    streaming = False
    try:
        for hop in range(6):
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if (parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username is not None
                    or not re.fullmatch(r"(?:[a-z0-9-]+\.)*(?:huggingface|hf)\.co", host)):
                raise ValueError
            headers = {"Authorization": "Bearer " + _token()} if not hop and spec.get("auth") else {}
            with closing(HTTPSConnection(host, timeout=60)) as conn:
                conn.request("GET", urlunsplit(("", "", parsed.path, parsed.query, "")), headers=headers)
                with conn.getresponse() as response:
                    if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                        url = urljoin(url, response.getheader("Location"))
                        continue
                    if response.status != 200 or response.getheader("Content-Length") not in (None, str(spec["size"])):
                        raise ValueError
                    streaming = True
                    yield response
                    return
        raise ValueError
    except (OSError, ValueError, HTTPException) as exc:
        if streaming and isinstance(exc, ValueError):
            raise
        # Exceptions may carry a signed redirect URL or a private path.
        raise OSError("Could not fetch the pinned model from Hugging Face") from None


def _transfer(source, spec, target=None):
    digest, left = sha256(), spec["size"]
    deadline = time.monotonic() + 3600
    while left:
        if time.monotonic() > deadline:
            raise TimeoutError("Model transfer timed out")
        chunk = source.read(min(CHUNK, left))
        if not chunk or len(chunk) > left:
            raise ValueError("Incomplete model file")
        left -= len(chunk)
        digest.update(chunk)
        if target is not None and target.write(chunk) != len(chunk):
            raise OSError("Short write")
    if source.read(1) or digest.hexdigest() != spec["sha256"]:
        raise ValueError("Model does not match its pin")


def _publish(folder, spec, source):
    # An existing hub may be shared. Never publish through a directory where
    # another user could replace our temporary before it is linked.
    info = os.fstat(folder)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise PermissionError("Choose a private cache blob folder")
    tmp = ".wi-" + os.urandom(16).hex()
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as target:
            os.fchmod(fd, 0o600)
            _transfer(source, spec, target)
            target.flush()
            os.fsync(fd)
        try:
            os.link(tmp, spec["sha256"], src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
        except FileExistsError:
            pass  # A concurrent publisher still has to pass the same checks below.
    finally:
        os.unlink(tmp, dir_fd=folder)


def serve(spec, incoming, outgoing):
    """Handle one request. Discard output on failure and verify the digest at the receiver."""
    _validate(spec)
    mode, digest = spec["mode"], spec["sha256"]
    create = mode in ("seed", "fetch")
    with ExitStack() as stack:
        root = _root(Path(spec["root"]))
        stack.callback(os.close, root)
        repo = _child(stack, root, "models--" + spec["repo"].replace("/", "--"), create)
        blobs = _child(stack, repo, "blobs", create)
        try:
            os.stat(digest, dir_fd=blobs, follow_symlinks=False)
        except FileNotFoundError:
            if mode == "seed":
                _publish(blobs, spec, incoming)
            elif mode == "fetch":
                with _download(spec) as source:
                    _publish(blobs, spec, source)
            else:
                raise
        else:
            if mode == "seed":
                _transfer(incoming, spec)

        with os.fdopen(os.open(digest, READ, dir_fd=blobs), "rb") as blob:
            before = os.fstat(blob.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != spec["size"]:
                raise ValueError("Invalid cache blob")
            _transfer(blob, spec)
            if create:
                snapshots = _child(stack, repo, "snapshots", True)
                rev = _child(stack, snapshots, spec["revision"], True)
                *folders, filename = spec["file"].split("/")
                for folder in folders:
                    rev = _child(stack, rev, folder, True)
                link = "../" * (len(folders) + 2) + "blobs/" + digest
                try:
                    os.symlink(link, filename, dir_fd=rev)
                except FileExistsError:
                    if os.readlink(filename, dir_fd=rev) != link:
                        raise ValueError("Existing snapshot has another pin") from None
            if mode in ("get", "fetch"):
                blob.seek(0)
                _transfer(blob, spec, outgoing)
            after = os.stat(digest, dir_fd=blobs, follow_symlinks=False)
            if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                raise ValueError("Model changed during transfer")
