"""Read-only inventories for cache-first model transfers."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess

from wi import hub_inventory, model_inventory, model_pull, render
from wi.result import UNAVAILABLE, USAGE, WiError


def _remote(host, module, expression, timeout=20):
    # The registry serves exact manifests only. Query the origin over SSH
    # without exposing its Ollama API or installing a service on that machine.
    code = Path(module.__file__).read_text() + f"\nimport json\nprint(json.dumps({expression}))\n"
    reply = subprocess.run(model_pull.ssh_command(host, code), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
    if reply.returncode or len(reply.stdout) > 4 * 1024 * 1024:
        raise ValueError
    return json.loads(reply.stdout)


def seed_ollama(cfg, tag):
    """Ask the configured cache origin to fetch a missing public tag."""
    from wi import ollama_seed
    host = cfg["model_cache"].get("ollama_host")
    if not host:
        raise WiError("cache_config", "Configure ollamaHost to seed the Ollama cache.", "", USAGE)
    if not ollama_seed.valid_tag(tag):
        raise WiError("invalid_argument", "Use an explicit Ollama library tag such as gemma4:12b.", "", USAGE)
    try:
        status = _remote(host, ollama_seed, f"seed({tag!r})", timeout=3600)
        if status not in ("cached", "seeded"):
            raise ValueError
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        raise WiError("cache_failed", "Could not confirm the tag on the Ollama cache host.",
                      "Check the server version, free space and SSH access. Inspect wi models cache ollama before retrying.",
                      UNAVAILABLE) from None
    return {"tag": tag, "source": status}


def _read(source, cfg):
    cache = cfg["model_cache"]
    if source == "local":
        return model_inventory.ollama(cfg["ollama_port"])
    if source == "ollama":
        return _remote(cache["ollama_host"], model_inventory, "ollama(11434)")
    host, root = cache.get("hf_host", ""), cache["hf_root"]
    if not isinstance(root, str) or not root.startswith("/") or len(root) > 4096 or not root.isprintable():
        raise ValueError
    if host == "":
        return hub_inventory.inventory(root)
    return _remote(host, hub_inventory, f"inventory({root!r})")


def _rows(source, data):
    if not isinstance(data, list) or len(data) > 4096:
        raise ValueError
    fields = {"name", "bytes", "modified", "sha256"}
    if source == "hf":
        fields.update(("repo", "file", "revision"))
    for row in data:
        if (not isinstance(row, dict) or row.keys() != fields
                or type(row["bytes"]) is not int or not 0 <= row["bytes"] < 2**63
                or type(row["modified"]) is not int or not 0 <= row["modified"] <= 253402300799
                or not all(isinstance(row[k], str) and len(row[k]) <= 1300 and row[k].isprintable()
                           for k in fields - {"bytes", "modified"})
                or not row["name"] or not re.fullmatch(r"(?:[a-f0-9]{64})?", row["sha256"])):
            raise ValueError
        yield dict(row, source=source)


def inventory(cfg, target=None, *, sort="date", search=""):
    cache = cfg.get("model_cache", {})
    if target not in (None, "local", "ollama", "hf"):
        raise WiError("invalid_argument", "Choose ollama, hf or local for wi models cache.", "", USAGE)
    sources = [name for name, key in (("ollama", "ollama_host"), ("hf", "hf_root")) if cache.get(key)]
    if target == "local":
        sources = ["local"] if cfg.get("ollama_port") else []
    elif target:
        sources = [s for s in sources if s == target]
    if not sources:
        raise WiError("cache_config", "No model inventory configured for this source.",
                      "Set ollamaHost or hfRoot in terminal.modelCache, or use wi models cache local with on-device Ollama.", USAGE)

    rows, warnings = [], []
    if target is None and cache.get("registry") and not cache.get("ollama_host"):
        warnings.append("Set ollamaHost to list the Ollama registry's origin.")
    available = False
    for source in sources:
        try:
            items = list(_rows(source, _read(source, cfg)))
        except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired, WiError) as exc:
            error = exc if isinstance(exc, WiError) else WiError(
                "cache_unavailable", f"Could not read the {source} model inventory.",
                "Check the service, SSH access and cache settings.", UNAVAILABLE)
            if len(sources) == 1:
                raise error from None
            warnings.append(error.message)
        else:
            available = True
            rows.extend(row for row in items if search.casefold() in row["name"].casefold())
    if not available:
        raise WiError("cache_unavailable", "Could not read any configured model inventory.",
                      "Check SSH access and cache settings.", UNAVAILABLE)
    rows.sort(key=lambda row: row["name"].casefold())
    if sort != "name":
        rows.sort(key=lambda row: row["bytes" if sort == "size" else "modified"], reverse=True)
    return rows, warnings


def _size(size):
    for unit in ("B", "kB", "MB", "GB", "TB", "PB"):
        if size < 1000:
            return f"{size} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1000
    return f"{size:.2f} EB"


def table(rows):
    if not rows:
        return ["No matching models."]
    columns = [{"key": "source", "label": "Source"}, {"key": "day", "label": "Modified UTC"},
               {"key": "size", "label": "Size", "align": "right"}, {"key": "name", "label": "Name"}]
    displayed = []
    for row in rows:
        stamp = row["modified"]
        day = datetime.fromtimestamp(stamp, timezone.utc).date().isoformat() if stamp else "unknown"
        displayed.append(dict(row, day=day, size=_size(row["bytes"])))
    return render.table(columns, displayed, render.style_for(), gap=2)
