"""Discover candidate chat GGUFs offline and import one explicitly chosen file into local Ollama."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import stat
import struct

from wi import ollama
from wi.result import UNAVAILABLE, USAGE, WiError

HEADER, CHUNK, RESPONSE = 64 * 1024, 4 * 1024 * 1024, 4 * 1024 * 1024
SKIP = re.compile(r"(?:^|[-_. ])(?:mmproj\w*|projector|clip|vision|vae|adapter|lora|embed\w*|rerank\w*|"
                  r"whisper|diffusion|flux\d*|partial|part|download|tmp|\d+-of-\d+)(?:[-_. ]|$)", re.I)
WIDTH = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


@contextmanager
def _directory(root):
    path = Path(root) / "llm"
    if not path.is_absolute() or ".." in path.parts:
        raise OSError
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _candidate(header, size):
    """Read only the GGUF metadata prefix, stopping before large vocabulary arrays.

    Ollama verifies the full file and completion capability during import.
    """
    def number(fmt):
        nonlocal pos
        value, = struct.unpack_from("<" + fmt, header, pos)
        pos += struct.calcsize("<" + fmt)
        return value

    def string():
        nonlocal pos
        length = number("Q")
        pos += length
        if pos > len(header):
            raise ValueError
        return header[pos - length:pos].decode()

    if header[:4] != b"GGUF":
        return False
    pos = 4
    try:
        version, tensors, fields = number("I"), number("Q"), number("Q")
        if version not in (2, 3) or not (0 < tensors <= 1_000_000 and 0 < fields <= 4096) or size < 24 + 32 * tensors + 16 * fields:
            return False
        architecture = ""
        for _ in range(fields):
            key, kind = string(), number("I")
            if key.startswith(("adapter.", "split.")):
                return False
            if kind == 8:
                value = string()
                if key == "general.architecture":
                    architecture = value.lower()
                if (key == "general.type" and value != "model") or (key == "general.name" and SKIP.search(value)):
                    return False
            elif kind == 9:
                element, count = number("I"), number("Q")
                if element == 8:
                    if count > (size - pos) // 8:
                        return False
                    break
                pos += WIDTH[element] * count
            elif key.endswith(".pooling_type") and kind == 4:
                if number("I"):
                    return False
            else:
                pos += WIDTH[kind]
            if pos > size:
                return False
            if pos >= len(header):
                break
    except (struct.error, ValueError, KeyError):
        return False
    return bool(re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", architecture)
                and not re.search(r"bert|clip|vision|proj|embed|whisper|audio|wav|^t5|diffusion|flux|vae|^sd\d", architecture))


def _entry(stream, filename):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o111 or info.st_size <= HEADER:
        return None
    header = stream.read(HEADER)
    if not _candidate(header, info.st_size):
        return None
    # Bind selection to the candidate without hashing gigabytes whenever the menu opens.
    identity = (filename, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    name = "wi-file-" + hashlib.sha256(repr(identity).encode() + header).hexdigest()[:24]
    label = filename[:-5].strip()
    if len(label) > 80:
        label = label[:65] + "…" + label[-14:]
    return {"name": name, "label": label, "size": info.st_size}


def _open(folder, filename):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
    return os.fdopen(os.open(filename, flags, dir_fd=folder), "rb")


def scan(root):
    """Return chat candidates and short notices. Never contact a service or follow symlinks."""
    entries, notices, ignored = [], [], 0
    try:
        with _directory(root) as folder, os.scandir(folder) as files:
            for index, item in enumerate(files):
                if index >= 4096 or len(entries) >= 128:
                    notices.append("Too many files in llm. Showing a limited selection.")
                    break
                file = item.name
                if file.startswith(".") or not file.isprintable() or not file.lower().endswith(".gguf"):
                    continue
                try:
                    if not item.is_file(follow_symlinks=False):
                        continue
                    if SKIP.search(file) or not file[:-5].strip():
                        ignored += 1
                        continue
                    with _open(folder, file) as stream:
                        entry = _entry(stream, file)
                    if entry:
                        entries.append({**entry, "path": str(Path(root) / "llm" / file)})
                    else:
                        ignored += 1
                except OSError:
                    ignored += 1
    except FileNotFoundError:
        pass
    except OSError:
        notices.append("Cannot open the llm folder. Check permissions and symlinks.")
    if ignored:
        notices.append(f"Skipped {ignored} unsupported or incomplete GGUF file{'s' if ignored != 1 else ''}.")
    return sorted(entries, key=lambda e: e["label"].casefold()), notices


def _request(port, method, path, data=None, *, size=None):
    """Stream the selected file to loopback only, without redirects or proxy settings."""
    headers = {}
    if size is not None:
        headers = {"Content-Length": str(size), "Content-Type": "application/octet-stream"}
    elif data is not None:
        data = json.dumps(data).encode()
        headers = {"Content-Type": "application/json"}
    with closing(HTTPConnection("127.0.0.1", port, timeout=300 if path == "create" else 30)) as conn:
        conn.request(method, "/api/" + path, data, headers)
        with conn.getresponse() as response:
            if method == "HEAD" and response.status in (200, 404):
                return response.status == 200
            if size is not None and response.status in (200, 201):
                return
            if response.status != 200:
                raise WiError("gguf_import", f"Local Ollama refused the import (HTTP {response.status}).",
                              "Check available disk space and support for this GGUF model.", UNAVAILABLE)
            raw = response.read(RESPONSE + 1)
            if len(raw) <= RESPONSE:
                reply = json.loads(raw)
                if isinstance(reply, dict) and not reply.get("error"):
                    return reply
            raise ValueError


def _matches(port, name, digest):
    """Allow retry only for the same local weights, including any WI context copies."""
    rows = _request(port, "GET", "tags").get("models")
    if not isinstance(rows, list):
        raise ValueError
    matching = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ValueError
        tag = row["name"].lower().removeprefix("registry.ollama.ai/").removeprefix("library/").removesuffix(":latest")
        if tag == name or re.fullmatch(name + r"-\d+k", tag):
            if tag in matching or not ollama._chat_capable(row):
                raise WiError("gguf_conflict", "That Ollama name is already in use.")
            matching.add(tag)
    for tag in matching:
        info = _request(port, "POST", "show", {"model": tag + ":latest:local"})
        source = str(info.get("modelfile", "")).splitlines()
        first = next((line for line in source if line.strip() and not line.startswith("#")), "")
        if (not ollama._chat_capable(info) or not info.get("capabilities")
                or not re.fullmatch(r'FROM "?/[^\r\n]*/sha256[-:]' + digest + '"?', first)
                or any(line.startswith(("ADAPTER ", "SYSTEM ", "MESSAGE ")) for line in source)):
            raise WiError("gguf_conflict", "Could not verify this Ollama name against the selected chat model.")
    return name in matching


def _chunks(stream, size, progress, status):
    stream.seek(0)
    done, previous = 0, -1
    while done < size:
        if (percent := 100 * done // size) != previous:
            if progress and progress(f"{status} · {percent}%") is False:
                raise WiError("gguf_cancelled", "Import cancelled.")
            previous = percent
        chunk = stream.read(min(CHUNK, size - done))
        if not chunk:
            raise OSError
        done += len(chunk)
        yield chunk


def import_file(root, name, port, progress=None, *, expected_sha256=None):
    """Hash and copy one selected GGUF on a worker. A progress callback can return False to cancel."""
    if type(port) is not int or not 1024 <= port <= 65535:
        raise WiError("gguf_port", "Configure the on-device Ollama port first.", "", USAGE)
    entry = next((e for e in scan(root)[0] if e["name"] == name), None)
    if not entry:
        raise WiError("gguf_missing", "The selected GGUF changed or is missing. Open the menu and choose again.", "", USAGE)
    filename = Path(entry["path"]).name
    try:
        with _directory(root) as folder, _open(folder, filename) as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def verify():
                current = os.fstat(stream.fileno())
                with _directory(root) as present:
                    actual = os.stat(filename, dir_fd=present, follow_symlinks=False)
                stream.seek(0)
                if not os.path.samestat(current, actual) or (_entry(stream, filename) or {}).get("name") != name:
                    raise WiError("gguf_changed", "The GGUF changed during import. Select the finished file again.")

            verify()
            checksum = hashlib.sha256()
            for chunk in _chunks(stream, entry["size"], progress, "Checking GGUF"):
                checksum.update(chunk)
            verify()
            digest = checksum.hexdigest()
            if expected_sha256 is not None and digest != expected_sha256:
                raise WiError("gguf_changed", "The selected GGUF no longer matches the approved download.")
            if _matches(port, name, digest):
                return name
            blob = "blobs/sha256:" + digest
            if not _request(port, "HEAD", blob):
                chunks = _chunks(stream, entry["size"], progress, "Copying to local Ollama")
                _request(port, "POST", blob, chunks, size=entry["size"])
            if progress and progress("Adding to local Ollama…") is False:
                raise WiError("gguf_cancelled", "Import cancelled.")
            verify()
            if _matches(port, name, digest):
                return name
            body = {"model": name, "files": {"model.gguf": "sha256:" + digest}, "stream": False}
            if _request(port, "POST", "create", body).get("status") != "success" or not _matches(port, name, digest):
                raise WiError("gguf_import", "Could not verify the imported model.")
            return name
    except (OSError, HTTPException, ValueError, RecursionError):
        raise WiError("gguf_import", "Could not read the GGUF or verify local Ollama.",
                      "Check the selected file and the on-device model service, then retry.", UNAVAILABLE) from None
