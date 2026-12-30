"""Private Ollama and llama.cpp hosts reached through configured loopback forwards.

Discovery is read-only. Only configured models are offered and a host can never
become the default, even when the on-device model is unavailable.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json

from wi import agent, ollama

TIMEOUT, LIMIT = 1, 1024 * 1024


def provider(name, host):
    return ("gguf-" if host.get("backend") == "llama.cpp" else "wi-") + name


def configured(cfg):
    """The host and tag together identify a choice, even for identical tags on different machines."""
    choices = []
    for name, host in cfg.get("engine_hosts", {}).items():
        gguf = host.get("backend") == "llama.cpp"
        for tag, label in host["models"].items():
            choice = {"name": f"{name}@{tag}", "id": tag if gguf else agent.known(tag), "provider": provider(name, host),
                      "host": name, "host_label": host["label"], "port": host["port"], "tools": tag in host["tool_models"],
                      "label": f"{host['label']} · {label}", "default": False}
            if gguf:
                choice["backend"] = "llama.cpp"
            choices.append(choice)
    return choices


def _llama_models(data):
    """Verify llama-server's loaded-model metadata, not just an OpenAI-compatible ID.

    This detects a wrong service on the port. Authenticating the machine is the tunnel's job.
    """
    if data.get("object") != "list" or not isinstance(data.get("data"), list):
        return None
    present = set()
    for row in data["data"]:
        if (not isinstance(row, dict) or row.get("object") != "model" or row.get("owned_by") != "llamacpp"
                or not isinstance(row.get("id"), str) or row.get("remote_host") or row.get("remote_model")):
            return None
        meta = row.get("meta")
        if meta is None:  # llama-server may report null while loading.
            continue
        if not isinstance(meta, dict) or not all(type(meta.get(k)) is int and meta[k] > 0 for k in ("n_vocab", "n_ctx_train", "n_embd")):
            return None
        architecture = row.get("architecture", {})
        outputs = architecture.get("output_modalities", ["text"]) if isinstance(architecture, dict) else None
        if isinstance(outputs, list) and "text" in outputs:
            present.add(row["id"])
    return present


def _installed(port, backend="ollama"):
    """A set of local chat models, or None if the inventory cannot be read. Never follow redirects or proxies."""
    if backend not in ("ollama", "llama.cpp"):
        return None
    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=TIMEOUT)) as conn:
            conn.request("GET", "/v1/models" if backend == "llama.cpp" else "/api/tags")
            with conn.getresponse() as reply:
                if reply.status != 200:
                    return None
                raw = reply.read(LIMIT + 1)
                if len(raw) > LIMIT:
                    return None
        data = json.loads(raw)
    except (OSError, HTTPException, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    if backend == "llama.cpp":
        return _llama_models(data)
    if not isinstance(data.get("models"), list):
        return None
    present, refused = set(), set()
    for row in data["models"]:
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            # Never accept a cloud alias, even in an inconsistent response listing the same tag twice.
            (present if ollama._chat_capable(row) else refused).add(agent.known(row["name"]))
    return present - refused


def reachable(model):
    """Check this specific model on this host again before sending."""
    return model["id"] in (_installed(model["port"], model.get("backend", "ollama")) or ())


def models(cfg):
    """One inventory request per configured host, in parallel. Call from the model menu's worker."""
    listed = configured(cfg)
    ports = {m["port"]: m.get("backend", "ollama") for m in listed}
    if not ports:
        return []
    with ThreadPoolExecutor(max_workers=len(ports)) as pool:
        inventory = dict(zip(ports, pool.map(_installed, ports, ports.values())))
    for m in listed:
        tags = inventory[m["port"]]
        m["available"] = tags is not None and m["id"] in tags
        m["note"] = "" if m["available"] else "host offline" if tags is None else "not installed"
    return listed
