# Older pieces still in the tree

These parts predate the assistant window and the engine. They still work and
are still tested, but they are not how the system is meant to be used: the
[front door](DESKTOP.md#the-front-door) and the
[assistant window](ASSISTANT.md) replace them. Each entry says what it is,
whether it is reachable in a default configuration, and what to use instead.

"Reachable by default" means: with `terminal.enable` and a local model
configured, and none of the options named in the entry set.

## `wi agent`: a headless agent with a command allow list

`wi agent "which process is listening on port 22"` runs opencode once, outside
the engine, with a local model and a shell limited by an allow list of
command patterns such as `docker ps*`, `ss *`, `journalctl*` and `git log*`.
It blocks redirection with `>`, output options for Git and sort, and several
awk constructs. These pattern checks cannot guarantee read-only behavior.
The default list also allows `wi desk focus`, `move`, `go` and `open`
with `--background`. The terminal shows commands as they run and then the answer.

- **Reachable by default: yes.** The command requires `opencode` on `PATH`,
  `ollama_port` and a model. Home Manager's `terminal.agent.enable` adds
  the agent settings to the configuration. Setting it to false omits
  those settings. In a manually managed config, `agent_enabled: false`
  explicitly disables the command.
- **Still used for:** its model naming. The engine and work both use the
  large-context copy this module defines (`NAME-32k`, from `agent_context`).
- **Instead:** ask the assistant, which has no shell and answers through the
  [typed queries](TOOLS.md#typed-queries).

## The answer menu: `launcher_route` `auto` and `menu`

With `ask.launcher.route = "auto"` or `"menu"`, `wi launcher ask` does not go
to the assistant. It answers the question itself (a typed query, or a
suggested command that is never run) and opens a two-column Walker menu,
`menus:answer`, with the answer, table rows, "Ask the agent", "Continue in
OpenCode" and "Search the web". `wi launcher rows` and `wi launcher act …`
serve that menu from an answer stored for ten minutes in
`$XDG_RUNTIME_DIR/wi/answer.json` (or `$TMPDIR/wi-<uid>/answer.json` without
a runtime directory). With `auto`, the local model suggests `wi agent` or
`wi open` for questions the quick path cannot answer. Review the preview and
choose a destination to send the question. The agent can use network commands
and OpenCode has its own permissions. While paused, the menu only offers
**Search the web**. It keeps the temporary menu entry and skips ask history.
Only selecting the search sends the question to your search provider.
The module installs the menu's Lua file only for these two routes,
and its comments list the Walker action bindings the menu needs.

- **Reachable by default: no.** The default route is `chat`. The launcher's
  `auto` route is independent of [Auto approval](ASSISTANT.md#approvals).
- **Instead:** leave `route` unset.

## `wi asks`: the ask history

A short history of asks made through the answer menu and `wi agent`: the
question and its outcome, at most 12 asks for 2 hours, in
`$XDG_RUNTIME_DIR/wi/` only. `wi asks` lists them, `wi asks show ID` prints
one, `wi asks open ID` reopens it, `wi asks stop ID` (or `--all`) ends a
running one, `wi asks remove ID`, `wi asks seen` and `wi asks clear` tidy up.

- **Reachable by default: yes**, but nothing in the default flow writes to
  it: conversations and errands are not asks.
- **Still current:** `wi asks --bar`, which also counts the conversations the
  engine is working on (see
  [the bar indicator](DESKTOP.md#a-status-bar-indicator)), and `wi release`,
  which stops running asks.
- **Instead:** the assistant window's sidebar is the history.

## `wi-ask`: the small panel

A window with one field and three modes (Ask, Image, Agent) over `wi query`,
`wi image` and `wi agent`. `programs.workstation-intelligence.ask.enable` installs
it and, together with `enable`, adds "Ask a question" and "Make an image" rows
to the Intelligence menu (`ask.imageEntry = false` leaves the second out).
Those rows are hidden while the pause file exists.

- **Reachable by default: no.** It needs `ask.enable`.
- **Instead:** `wi-assistant`.

## `wi open`: hand-off to the OpenCode desktop app

`wi open "review the open pull requests in acme-api"` creates a session in
your own OpenCode desktop app's background service, pinned to the local model,
in the project the text names, and opens the app on it. Unlike the engine,
this is your own opencode with whatever providers it has. `wi` therefore reads
the session back and deletes it unless it is on the local provider, and by
default (`handoff_send` `auto`) only queues the text instead of sending it
unless the service shows its title, summary and compaction agents are set to
the local provider. `prefill` always queues; `send` always sends. In a folder
with its own opencode configuration the text is only ever queued.

- **Reachable by default: yes**, as a command, when the OpenCode app and its
  service are installed. Nothing in the default flow calls it.
- **Instead:** a conversation, with the [work tool](WORK.md) for tasks on
  files.

## ComfyUI as the image backend

`wi image` can send prompts to a ComfyUI server instead of running `sd-cli`.
It has two fixed presets, `fast` and `quality`, built from the workflow
templates in `wi/workflows/`; reference pictures are not supported. Settings:
`terminal.image.url` (default `http://127.0.0.1:8188`), `startCommand` (run
when a picture is asked for and the server is not answering), `stopCommand`
(for `wi image stop` and `wi release`), and the config key `image_models` for
the model file names. `wi image open` starts it and opens its page;
`wi image free` asks it to release its models. A prompt is sent only to an
address of this machine unless `comfyui_allow_remote` is set in the config
file, in which case prompts go to that host. With `startCommand` set and
`ask.enable`, the Intelligence menu gains "Open ComfyUI" and "Stop ComfyUI".

- **Reachable by default: yes.** With no `terminal.image.runner`, this is the
  backend, and the assistant's `image` tool uses it too.
- **Instead:** set `terminal.image.runner` and presets; see
  [IMAGES.md](IMAGES.md).

## The review panel library

`panel/review.py` and `panel/walker.py` are a GTK window and a set of small
rule-based workflows ("understand a window") meant to be called by a desktop
adapter of your own, with an optional "Think deeper" button that sends the
captured text to a local Ollama. They are not installed as a program of their
own; `panel/review.py` is also used by `wi-ask` for its styling.

- **Reachable by default: no.**
- **Related:** `wi explain` uses the same rules from a terminal; see
  [TERMINAL.md](TERMINAL.md#explain-a-log).
