"""Optional SSH model installation. Inference and cache access confer no install permission.

Only a fixed command and a small JSON pin cross SSH. All paths, permissions and
Ollama settings come from the receiver's managed configuration.
"""
import json
from pathlib import Path
import re
import subprocess
import sys

from wi import config, gguf_library, hosts, lora, model_pull
from wi.result import FAILURE, OK, UNAVAILABLE, USAGE, WiError

LIMIT = 8192
MAX_BYTES = 32 << 30
REQUEST = {"pin", "kind", "name", "family", "allow_upstream", "import_gguf"}
FAILURES = {
    "denied": "The server has not enabled this repository, file size or install option.",
    "cache_miss": "The pinned file was not available in the server’s cache.",
    "import": "The file was saved, but the server could not verify the Ollama import.",
    "failed": "The server could not install the pinned file. Check its cache and model folder.",
}


def targets(cfg):
    """Aliases must be independently provisioned for the exact registered ID and forwarded port."""
    out = {}
    for key, spec in cfg.get("model_installers", {}).items():
        host = cfg.get("engine_hosts", {}).get(key)
        if (host and isinstance(spec, dict) and spec.keys() == {"port", "ssh_host"}
                and type(spec["port"]) is int and spec["port"] == host["port"]
                and isinstance(spec["ssh_host"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", spec["ssh_host"])):
            out[key] = spec["ssh_host"]
    return out


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _decode(raw):
    if len(raw) > LIMIT:
        raise ValueError
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError
    return data


def _item(request):
    from wi import model_url
    if (request.keys() != REQUEST or type(request["allow_upstream"]) is not bool
            or type(request["import_gguf"]) is not bool or not isinstance(request["name"], str)
            or not isinstance(request["kind"], str) or not isinstance(request["pin"], dict)
            or request["import_gguf"] and request["kind"] != "llm"):
        raise ValueError
    family = request["family"]
    if request["kind"] == "lora":
        if not isinstance(family, str) or family not in lora.FAMILIES:
            raise ValueError
    elif family is not None:
        raise ValueError
    return model_url.transfer_item(request["pin"], request["kind"], request["name"])


def _accept(cfg, request):
    """The receiver permits cache-only by default, never reads a token and never calls another SSH host."""
    config.refuse_if_paused(cfg)
    item = _item(request)
    policy, cache = cfg.get("model_receiver", {}), cfg.get("model_cache", {})
    repos, limit = policy.get("repositories"), policy.get("max_bytes", MAX_BYTES)
    digests = policy.get("sha256")
    library = policy.get("library")
    if (cfg.get("invalid") or not isinstance(repos, list) or item[2] not in repos
            or policy.keys() - {"library", "repositories", "sha256", "max_bytes", "allow_upstream", "import_gguf"}
            or digests is not None and (not isinstance(digests, list) or item[5] not in digests)
            or type(limit) is not int or item[6] > limit
            or not isinstance(library, str) or not library.startswith("/") or Path(library).parent == Path(library)
            or not cache.get("hf_root") or cache.get("hf_host", "") != ""
            or request["allow_upstream"] and policy.get("allow_upstream") is not True
            or request["import_gguf"] and (policy.get("import_gguf") is not True or not cfg.get("ollama_port"))):
        raise ValueError

    try:
        model_pull.transfer({**cfg, "model_library": library}, item, mode="fetch" if request["allow_upstream"] else "get",
                            family=request["family"])
    except WiError as e:
        return {"error": "cache_miss" if e.code == "cache_miss" else "failed"}

    tag = ""
    if request["import_gguf"]:
        root = Path(library)
        try:
            config.refuse_if_paused(cfg)
            entry = next(e for e in gguf_library.scan(root)[0] if Path(e["path"]).name == item[1])
            tag = gguf_library.import_file(root, entry["name"], cfg["ollama_port"], expected_sha256=item[5]) + ":latest"
        except (StopIteration, OSError, WiError):
            return {"error": "import"}
    return {"sha256": item[5], "tag": tag}


def receive():
    """Single-request stdio endpoint, suitable for a forced SSH command."""
    try:
        reply = _accept(config.managed(), _decode(sys.stdin.buffer.read(LIMIT + 1)))
    except (ValueError, TypeError, OSError, RecursionError, WiError):
        reply = {"error": "denied"}
    print(json.dumps(reply))
    return FAILURE if "error" in reply else OK


def install(cfg, host_id, item, *, allow_upstream=False, family=None, import_gguf=False):
    """Run a confirmed install. A server-local tag may still be hidden by its inference allowlist."""
    config.refuse_if_paused(cfg)
    alias = targets(cfg).get(host_id)
    if not alias:
        raise WiError("install_disabled", "This server has no matching SSH installer.", "", USAGE)
    host = cfg["engine_hosts"][host_id]
    if import_gguf and host.get("backend", "ollama") != "ollama":
        raise WiError("install_disabled", "Only an Ollama host can import a chat GGUF.", "", USAGE)
    try:
        kind, name, repo, revision, filename, checksum, size = item
        pin = dict(repo=repo, revision=revision, file=filename, sha256=checksum, size=size)
        request = dict(pin=pin, kind=kind, name=name, family=family, allow_upstream=allow_upstream, import_gguf=import_gguf)
        if _item(request) != tuple(item):
            raise ValueError
        data = json.dumps(request).encode()
        if len(data) > LIMIT:
            raise ValueError
    except (TypeError, ValueError):
        raise WiError("invalid_argument", "Choose a pinned file and valid installation settings.", "", USAGE) from None

    command = ["ssh", "-T", "-S", "none", "-oControlMaster=no", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
               "-oIdentitiesOnly=yes", "-oPreferredAuthentications=publickey", "-oPasswordAuthentication=no", "-oKbdInteractiveAuthentication=no",
               "-oClearAllForwardings=yes", "-oForwardAgent=no", "-oForwardX11=no", "-oConnectTimeout=8",
               "-oServerAliveInterval=20", "-oServerAliveCountMax=3", "--", alias, "wi models receive-hf"]
    try:
        response = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3900)
        reply = _decode(response.stdout)
        if reply.keys() == {"error"} and reply["error"] in FAILURES:
            raise WiError("install_failed", FAILURES[reply["error"]], "", UNAVAILABLE)
        if response.returncode or reply.keys() != {"sha256", "tag"} or reply["sha256"] != checksum:
            raise ValueError
        tag = reply["tag"]
        if not isinstance(tag, str) or (not re.fullmatch(r"wi-file-[a-f0-9]{24}:latest", tag) if import_gguf else tag != ""):
            raise ValueError
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, RecursionError):
        raise WiError("install_unknown", "Could not confirm the server install.",
                      "Check SSH, the receiver and the destination before retrying.", UNAVAILABLE) from None
    advertised = bool(tag and tag in (hosts._installed(host["port"]) or ()))
    return {"file": name, "size": size, "sha256": checksum, "source": "server cache or approved upstream" if allow_upstream else "server cache",
            "tag": tag, "advertised": advertised}
