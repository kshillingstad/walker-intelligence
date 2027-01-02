"""Which reads the user has enabled, and optional local model endpoints. Nothing is on by default."""
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re

from wi.result import UNAVAILABLE, USAGE, WiError

GLOB = re.compile(r"[a-z0-9.*-]{1,64}")
AGENT_PATTERN = re.compile(r"[A-Za-z0-9 ._/*:=-]+")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
# An Ollama model as it is pulled (library or namespace/name, with or without a tag), and an image preset's name.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:-]{0,127}")
HOST_ID = re.compile(r"[a-z][a-z0-9-]{0,23}")
RESERVED_HOSTS = {"local", "unavailable"}  # On-device and removed-host entries in the chat picker.
HOST_MODEL = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?")
PRESET = re.compile(r"[a-z][a-z0-9_-]{0,31}")
IMAGE_SIZES = {"square": (1024, 1024), "wide": (1344, 768), "tall": (768, 1344),
               "desktop": (1536, 864), "ultrawide": (1728, 720)}
APPROVAL_MODES = ("smart", "ask", "auto")  # Persistent modes only. "all" belongs to one open conversation.
AGENT_ALLOW = ["docker ps*", "docker stats --no-stream*", "docker images*", "docker inspect*", "docker logs*", "docker port*",
              "nproc*", "lscpu*", "uname*", "uptime*", "free*", "df*", "du*", "ss *", "ip *", "who*", "sensors*", "nvidia-smi*",
              "journalctl*", "systemctl status*", "systemctl list-*", "systemctl --failed*", "systemctl is-*", "systemctl show*",
              "git log*", "git status*", "git diff*",
              # Listing only: `git branch NAME` creates a branch and -d/-D/-m delete and rename.
              "git branch", "git branch --list*", "git branch -a", "git branch -r", "git branch -v", "git branch -vv",
              "git branch --show-current", "ls*", "cat /proc/*", "cat /etc/os-release", "ps *",
              "pgrep *", "pwd", "hostname*", "date*", "findmnt*", "lsblk*", "lsusb*", "lspci*", "timedatectl*",
              "nixos-rebuild list-generations*", "nix-store --query*", "grep *", "head *", "tail *", "wc *", "sort *",
              # No file arguments: `uniq IN OUT` writes OUT.
              "uniq", "uniq -c", "uniq -d", "uniq -u", "uniq -i", "cut *", "awk *", "wi projects*",
              # Looking at and arranging windows, and an open that lands on the assistant's own workspace. Not steal, send or
              # close-opened, which are the user's, and no open in front.
              "wi desk windows*", "wi desk monitors*", "wi desk workspaces*", "wi desk focus *", "wi desk move *", "wi desk go *",
              "wi desk open * --background*", "wi desk open --background *", "wi desk opened*",
              # Read-only GitHub CLI. Nothing here writes: no pr review, merge, comment or create, and no gh api.
              "gh pr list*", "gh pr view*", "gh pr status*", "gh pr checks*", "gh pr diff*", "gh issue list*", "gh issue view*",
              "gh repo view*", "gh run list*", "gh run view*"]


def path(env=None):
    env = os.environ if env is None else env
    if env.get("WI_CONFIG"):
        return Path(env["WI_CONFIG"])
    base = env.get("XDG_CONFIG_HOME") or (os.path.join(env["HOME"], ".config") if env.get("HOME") else "")
    return Path(base) / "wi" / "config.json" if base else None


def argv_list(value):
    return [v for v in value if isinstance(v, str) and v] if isinstance(value, list) else []


def pause_file(value, env):
    """The marker the desktop toggle creates while Intelligence is paused. Empty means never paused."""
    value = value if isinstance(value, str) else ""
    home = env.get("HOME") or ""
    return os.path.join(home, value[2:]) if value.startswith("~/") and home else value


def allow_list(value):
    """Command patterns the agent may run. Anything outside the safe alphabet is dropped, never widened."""
    return [v for v in value if isinstance(v, str) and AGENT_PATTERN.fullmatch(v)]


def choice(value, allowed):
    """One of the allowed words; anything else is the first."""
    return value if value in allowed else allowed[0]


def model_list(value, fallback):
    """Model names in order without repeats; anything that is not a plain model name is dropped. The first is the default."""
    names = [v for v in value if isinstance(v, str) and MODEL.fullmatch(v)] if isinstance(value, list) else []
    return list(dict.fromkeys(names)) or ([fallback] if MODEL.fullmatch(fallback) else [])


def host_label(text):
    return isinstance(text, str) and 0 < len(text) <= 80 and text.isprintable() and text == text.strip()


def host_model(name):
    return (isinstance(name, str) and len(name) <= 128 and bool(HOST_MODEL.fullmatch(name))
            and not re.search(r"cloud\b|[-:]cloud|:local$", name, re.IGNORECASE))


def engine_hosts(value, local_port):
    """Only explicitly configured loopback forwards. Drop ambiguous destinations, including both sides of a port collision."""
    if not isinstance(value, dict) or len(value) > 8:
        return {}
    ports = [h.get("port") for h in value.values() if isinstance(h, dict)]
    hosts = {}
    for key, host in value.items():
        if not (isinstance(key, str) and HOST_ID.fullmatch(key) and key not in RESERVED_HOSTS and isinstance(host, dict)):
            continue
        backend = host.get("backend", "ollama")
        if backend not in ("ollama", "llama.cpp") or host.keys() - {"label", "port", "models", "tool_models", "backend"}:
            continue
        port, name = host.get("port"), host.get("label", key)
        if not (type(port) is int and 1024 <= port <= 65535 and port != local_port and ports.count(port) == 1 and host_label(name)):
            continue
        models, tools = host.get("models"), host.get("tool_models", [])
        if not (isinstance(models, dict) and models and all(host_model(tag) and host_label(text) for tag, text in models.items())):
            continue
        if backend == "ollama" and len({tag.lower().removesuffix(":latest") for tag in models}) != len(models):
            continue
        if not (isinstance(tools, list) and all(isinstance(tag, str) and tag in models for tag in tools)):
            continue
        hosts[key] = {"label": name, "port": port, "models": models, "tool_models": list(dict.fromkeys(tools))}
        if backend != "ollama":
            hosts[key]["backend"] = backend
    return hosts


def preset_options(value):
    """Per preset: whether it can start from a reference picture ("init": as the picture to change; "edit": as -r, for an
    instruction model; "": not at all), its menu label, extra arguments for that case, its default strength, and how many words of a
    description its text encoder reads. Only what is well-formed is kept; the rest takes wi.image's defaults."""
    out = {}
    for name, raw in (value.items() if isinstance(value, dict) else ()):
        if not (isinstance(name, str) and PRESET.fullmatch(name) and isinstance(raw, dict)):
            continue
        one, ref, strength, words = {}, raw.get("reference"), raw.get("strength"), raw.get("prompt_words")
        label = raw.get("label")
        if isinstance(label, str) and label.isprintable() and 0 < len(label.strip()) <= 40:
            one["label"] = label.strip()
        if ref is False or ref in ("edit", "init"):
            one["reference"] = ref or ""
        if argv_list(raw.get("reference_args")):
            one["reference_args"] = argv_list(raw["reference_args"])
        if isinstance(strength, (int, float)) and not isinstance(strength, bool) and 0.05 <= strength <= 1:
            one["strength"] = float(strength)
        if type(words) is int and 1 <= words <= 100000:
            one["prompt_words"] = words
        out[name] = one
    return out


def paused(cfg):
    return bool(cfg.get("pause_file")) and os.path.exists(cfg["pause_file"])


def refuse_if_paused(cfg):
    if paused(cfg):
        raise WiError("paused", "Intelligence is paused. Turn it back on to use this.", "", UNAVAILABLE)


def load(env=None):
    """The declared configuration plus any additional models saved in the app."""
    from wi import model_preferences
    env = os.environ if env is None else env
    cfg = managed(env)
    model_preferences.apply(cfg, env)
    return cfg


def managed(env=None):
    """Read the host configuration alone. The app never edits this file."""
    env = os.environ if env is None else env
    data, target = {}, path(env)
    try:
        if target and target.is_file() and target.stat().st_size < 65536:
            data = json.loads(target.read_text())
    except (OSError, ValueError):
        data = {"_invalid": True}
    if not isinstance(data, dict):
        data = {"_invalid": True}
    enabled = data.get("enabled") if isinstance(data.get("enabled"), list) else []
    if env.get("WI_ENABLE") is not None:
        enabled = env["WI_ENABLE"].split(",")
    port = env.get("WI_OLLAMA_PORT") or data.get("ollama_port")
    port = int(port) if re.fullmatch(r"[0-9]{1,5}", str(port)) and 0 < int(port) < 65536 else None
    socket = str(env.get("WI_EMBEDDING_SOCKET") or data.get("embedding_socket") or "")
    if socket and not os.path.isabs(socket):      # Home Manager gives a path relative to the runtime directory
        socket = os.path.join(env.get("XDG_RUNTIME_DIR") or "/nonexistent", socket)
    runner = value if isinstance(value := data.get("image_runner"), str) and os.path.isabs(value) else ""
    presets = value if isinstance(value := data.get("image_runner_presets"), dict) else {}
    labels = value if isinstance(value := data.get("engine_model_labels"), dict) else {}
    return {
        "enabled": [g for g in map(str.strip, argv_list(enabled)) if GLOB.fullmatch(g.removeprefix("!"))],
        "embedding_socket": socket,
        "tmux_enabled": data.get("tmux_enabled") is True,
        "tmux_discover_agents": data.get("tmux_enabled") is True and data.get("tmux_discover_agents", True) is True,
        "tmux_index_enabled": data.get("tmux_index_enabled", True) is True,
        "tmux_allow_reads": data.get("tmux_allow_reads") is True,
        "index_sources": argv_list(data.get("index_sources")),
        "ollama_port": port,
        "model_cache": dict(data["model_cache"]) if isinstance(data.get("model_cache"), dict) else {},
        "model_installers": data["model_installers"] if isinstance(data.get("model_installers"), dict) else {},
        "model_receiver": data["model_receiver"] if isinstance(data.get("model_receiver"), dict) else {},
        "ollama_model": env.get("WI_OLLAMA_MODEL") or data.get("ollama_model") or "",
        # Ask the model for every question, not only with --think. It loads on the discrete GPU on demand.
        "ollama_auto": (env.get("WI_OLLAMA_AUTO") or str(data.get("ollama_auto", ""))).lower() in ("1", "true"),
        "comfyui_url": str(env.get("WI_COMFYUI_URL") or data.get("comfyui_url") or "http://127.0.0.1:8188"),
        "comfyui_allow_remote": data.get("comfyui_allow_remote") is True,
        "comfyui_start": argv_list(data.get("comfyui_start")),
        "comfyui_stop": argv_list(data.get("comfyui_stop")),
        # runner: a one-shot local program (sd-cli) started per image; comfyui: the server. Configuring the program selects it.
        "image_backend": choice(data.get("image_backend"), (("runner", "comfyui") if runner else ("comfyui", "runner"))),
        "image_runner": runner,
        # Per preset, the fixed arguments (model files as absolute paths, sampler flags). wi adds prompt, seed, size and output.
        # Any names: "fast" is the default when it is there, else the first.
        "image_runner_presets": {k: argv_list(v) for k, v in presets.items() if isinstance(k, str) and PRESET.fullmatch(k) and argv_list(v)},
        "image_runner_options": preset_options(data.get("image_runner_options")),
        # Desktop drafts may use a text-only on-device helper before rendering.
        "image_enhance": data.get("image_enhance") is not False,
        # After a picture made directly in a conversation, ask its model whether the picture shows what was asked for.
        "image_check": data.get("image_check") is not False,
        "assistant_approval": choice(data.get("assistant_approval"), APPROVAL_MODES),
        # Focus mode (docs/ASSISTANT.md): the assistant window opens full screen, voice first. Only true turns it on.
        "assistant_focus": data.get("assistant_focus") is True,
        "image_dir": str(env.get("WI_IMAGE_DIR") or data.get("image_dir") or "~/Pictures/wi"),
        "image_models": data.get("image_models") if isinstance(data.get("image_models"), dict) else {},
        "image_timeout": data["image_timeout"] if type(data.get("image_timeout")) is int and 10 <= data["image_timeout"] <= 3600 else 300,
        # Keep the question model loaded for the fast preset (ComfyUI loads partially); quality always unloads it there.
        # The runner keeps it for both presets.
        "image_keep_llm": (env.get("WI_IMAGE_KEEP_LLM") or str(data.get("image_keep_llm", True))).lower() not in ("0", "false"),
        "desk_browser": argv_list(data.get("desk_browser")) or ["xdg-open"],
        "desk_browser_new_window": argv_list(data.get("desk_browser_new_window")),
        # Your names for monitors: alias -> a connector (DP-2) or part of the brand or model. Plain words only.
        "desk_monitors": {str(k)[:40]: str(v)[:80] for k, v in (data.get("desk_monitors") or {}).items()
                          if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,39}", str(k)) and str(v).isprintable()}
        if isinstance(data.get("desk_monitors"), dict) else {},
        # The assistant's own workspace, where every window it opens goes (and `wi desk open --background`, `wi desk send`):
        # a name, a number, or a hidden (special:) workspace. An errand from the launcher that asks to see something
        # opens in front instead, unless that is switched off.
        "desk_work_workspace": ws if isinstance((ws := data.get("desk_work_workspace")), str)
        and re.fullmatch(r"(special:)?[A-Za-z0-9_-]{1,32}", ws) else "assistant-work",
        "desk_foreground_errands": data.get("desk_foreground_errands") is not False,
        "launcher_open": argv_list(data.get("launcher_open")) or ["walker", "-m", "menus:answer"],
        # Started detached after the ask history changes, so the bar can refresh. No arguments are added.
        "asks_changed": argv_list(data.get("asks_changed")),
        "launcher_terminal": argv_list(data.get("launcher_terminal")) or ["alacritty"],
        # A command printing related memory items as JSON for a question, and the similarity below which they are dropped.
        "launcher_memory": argv_list(data.get("launcher_memory")),
        "launcher_memory_min": float(data.get("launcher_memory_min")) if isinstance(data.get("launcher_memory_min"), (int, float)) else 0.4,
        "launcher_web": web if isinstance((web := data.get("launcher_web")), str) and web.startswith("https://") and "%s" in web
        and not any(c.isspace() for c in web) else "https://www.google.com/search?q=%s",
        "pause_file": pause_file(data.get("pause_file"), env),
        "agent_enabled": data["agent_enabled"] if isinstance(data.get("agent_enabled"), bool) else None,
        "agent_base_model": str(data.get("agent_base_model") or ""),
        "agent_context": data["agent_context"] if type(data.get("agent_context")) is int and 2048 <= data["agent_context"] <= 1048576 else 32768,
        "agent_allow": allow_list(data["agent_allow"]) if isinstance(data.get("agent_allow"), list) else list(AGENT_ALLOW),
        "agent_timeout": data["agent_timeout"] if type(data.get("agent_timeout")) is int and 1 <= data["agent_timeout"] <= 1800 else 180,
        # Where to look for git repositories (default: your home directory), how deep, and path prefixes to skip.
        "project_roots": argv_list(data.get("project_roots")),
        "project_depth": data["project_depth"] if type(data.get("project_depth")) is int and 1 <= data["project_depth"] <= 12 else 6,
        "project_exclude": argv_list(data.get("project_exclude")),
        # Handing work to the OpenCode app: whether the text is sent or left waiting, which agent, and where without a project.
        "handoff_send": choice(env.get("WI_HANDOFF_SEND") or data.get("handoff_send"), ("auto", "prefill", "send")),
        "handoff_agent": agent if isinstance((agent := data.get("handoff_agent")), str) and NAME.fullmatch(agent) else "build",
        "handoff_directory": pause_file(data.get("handoff_directory"), env),
        # chat: every ask goes to the assistant (a conversation in its app, or an errand done unattended); no menu, no quick
        # path. auto: a quick answer in the menu, else a local model picks the agent or an OpenCode session. menu: always the menu.
        "launcher_route": choice(data.get("launcher_route"), ("chat", "auto", "menu")),
        # The assistant's engine: a private opencode server in its own folder, the user's extra instructions (plain text), how
        # long conversations are kept, the largest picture that may be attached, and the app that shows a conversation.
        "engine_home": home if os.path.isabs(home := pause_file(data.get("engine_home"), env)) else os.path.join(
            env.get("XDG_DATA_HOME") or os.path.join(env.get("HOME") or "/nonexistent", ".local", "share"), "wi", "engine"),
        "instructions_file": own if os.path.isabs(own := pause_file(data.get("instructions_file"), env)) else os.path.join(
            env.get("XDG_CONFIG_HOME") or os.path.join(env.get("HOME") or "/nonexistent", ".config"), "wi", "instructions.md"),
        # The models a conversation can use: installed Ollama models, each used through its large-context copy. The first
        # is the default (and the only one the launcher and voice use); labels are what the app shows for them.
        "engine_models": model_list(data.get("engine_models"), str(data.get("agent_base_model") or env.get("WI_OLLAMA_MODEL") or data.get("ollama_model") or "")),
        "engine_model_labels": {k: v[:80] for k, v in labels.items() if isinstance(k, str) and MODEL.fullmatch(k) and isinstance(v, str)},
        "engine_hosts": engine_hosts(data.get("engine_hosts"), port),
        "engine_keep_days": data["engine_keep_days"] if type(data.get("engine_keep_days")) is int and 1 <= data["engine_keep_days"] <= 3650 else 30,
        # Thinking before answering. Without it the model compared the wrong figures and reused an old picture prompt in the
        # test flows. With it, a tool offered with many optional arguments comes out as broken XML: see the image tool in mcp.py.
        "engine_reasoning": data["engine_reasoning"] if data.get("engine_reasoning") in ("none", "low", "medium", "high") else "medium",
        # The model's own default of 1.0 garbled about one tool call in six (0 in 40 at 0.6), which showed as an error line and a retry.
        "engine_temperature": data["engine_temperature"] if type(data.get("engine_temperature")) in (int, float) and 0 <= data["engine_temperature"] <= 2 else 0.6,
        "chat_attach_bytes": size if type(size := data.get("chat_attach_bytes")) is int and 1024 <= size <= 32 * 1024 * 1024 else 4 * 1024 * 1024,
        "chat_open": argv_list(data.get("chat_open")) or ["wi-assistant", "--session", "{id}"],
        # Push to talk. The recorder gets the audio path appended; {model}, {file} and {device} are whole arguments of the
        # transcriber ({device} becomes -ng for "cpu", else -dev N). voice_driver is the one Vulkan driver file it may load.
        "voice_enabled": data.get("voice_enabled") is True,
        "voice_record": argv_list(data.get("voice_record")) or ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16"],
        "voice_transcribe": argv_list(data.get("voice_transcribe")) or ["whisper-cli", "-m", "{model}", "-f", "{file}", "-nt", "-np", "{device}"],
        "voice_model": pause_file(data.get("voice_model"), env),
        "voice_device": str(device) if type(device := data.get("voice_device")) is int and 0 <= device <= 15 else "cpu",
        "voice_driver": driver if isinstance((driver := data.get("voice_driver")), str) and os.path.isabs(driver) else "",
        "voice_max_seconds": data["voice_max_seconds"] if type(data.get("voice_max_seconds")) is int and 1 <= data["voice_max_seconds"] <= 300 else 30,
        "voice_timeout": data["voice_timeout"] if type(data.get("voice_timeout")) is int and 1 <= data["voice_timeout"] <= 600 else 60,
        "voice_then": choice(data.get("voice_then"), ("ask", "type", "copy", "print")),
        # Typing the words into the focused window: the text is appended as one argument, after "--" so it is never an option.
        "voice_type": argv_list(data.get("voice_type")) or ["wtype", "--"],
        "voice_type_space": data.get("voice_type_space") is not False,
        # Seconds of quiet after speech after which the assistant window stops a recording it started. 0: off.
        "voice_stop_on_pause": float(value) if type(value := data.get("voice_stop_on_pause")) in (int, float) and 0.5 <= value <= 10 else 0.0,
        # wi work: tasks handed to a sandboxed opencode run. Models as [{"name": "provider/model", "label", "remote"}] (default:
        # the local model), where results go, a Python with numpy, pandas and matplotlib, the sandbox program, a time limit
        # in seconds, and the folders whose files may be handed over (default: the home folder, never its hidden parts).
        "work_models": data["work_models"] if isinstance(data.get("work_models"), list) else [],
        "work_output_dir": str(data.get("work_output_dir") or "~/Documents/wi-work"),
        "work_python": value if isinstance(value := data.get("work_python"), str) and os.path.isabs(value) else "",
        "work_bwrap": value if isinstance(value := data.get("work_bwrap"), str) and os.path.isabs(value) else "",
        "work_timeout": data["work_timeout"] if type(data.get("work_timeout")) is int and 10 <= data["work_timeout"] <= 3600 else 600,
        "work_roots": argv_list(data.get("work_roots")),
        # The browser tools (wi browser-mcp): off unless enabled. The file is the one a Chromium browser writes in its
        # profile folder while remote debugging is allowed; an explicit ws:// or http:// address wins. Loopback only.
        "browser_enabled": data.get("browser_enabled") is True,
        "browser_endpoint_file": pause_file(data.get("browser_endpoint_file"), env) or os.path.join(
            env.get("HOME") or "/nonexistent", ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser/DevToolsActivePort"),
        "browser_endpoint": value if isinstance(value := data.get("browser_endpoint"), str) and len(value) <= 300 else "",
        # browser_open and browser_follow refuse addresses of this computer and the local network unless this is set.
        "browser_local_addresses": data.get("browser_local_addresses") is True,
        "invalid": bool(data.get("_invalid")),
    }


def enabled(config, name):
    """Last match wins, so a broad grant can have exceptions, and an exception can be reversed."""
    for rule in reversed(config["enabled"]):
        if fnmatchcase(name, rule.removeprefix("!")):
            return not rule.startswith("!")
    return False


def change(globs, enable, env=None):
    """Edit the user's own config file. A declaratively managed (read-only) file is left alone."""
    from wi import asks
    target = path(env)
    if not target:
        raise WiError("no_config_dir", "No configuration directory is available.", "Set XDG_CONFIG_HOME or HOME.", USAGE)
    if bad := [g for g in globs if not isinstance(g, str) or not GLOB.fullmatch(g)]:
        raise WiError("invalid_argument", f"“{bad[0]}” is not a query name or pattern.", "See wi queries.", USAGE)
    if target.is_symlink() or (target.exists() and not os.access(target, os.W_OK)):
        raise WiError("managed_config", f"{target} is managed declaratively.",
                      "Change programs.workstation-intelligence.terminal.enabledQueries instead.", USAGE)
    data = {}
    if target.is_file():
        try:
            data = json.loads(target.read_text())
        except ValueError:
            raise WiError("invalid_config", f"{target} is not valid JSON.", "Fix or remove it.", USAGE) from None
    if not isinstance(data, dict) or not isinstance(data.get("enabled", []), list):
        raise WiError("invalid_config", f"{target} must be a JSON object with an optional list of enabled queries.", "", USAGE)
    # A new rule supersedes every earlier rule entirely covered by it. '*' is the only wildcard.
    # Leave broader grants intact so they continue to cover additions to the query catalog.
    current = [rule for rule in map(str.strip, argv_list(data.get("enabled")))
               if not any(fnmatchcase(rule.removeprefix("!"), glob) for glob in globs)]
    grants = [rule for rule in current if "*" in rule and not rule.startswith("!")]
    for glob in dict.fromkeys(globs):
        if enable:
            current.append(glob)
        elif grants and ("*" in glob or any(fnmatchcase(glob, grant) for grant in grants)):
            current.append("!" + glob)
    data["enabled"] = current
    target.parent.mkdir(parents=True, exist_ok=True)
    asks.write(target, json.dumps(data, indent=2) + "\n")
    return data["enabled"]
