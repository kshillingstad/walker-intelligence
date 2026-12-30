"""Explicit, pinned public model transfers from a local or SSH-accessible HF hub cache."""
from contextlib import ExitStack
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess

from wi import hf_store
from wi.result import UNAVAILABLE, USAGE, WiError


# Pinned sources for the sd-cli recipe. Keep local component names stable across upstream renames.
IDEOGRAM = (
    ("image", "ideogram_4.6-Q4_K_M.gguf", "leejet/Ideogram-4.6-dev-GGUF",
     "b04f25e3dbe125cfbcd83d4eeea372eef9ebd70b", "ideogram_4.6-Q4_K_M.gguf",
     "9eab2ae11245f83db74bae76af1a6fae24d68f5de6fdcfb90ff8bd84a4323f0e", 5808999520),
    ("shared", "Qwen3-VL-8B-Instruct-Q4_K_M.gguf", "unsloth/Qwen3-VL-8B-Instruct-GGUF",
     "b93a7ee713758252c555be4210c00540df954dc2", "Qwen3-VL-8B-Instruct-Q4_K_M.gguf",
     "108e7ff92b78eefd3db4741885104acba514255c11b617d3c7b197a5f46efe89", 5027785568),
    ("shared", "flux2_ae.safetensors", "unsloth/FLUX.2-VAE",
     "bda21a63a9d498e7e718221c75f0a7fed443369f", "split_files/vae/flux2-vae.safetensors",
     "d64f3a68e1cc4f9f4e29b6e0da38a0204fe9a49f2d4053f0ec1fa1ca02f9c4b5", 336213556),
)
FOLDERS = {"image": ("image",), "shared": ("image", "shared"), "llm": ("llm",), "3d": ("3d",)}


def ssh_command(host, code):
    """Run a standalone WI helper on a verified cache machine without forwarding."""
    if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", host):
        raise WiError("cache_config", "Use a trusted SSH host alias for the model cache.", "", USAGE)
    return ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oClearAllForwardings=yes",
            "-oForwardAgent=no", "-oConnectTimeout=8", "-oServerAliveInterval=20", "-oServerAliveCountMax=3",
            "--", host, "python3 -I -S -B -c " + shlex.quote(code)]


def _request(host, spec, src=None, dest=None):
    """Run the same single-purpose helper on the cache machine. No tunnel or persistent listener."""
    if host == "":
        return hf_store.serve(spec, src, dest)
    code = Path(hf_store.__file__).read_text() + """
import sys
try:
    serve(REQUEST, sys.stdin.buffer, sys.stdout.buffer)
    sys.stdout.buffer.flush()
except FileNotFoundError:
    sys.exit(41)
except ValueError:
    sys.exit(42)
except OSError:
    sys.exit(43)
""".replace("REQUEST", repr(spec))
    command = ssh_command(host, code)
    result = subprocess.run(command, stdin=src or subprocess.DEVNULL, stdout=dest or subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=3600)
    if result.returncode == 41:
        raise FileNotFoundError
    if result.returncode == 42:
        raise ValueError
    if result.returncode:
        raise WiError("cache_failed", "The model cache request failed.",
                      "Check SSH access, the hub path, free space and the requested revision.", UNAVAILABLE)


def transfer(cfg, item, *, mode="get", auth=False):
    kind, name, repo, revision, filename, checksum, size = item
    cache = cfg.get("model_cache", {})
    if not cache.get("hf_root"):
        raise WiError("cache_config", "Configure the Hugging Face hub folder first.", "", USAGE)
    host = cache.get("hf_host", "")
    spec = dict(root=cache["hf_root"], mode=mode, repo=repo, revision=revision, file=filename,
                sha256=checksum, size=size, auth=auth)
    try:
        hf_store._validate(spec)
        if kind not in FOLDERS or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,253}\.(gguf|safetensors)", name, re.I):
            raise ValueError
    except (TypeError, ValueError):
        raise WiError("invalid_argument", "Provide a model file, full commit, byte size and SHA-256 digest.", "", USAGE) from None

    result = {"file": name, "size": size, "sha256": checksum}
    try:
        if mode == "verify":
            _request(host, spec)
            return dict(result, source="verified cache")
        if not cfg.get("model_library"):
            raise WiError("library_required", "Choose a model folder in Models and servers first.", "", USAGE)
        with ExitStack() as stack:
            folder = hf_store._root(Path(cfg["model_library"]))
            stack.callback(os.close, folder)
            for part in FOLDERS[kind]:
                folder = hf_store._child(stack, folder, part, mode != "seed")
            try:
                fd = os.open(name, hf_store.READ, dir_fd=folder)
            except FileNotFoundError:
                if mode == "seed":
                    raise WiError("missing_file", f"Cannot seed a missing file: {name}", "", USAGE)
            else:
                with os.fdopen(fd, "rb") as src:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise ValueError
                    hf_store._transfer(src, spec)
                    if mode == "seed":
                        src.seek(0)
                        _request(host, spec, src=src)
                    return dict(result, source="seeded cache" if mode == "seed" else "installed")

            # Verify before publishing. Concurrent downloads and an existing different file never get replaced.
            tmp = ".wi-" + os.urandom(12).hex()
            fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            try:
                with os.fdopen(fd, "w+b") as dest:
                    _request(host, spec, dest=dest)
                    dest.seek(0)
                    hf_store._transfer(dest, spec)
                    os.fsync(fd)
                os.link(tmp, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            finally:
                os.unlink(tmp, dir_fd=folder)
            return dict(result, source="cache" if mode == "get" else "cache or approved upstream")
    except FileNotFoundError:
        raise WiError("cache_miss", f"Could not find {name} or its model folder.",
                      "Check the mounts and cache. Only --allow-upstream may fetch a missing weight.", UNAVAILABLE) from None
    except ValueError:
        raise WiError("cache_invalid", f"Verification failed for {name}. No existing file was replaced.",
                      "Check the pinned hash and file size.", UNAVAILABLE) from None
    except (OSError, subprocess.TimeoutExpired):
        raise WiError("cache_failed", f"Could not transfer {name}.",
                      "Check file permissions, space, SSH and the configured cache path.", UNAVAILABLE) from None
