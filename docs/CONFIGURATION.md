# Configuration

[Approvals](#approvals) · [Window colors](#window-colors) ·
[Query rules](#enabling-and-disabling-queries) · [Module options](#module-options) ·
[Environment variables](#environment-variables) · [Other files](#other-files)

With Home Manager, set options under `programs.workstation-intelligence`.
With `terminal.enable = true`, the [module](../nix/module.nix) installs
`wi` and writes `~/.config/wi/config.json`. Edit the Nix options and apply
your configuration to update that file.

Without Home Manager, write a single JSON object under 64 KiB using the
**Config key** column below. [The loader](../wi/config.py) supplies defaults
for omitted keys. Run `wi status` to check the active file path and whether
the JSON parsed. `XDG_CONFIG_HOME` replaces `~/.config` when set.

Some options only take effect when you enable their group.

- `ask.launcher.*` only with `ask.launcher.enable`. This includes
  `memoryCommand` and `changedCommand`, which the assistant's memory tool and
  the bar indicator depend on.
- `terminal.agent.baseModel`, `contextLength` and `allow` only with
  `terminal.agent.enable`.
- `terminal.ollama.model` and `auto` only when `terminal.ollama.port` is set.
- `terminal.work.python` and the path to bubblewrap only with
  `terminal.work.enable`. The work models, roots and timeout are independent.

After changing models, image presets, the browser tools or your instructions,
finish active tasks and run `wi engine stop`. The next chat starts the
engine with the new settings. To reload window colors, quit and reopen
the app. Hiding it with Escape leaves the process running.

## Approvals

Choose **Auto** from the approval menu to let the assistant finish local
tasks in background chats. The setting applies immediately, including to
eligible requests that are already waiting. The window saves your choice
in `assistant.json`, which takes precedence over the Nix or JSON default.

| `terminal.assistant.approval` / `assistant_approval` | What runs without a prompt |
|---|---|
| `"ask"` | Tools the engine already allows, such as enabled read-only queries. Every approval request gets a card. |
| `"smart"` (default) | Also pictures and validated changes to a chat's image settings. In the visible chat, the assistant can focus or move windows and change workspaces. |
| `"auto"` | Smart actions and validated local sandbox work in all chats, including while the app is hidden. |

**Auto can run code and read files.** Set `terminal.work.roots` to folders
you are comfortable sharing with [local work](WORK.md#what-a-run-can-see).
An empty list defaults to your home directory. When a directory is accepted
as an input, the sandbox sees its contents, including hidden files.

To start in Auto on a new installation, add these settings to a
[working assistant configuration](SETUP.md#install).

```nix
programs.workstation-intelligence.terminal = {
  assistant.approval = "auto";
  work.enable = true;
  work.roots = ["~/Documents/Assistant"];
};
```

**Review picture prompts** still applies in Smart and Auto. [Web access](BROWSER.md)
requires your permission in each chat, including when Auto is on. Remote work,
browser typing and pressing browser controls always require approval.
**Allow everything in this conversation** is temporary and cannot be a
configured default. Choosing **Ask every time** clears the conversation
exceptions. See [Approvals](ASSISTANT.md#approvals) for the full rules.

Automatic approvals stop when the app quits. [Launcher errands](DESKTOP.md#errands)
use separate rules. The legacy launcher route `"auto"` and
`terminal.ollama.auto` are independent of the approval menu.

## Window colors

The assistant, Ask, Understand and task bar use the same Base16 palette.
They prefer Inter for interface text and JetBrains Mono for code and
numeric readouts. They fall back to local sans-serif and monospace fonts.
Home Manager inherits the desktop's colors when a module provides them
through `config._module.args.c`. Only keys `base00` through `base0F` with
six-digit hex values such as `"#88c0d0"` are imported.

Set `palette` to supply your own colors. This replaces the inherited
palette. Missing colors use the built-in Nord defaults.

```nix
programs.workstation-intelligence.palette = {
  base00 = "#20242d";  # window background
  base06 = "#f3f5fa";  # text
  base0C = "#89dceb";  # accent
};
```

With `assistant.enable` or `ask.enable`, a nonempty palette produces
`~/.config/wi/theme.json` even if the terminal is disabled. Set
`programs.workstation-intelligence.palette = {};` to opt out of inheritance.
Without Home Manager, you can write the same colors directly to
`theme.json` beside `config.json`.

```json
{"base00": "#20242d", "base06": "#f3f5fa", "base0C": "#89dceb"}
```

The windows ignore unknown names and malformed values. An unreadable
theme or a file larger than 4 KiB falls back to Nord.

## Enabling and disabling queries

Run `wi queries` to see the catalog and the effective settings. Queries
start disabled. Rules apply in order, and **the last matching rule wins**.
`*` matches any sequence of characters. A leading `!` excludes matches.

This example enables all Docker queries except memory usage, plus the
system memory query.

```nix
programs.workstation-intelligence.terminal.enabledQueries = [
  "docker.*" "!docker.memory" "system.memory"
];
```

The equivalent value in `config.json` is
`{"enabled": ["docker.*", "!docker.memory", "system.memory"]}`.
For a writable, unmanaged file, `wi disable docker.memory` adds an
exception to an existing `docker.*` grant. `wi enable docker.memory`
reverses it. `wi disable '*'` clears every grant. If the results differ
from the file, check whether `WI_ENABLE` overrides the list.

## Module options

Option names are relative to `programs.workstation-intelligence`. "Unset" means the
option is null and the config key keeps its default.

### Top level

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `enable` | boolean | `false` |  | Install `workstation-intelligence` and the notification menus (digest, catch-up) for Elephant. |
| `palette` | attrs of `"#rrggbb"` strings | desktop Base16 colors or `{}` | separate `wi/theme.json` | [Window colors](#window-colors) for the GTK apps. |
| `useSeenFile` | boolean | `false` |  | Skip notification ids listed in `$XDG_RUNTIME_DIR/waybar-notifications-seen`. |
| `parent` | string | `""` |  | Elephant menu the Intelligence menu hangs under; empty for a top-level menu. |
| `extraLua` | lines | `""` |  | Trusted Lua appended to the Intelligence menu's `GetEntries`. |
| `embeddingSocket` | string | unset | `embedding_socket` | llama.cpp embedding socket, relative to `$XDG_RUNTIME_DIR`. With notification digests enabled, starts the alert ranker. The module writes this key only with `terminal.semanticMatching`. |

### The assistant window: `assistant`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `assistant.enable` | boolean | `false` | `chat_open` | Install `wi-assistant`; with `terminal.enable`, `wi chat` and the launcher open it. |
| `assistant.package` | package | from this flake |  | The `wi-assistant` package. |
| `assistant.preload` | boolean | `false` |  | Needs `assistant.enable`. Starts the window hidden with the graphical session (the `wi-assistant` user service runs `wi-assistant --hidden`, with the engine), so the first press after login is instant. Costs an idle window process and a running engine from login. The compositor must export its environment, `PATH` included, to systemd. [More](ASSISTANT.md#the-assistant-window). |

### The launcher: `ask.launcher`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `ask.launcher.enable` | boolean | `false` |  | Write the launcher settings below into the wi config (needs `terminal.enable`). |
| `ask.launcher.command` | string | `wi launcher ask` |  | Read-only: the command to put in Elephant's `websearch.toml` (`wi launcher ask`). |
| `ask.launcher.route` | one of "chat", "auto", "menu" | unset | `launcher_route` | Where a launcher ask goes: `chat` (the assistant), or the legacy `auto` / `menu` answer menu. |
| `ask.launcher.changedCommand` | list of string | `[]` | `asks_changed` | Program started, with no arguments, whenever work starts or ends or the voice state changes, so a status bar can refresh. |
| `ask.launcher.memoryCommand` | list of string | `[]` | `launcher_memory` | Your memory search program; the question follows `--`. It prints a JSON list of `{kind, title, text, score}`. Used by the `memory_search` tool. |
| `ask.launcher.memoryMinimum` | float | `0.4` | `launcher_memory_min` | Similarity below which a memory hit is dropped. |
| `ask.launcher.webSearch` | string | `"https://www.google.com/search?q=%s"` | `launcher_web` | Web search address with `%s` for the words when you choose Search the web in the legacy answer menu. |
| `ask.launcher.open` | list of string | `["walker" "-m" "menus:answer"]` | `launcher_open` | Legacy: program that opens the answer menu. |
| `ask.launcher.terminal` | list of string | `["alacritty"]` | `launcher_terminal` | Legacy: terminal started with a suggested command on its prompt. |

### The command: `terminal`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.enable` | boolean | `false` |  | Install `wi` and write `~/.config/wi/config.json`. |
| `terminal.package` | package | from this flake |  | The `wi` package. |
| `terminal.enabledQueries` | list of string | `[]` | `enabled` | [Ordered rules](#enabling-and-disabling-queries) for read-only queries. Use `!` for exceptions. |
| `terminal.semanticMatching` | boolean | `false` | `embedding_socket` | Let `wi query` match phrasings with `embeddingSocket`. |
| `terminal.pauseFile` | string | unset | `pause_file` | While this file exists, the app blocks new requests and approvals. [Pause](DESKTOP.md#switching-it-off) leaves running work in place. |

### The local model: `terminal.ollama`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.ollama.port` | port | `11435` for the managed service, otherwise unset | `ollama_port` | Port of the local Ollama. Required for chat and local work. |
| `terminal.ollama.model` | string | `""` | `ollama_model` | An installed Ollama model: the assistant's default unless `terminal.agent.baseModel` or `terminal.assistant.models` say otherwise. |
| `terminal.ollama.auto` | boolean | `false` | `ollama_auto` | Let `wi query` use the local model to interpret questions without `--think`. |
| `terminal.ollama.service.enable` | boolean | `false` | | Run Ollama as a local systemd user service and install its CLI. |
| `terminal.ollama.service.gpu` | boolean | `false` | | Enable GPU acceleration for the managed service. CPU is the default. |
| `terminal.ollama.service.gpuBackend` | `"cuda"` or `"vulkan"` | `"cuda"` | | Select a backend when `gpu` is enabled. |
| `terminal.modelCache` | submodule | unset | `model_cache` | Optional [Ollama registry and Hugging Face cache](MODELS.md#optional-model-cache) for `wi models cache` and `wi models pull`. |

#### Run Ollama with Home Manager

If you already run Ollama, set `port` and `model` and configure acceleration
on that server. WI leaves the service, CLI and `OLLAMA_HOST` alone by default.

To have WI run Ollama locally, import the [Home Manager module](SETUP.md#install)
and use these settings. Remove any existing `wi-ollama` unit definition
before switching. Choose an unused port above 1023 if 11435 is taken.

```nix
programs.workstation-intelligence.terminal = {
  enable = true;
  ollama = {
    model = "qwen3.5:4b";
    service = {
      enable = true;
      gpu = true; # CUDA on NVIDIA. Set false for CPU.
      # gpuBackend = "vulkan";
    };
  };
};
```

The host supplies the GPU driver and must allow the required CUDA packages
for NVIDIA. The service listens on loopback and disables Ollama cloud features.
The CLI and WI use the same port. You choose when to download the model.

After applying Home Manager, start a new shell and run the following commands.
Adjust the port and model to match your configuration.

```sh
systemctl --user restart wi-ollama
export OLLAMA_HOST=127.0.0.1:11435
ollama pull qwen3.5:4b
ollama run qwen3.5:4b "Say hello"
ollama ps
```

Check the **PROCESSOR** column while the model is loaded to see how much
runs on the GPU.

### The engine: `terminal.assistant`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.assistant.models` | list of string | `[]` | `engine_models` | Installed Ollama models a conversation can use; the first is the default. |
| `terminal.assistant.modelLabels` | attrs of string | `{}` | `engine_model_labels` | Display names for those models. |
| `terminal.assistant.hosts` | attrs of submodules | `{}` | `engine_hosts` | Optional [private model hosts](#private-model-hosts) for individual chats. |
| `terminal.assistant.approval` | one of "smart", "ask", "auto" | unset | `assistant_approval` | Starting [approval mode](#approvals), default `smart`. A saved menu selection takes precedence. |
| `terminal.assistant.focus` | boolean | `false` | `assistant_focus` | [Focus mode](ASSISTANT.md#focus-mode): the window opens full screen with the conversation list folded away, and a figure of light follows your voice while it listens. |
| `terminal.assistant.home` | string | unset | `engine_home` | Folder for the engine's configuration, conversations and cache. Defaults to `$XDG_DATA_HOME/wi/engine` or `~/.local/share/wi/engine`. |
| `terminal.assistant.instructionsFile` | string | unset | `instructions_file` | Your own instructions, appended to the built-in ones (first 4,000 characters). |
| `terminal.assistant.keepDays` | integer between 1 and 3650 | unset | `engine_keep_days` | Conversations untouched this many days are deleted when the engine starts. Default 30 days. |
| `terminal.assistant.attachBytes` | integer between 1024 and 33554432 | unset | `chat_attach_bytes` | Largest picture that may be attached to a message. Default 4 MiB. |
| `terminal.assistant.open` | list of string | `[]` | `chat_open` | Program that shows a conversation; `{id}` becomes its id. Set from `assistant.package` when empty. |

### Private model hosts

Keep an on-device Ollama model configured as the default. To use a home
server from a laptop, first establish a trusted tunnel. Bind its listener
to `127.0.0.1` on the laptop and forward it to the inference service on
the server. WI relies on the tunnel to authenticate the server. Keep the
model service private and use a restricted inference endpoint when possible.

In the chat model picker, open **Models and servers**. Choose **Add server**,
give it a recognizable name, select the backend and enter the laptop's
listening port (for example, `11436`). **List installed** queries only the
model inventory. You can also enter an exact tag while offline. Enable tools
individually for models that should use them. Save, then select the model
in a chat and confirm the connection. An unavailable server stays offline
until its tunnel and model are available.

The editor saves additions in `$XDG_CONFIG_HOME/wi/models.json` (normally
`~/.config/wi/models.json`). Removing an entry leaves the weights installed.
Nix-managed entries remain read-only in the editor. To manage the same
server through Home Manager instead, use this configuration.

```nix
programs.workstation-intelligence.terminal.assistant.hosts.home = {
  label = "Home server";
  port = 11436;
  models = {
    "gemma3:12b-it-q4_K_M" = "Gemma 3 · 12B";
    "qwen3.5:9b-q4_K_M" = "Qwen 3.5 · 9B";
  };
  toolModels = [ "qwen3.5:9b-q4_K_M" ];
};
```

Use installed tags from the server. The `label` defaults to the host ID.
Only models in `toolModels` (`tool_models` in JSON) get the usual chat
tools. All others are chat-only. Use up to eight hosts, each with a
distinct loopback port from 1024 to 65535 separate from local Ollama.
Choose a host ID of up to 24 lowercase letters, digits and hyphens,
starting with a letter. The IDs `local` and `unavailable` are reserved.

The default backend is `"ollama"`. The picker checks `GET /api/tags` for availability. After you connect
a conversation, OpenCode sends inference requests through `/v1` using
Ollama's `:local` selector. The host must support that selector. Configure
the context size and disable cloud features there. WI never pulls or creates
models on that machine. See [what a host receives](SECURITY.md#what-can-leave-this-machine).

For a GGUF served by a dedicated `llama-server`, give the process a stable
alias, for example `--alias inkling-2-mini`. Use a separate forwarded port
for this service, even on the same physical host. WI reads `GET /v1/models`
and matches the exact alias and llama.cpp metadata. A server still loading
weights, or one returning only a generic OpenAI model ID, is unavailable.

```nix
programs.workstation-intelligence.terminal.assistant.hosts.mini = {
  backend = "llama.cpp";
  label = "Home server";
  port = 11437;
  models."inkling-2-mini" = "Inkling 2 Mini";
};
```

This example starts chat-only. Test the server's chat template and tool
calls before adding the alias to `toolModels`. Vision requires a matching
projector. Check the server's context size and memory use with your model.

After changing providers, finish active tasks, run `wi engine stop`, then
reopen the assistant. `wi engine models` lists the configured choices.
Only the graphical assistant can grant private host access.

### Images: `terminal.image`

In Image mode, changes in **This chat** apply to the current conversation
while the window is open. **Use as image defaults** saves your
[image preferences](IMAGES.md#image-defaults) for new chats, overriding the
configured starting values in the assistant.

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.image.backend` | one of "runner", "comfyui" | unset | `image_backend` | `runner` (a program per picture) or `comfyui` (a server). Unset: the runner when `runner` is set. |
| `terminal.image.runner` | string | unset | `image_runner` | Absolute path of stable-diffusion.cpp's `sd-cli`. |
| `terminal.image.presets` | attrs of list of string | `{}` | `image_runner_presets` | Named presets: the fixed `sd-cli` arguments of each. |
| `terminal.image.presetOptions` | attrs of (submodule) | `{}` | `image_runner_options` | Per-preset settings keyed by the preset name. |
| `terminal.image.presetOptions.<name>.label` | string | `""` | `image_runner_options` | Image model menu label, up to 40 printable characters. By default WI shows the detected model and preset, or the preset name alone. |
| `terminal.image.presetOptions.<name>.reference` | boolean or "edit" | `true` | `image_runner_options` | `true`: a reference is the picture to change; `"edit"`: it goes to an instruction model as `-r`; `false`: none. |
| `terminal.image.presetOptions.<name>.referenceArgs` | list of string | `[]` | `image_runner_options` | Arguments added only when a reference is given. |
| `terminal.image.presetOptions.<name>.strength` | number between 0.05 and 1 | unset | `image_runner_options` | Default distance from the reference (0.75 when unset). |
| `terminal.image.presetOptions.<name>.promptWords` | positive integer | unset | `image_runner_options` | How many words this preset's text encoder reads; the result reports the rest as unused. |
| `terminal.image.fast` | list of string | `[]` | `image_runner_presets` | Older spelling of `presets.fast`. |
| `terminal.image.quality` | list of string | `[]` | `image_runner_presets` | Older spelling of `presets.quality`. |
| `terminal.image.enhance` | boolean | unset | `image_enhance` | In the assistant's Image mode, ask a local text model to [add visual details](IMAGES.md#prompt-enhancement) before rendering. Defaults to true. |
| `terminal.image.check` | boolean | unset | `image_check` | Ask the chat model to check a finished picture against your request. Defaults to true on this device. Private hosts require a separate opt-in. |
| `terminal.image.timeout` | integer between 10 and 3600 | unset | `image_timeout` | Seconds one picture may take. Default 300. |
| `terminal.image.directory` | string | unset | `image_dir` | Where pictures are saved. Default `~/Pictures/wi`. |
| `terminal.image.keepQuestionModel` | boolean | `true` | `image_keep_llm` | Try to keep Ollama loaded during generation. ComfyUI's quality preset always unloads it. |
| `terminal.image.url` | string | unset | `comfyui_url` | ComfyUI backend: its address. Default `http://127.0.0.1:8188`. |
| `terminal.image.startCommand` | list of string | `[]` | `comfyui_start` | ComfyUI backend: program that starts it on demand. |
| `terminal.image.stopCommand` | list of string | `[]` | `comfyui_stop` | ComfyUI backend: program for `wi image stop` and `wi release`. |

### Desktop: `terminal.desk`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.desk.workWorkspace` | string | unset | `desk_work_workspace` | The assistant's own workspace. Default the named workspace `assistant-work`. |
| `terminal.desk.foregroundErrands` | boolean | `true` | `desk_foreground_errands` | Let a launcher chat that asks to see something open up to three approved pages in front within two minutes. Set to `false` for [background placement](DESKTOP.md#where-windows-go). |
| `terminal.desk.browser` | list of string | `[]` | `desk_browser` | Program that opens a page (the address is appended). Empty: `xdg-open`. |
| `terminal.desk.browserNewWindow` | list of string | `[]` | `desk_browser_new_window` | Command to open a separate window, such as `["firefox" "--new-window"]`. An existing tab cannot be moved to the assistant's workspace. |
| `terminal.desk.monitors` | attrs of string | `{}` | `desk_monitors` | Your names for monitors: alias to connector or part of the model name. |

### Voice: `terminal.voice`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.voice.enable` | boolean | `false` | `voice_enabled` | Turn `wi voice` on. |
| `terminal.voice.record` | list of string | `[]` | `voice_record` | Recorder command; the file path is appended. Empty: `pw-record` at 16 kHz mono. |
| `terminal.voice.transcribe` | list of string | `[]` | `voice_transcribe` | Transcriber command with `{model}`, `{file}`, `{device}`. Empty: `whisper-cli`. |
| `terminal.voice.model` | path or string | unset | `voice_model` | The ggml speech model file. |
| `terminal.voice.device` | integer between 0 and 15 | unset | `voice_device` | Graphics device index for the transcriber. Unset: the CPU. |
| `terminal.voice.driver` | string | unset | `voice_driver` | The one Vulkan driver file the transcriber may load (`VK_DRIVER_FILES`). |
| `terminal.voice.maxSeconds` | integer between 1 and 300 | unset | `voice_max_seconds` | A recording nobody stops is discarded after this long. Default 30. |
| `terminal.voice.timeout` | integer between 1 and 600 | unset | `voice_timeout` | Seconds the transcriber may take. Default 60. |
| `terminal.voice.action` | one of "ask", "type", "copy", "print" | unset | `voice_then` | What the words are for when `start` has no `--then`: `ask`, `type`, `copy`, `print`. Default `ask`. |
| `terminal.voice.type` | list of string | `[]` | `voice_type` | Typing command; the words are appended as one argument. Empty: `wtype --`. |
| `terminal.voice.typeSpace` | boolean | unset | `voice_type_space` | End typed words with a space. Default true. |
| `terminal.voice.stopOnPause` | number between 0.5 and 10 | unset | `voice_stop_on_pause` | Seconds of quiet after speech after which the [assistant window](ASSISTANT.md#focus-mode) stops a recording it started; the words land in its input, unsent. Unset: off. Push-to-talk keys are unaffected. |

### Work: `terminal.work`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.work.enable` | boolean | `false` | `work_bwrap`, `work_python` | Supply bubblewrap and the analysis Python. If disabled, work can still run when its dependencies are on `PATH`. |
| `terminal.work.python` | package | Python with numpy, pandas, matplotlib | `work_python` | The Python a run finds first on its `PATH`. |
| `terminal.work.models` | list of attrs | `[]` | `work_models` | Models a run may use, with the default first. Empty uses the local model. Any provider other than `ollama-local` is [remote](WORK.md#remote-models) regardless of its `remote` flag. |
| `terminal.work.outputDir` | string | unset | `work_output_dir` | Where each run gets its result folder. Default `~/Documents/wi-work`. |
| `terminal.work.timeout` | integer between 10 and 3600 | unset | `work_timeout` | Seconds a run may take. Default 600. |
| `terminal.work.roots` | list of string | `[]` | `work_roots` | Restrict [work inputs](WORK.md#what-a-run-can-see) to these folders. The default is your home directory, subject to private path checks. |

### Browser tools: `terminal.browser`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.indexSources` | list | `[]` | `index_sources` | Show live opt-outs for external collectors that honor WI’s [indexing markers](SECURITY.md#background-indexing). Values are `clipboard` and `terminal`. |
| `terminal.tmux.enable` | boolean | `false` | `tmux_enabled` | Enable [tmux reads, indexing and connected builds](TMUX.md). |
| `terminal.tmux.discoverAgents` | boolean | `true` | `tmux_discover_agents` | With tmux enabled, show manually launched foreground coding agents in Activity using process metadata. |
| `terminal.tmux.index` | boolean | `true` | `tmux_index_enabled` | With tmux enabled, start the watcher and offer search. Turn off to stop indexing pane text. |
| `terminal.tmux.allowReads` | boolean | `false` | `tmux_allow_reads` | Allow tool-enabled chats to list, read and search panes without prompting. |
| `terminal.tmux.indexService` | string or null | `null` | | Tie the indexer to this systemd user service. |
| `terminal.browser.enable` | boolean | `false` | `browser_enabled` | Give the assistant the browser tools. |
| `terminal.browser.endpointFile` | string | unset | `browser_endpoint_file` | The browser's `DevToolsActivePort` file. Default: the Brave Flatpak's. |
| `terminal.browser.endpoint` | string | unset | `browser_endpoint` | Instead: the address of a browser started with `--remote-debugging-port` (loopback only). |
| `terminal.browser.localAddresses` | boolean | `false` | `browser_local_addresses` | Let the browser tools open addresses of this computer and the local network. |

### Zsh: `terminal.zsh`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `terminal.zsh.enable` | boolean | `false` |  | Source the Zsh integration (the `??` leader). |
| `terminal.zsh.leader` | string | `"??"` |  | The prefix that turns a prompt line into a question. |
| `terminal.zsh.missingCommand` | boolean | `false` |  | Suggest a typo fix or a temporary `nix shell` for a program that is not installed. |

### Legacy: `ask`, `terminal.agent`, `terminal.handoff`

| Option | Type | Default | Config key | What it does |
|---|---|---|---|---|
| `ask.enable` | boolean | `false` |  | Install the `wi-ask` panel. Its menu rows appear when top-level `enable` is true. |
| `ask.package` | package | from this flake |  | The `wi-ask` package. |
| `ask.imageEntry` | boolean | `true` |  | Legacy: show “Make an image” (the `wi-ask` panel's image mode) in the Intelligence menu. |
| `terminal.agent.enable` | boolean | `false` | `agent_enabled` | When true, write the legacy agent settings. False omits them. In unmanaged JSON, `"agent_enabled": false` disables [`wi agent`](LEGACY.md). |
| `terminal.agent.baseModel` | string | `terminal.ollama.model` | `agent_base_model` | Model the large-context copies default to. Used by the assistant too. |
| `terminal.agent.contextLength` | integer | `32768` | `agent_context` | Context length of the copies (`NAME-32k`). Used by the assistant and work too. |
| `terminal.agent.allow` | list of string | built-in patterns | `agent_allow` | Shell command patterns `wi agent` may run. Defaults include desktop actions. |
| `terminal.handoff.send` | one of "auto", "prefill", "send" | unset | `handoff_send` | Legacy `wi open`: `auto`, `prefill` or `send`. |
| `terminal.handoff.agent` | string | unset | `handoff_agent` | Legacy `wi open`: the OpenCode agent. Default `build`. |
| `terminal.handoff.directory` | string | unset | `handoff_directory` | Legacy `wi open`: folder when no project is recognised. |

### Config keys with no module option

| Key | Default | What it does |
|---|---|---|
| `comfyui_allow_remote` | `false` | ComfyUI backend: allow an address that is not this machine (prompts then leave it). |
| `image_models` | `{}` | ComfyUI backend: model file names, by slot (`fast`, `unet`, `clip`, `t5`, `vae`). |
| `agent_timeout` | `180` | Seconds a `wi agent` run may take. |
| `project_roots` | `[]` | Where `wi projects` looks for git repositories. Empty: the home folder. |
| `project_depth` | `6` | How deep it looks. |
| `project_exclude` | `[]` | Path prefixes it skips. |
| `engine_reasoning` | `"medium"` | Default on-device reasoning effort. Accepts `none`, `low`, `medium` or `high`. Qwen 4 uses `low` for `medium`. Supported models offer [per-chat overrides](ASSISTANT.md#thinking-and-effort). |
| `engine_temperature` | `0.6` | Sampling temperature sent with each request (0 to 2). The model's own default of 1.0 garbled tool calls more often. |

## Environment variables

These override the config file for one process:

| Variable | Overrides |
|---|---|
| `WI_CONFIG` | the path of the config file. The window looks for `theme.json` and `assistant.json` in the same directory. |
| `WI_ENABLE` | the entire `enabled` list, for example `WI_ENABLE='docker.*,!docker.memory'`. An empty string disables all queries. |
| `WI_OLLAMA_PORT`, `WI_OLLAMA_MODEL`, `WI_OLLAMA_AUTO` | `ollama_port`, `ollama_model`, `ollama_auto` |
| `WI_EMBEDDING_SOCKET` | `embedding_socket` |
| `WI_IMAGE_DIR`, `WI_IMAGE_KEEP_LLM` | `image_dir`, `image_keep_llm` |
| `WI_COMFYUI_URL` | `comfyui_url` |
| `WI_HANDOFF_SEND` | `handoff_send` |

The Zsh integration reads `WI_LEADER`, `WI_BIN` and `WI_MISSING_COMMAND`; see
[TERMINAL.md](TERMINAL.md#zsh).

## Other files

| File | Written by | Holds |
|---|---|---|
| `~/.config/wi/assistant.json` | the assistant window | Saved `approval` (`ask`, `smart` or `auto`), `review` (Review picture prompts, off by default) and any [image defaults](IMAGES.md#image-defaults) you explicitly save. |
| `~/.config/wi/theme.json` | Home Manager or you | [Base16 colors](#window-colors) for the GTK windows. |
| `~/.config/wi/instructions.md` | you | your own instructions for the assistant (`instructions_file`) |
| `<engine_home>/opencode.json` | `wi`, each time the engine starts | the engine's generated configuration; edits are overwritten |

To restore the configured approval default while keeping picture review,
quit the assistant, remove the `approval` key from `assistant.json` and
reopen it. A subsequent menu selection saves a new override.
