# Work: tasks handed to OpenCode in a sandbox

Use `wi work` from a terminal or the assistant's `wi_work` tool to run a task
in a bubblewrap sandbox. A second opencode process can read the inputs,
write and run code, and save results in one new folder.

The assistant asks before starting local work by default. [Auto](ASSISTANT.md#approvals)
can approve local work in any chat, including background chats. **Allow everything
in this conversation** covers local work in the selected chat. A remote run
always needs [confirmation for that task](#remote-models).

    wi work --file ~/data/samples.json "summarise this file: fields, sample count, min/mean/max"
    wi work --file ~/data/samples.json "plot bpm over time and save a PNG"
    wi work --dir ~/code/acme-api "list the functions that have no test"
    wi work models            # the models a task can run on, and which are remote
    wi work stop              # stop all active work runs

The answer identifies the model and whether the task left this device.
The terminal shows steps as they run. Use `--json` to keep them with the result.
`wi` lists files it finds in the output folder after the run.

## What a run can see

**Check the whole folder before allowing a directory as input.** The sandbox
mounts it read-only, including hidden files such as `.env` and `.git/config`.
Use `--file` for individual inputs if the folder also contains sensitive data.
You can repeat it for up to eight files.

| Inside | What it is |
| --- | --- |
| `/nix/store` | read-only: every program, the pinned Python first on `PATH` |
| the files and folder you named | read-only, at their real paths |
| `work_output_dir/<date-time>` | read-write: results go here, and the shell starts here |
| `/sandbox`, `/tmp` | private and empty; `HOME` and the XDG directories are under `/sandbox`; gone with the run |
| `/sandbox/run` | read-only: the generated configuration, and for a remote run the one exported login |
| `/proc`, `/dev` | the sandbox's own process and device views |
| a remote run only | `/etc/resolv.conf`, `/etc/hosts`, `/etc/nsswitch.conf`, `/etc/ssl` and `/etc/static`, read-only, for name resolution and certificates |
| programs outside the Nix store | opencode, Python and directories on the sandbox's `PATH`, mounted read-only |

`wi.work.allowed` checks each requested path after resolving symlinks. It must
exist under one of the `work_roots` (your home folder by default). The check
rejects hidden path components beneath the root and fixed private locations
such as `~/.ssh`, `~/.config` and the assistant's state directory. It also
rejects folders containing those fixed locations, including your whole home
directory. It does not scan the contents of an accepted folder.

**Network.** A local run gets its own network namespace: one loopback interface, no route anywhere, none of the
host's ports. The model server on the host's `127.0.0.1` is passed in by hand: inside, `work_inner.py` listens on
`127.0.0.1:<that port>` and passes each connection to a Unix socket in the run's folder, where `wi` answers
(`wi.work_net.ModelGate`). That side does not forward bytes: it reads one HTTP request per connection and asks the
model server again, in its own words, only for `POST /v1/chat/completions` naming the run's own model and
`GET /v1/models`. Everything else is answered `403`, so the server's other calls (Ollama's `/api/pull`, `/api/push`,
`/api/create`, `/api/delete`, `/api/copy`) cannot be reached from a run: a pull of `host/x/<data>` would otherwise
make the server itself carry data out. A completion by its own model is the only thing a local run can ask of anything.

A remote run must reach its provider. When the model's entry lists `hosts`, the run is closed in the same way and the
socket is answered by `HostGate`: a connection must open with `CONNECT` to one of those names on port 443, at a
public address, and is then passed along as bytes (TLS); the run is given `HTTPS_PROXY` for it. The internet, this
computer's ports and the local network do not exist for it. Without `hosts` a remote run shares this computer's
network and can reach all of those; the confirmation then carries a warning that says so (`network: "open"`).
In both cases the exported login is readable by the run's shell, so it can be sent wherever the run can reach.
OpenCode is also given a rule that denies shell commands that look like installing or downloading (`pip`, `nix`, `npm`, `curl`, …). It is a list of command patterns matched against the command text, a heuristic that a model can route around (for example with `python -c` or `bash -c`). Only the network gates above are enforcement: in a local run the network namespace, in a remote run the `hosts` list, and with no `hosts` nothing.

Limits: `work_timeout` seconds (default 600), 1 GiB written, 32 MiB of events; over any of them the whole process
group is killed and what was written is kept. OpenCode's shell tool applies its own per-command timeout. `/tmp` and
`/sandbox` are memory-backed and capped (1 GiB and 512 MiB); a run may hold at most 1024 tasks (processes and threads),
set inside the sandbox where only its own are counted; and where the user's systemd answers (`systemd-run --user`)
the whole run is one scope with `MemoryMax=8G`, no swap and `TasksMax=1024`. Without systemd there is no memory limit.

The command line includes the task text and the paths of the inputs and
output folder. The provider login for remote work is stored in a separate
file. Avoid including secrets in the task itself.

## Remote models

A model is remote when its provider is not the local one; the configuration cannot say otherwise. A remote model is
usable only when it is listed in `work_models` **and** your own opencode offers it (`opencode models`).

Nothing goes to a remote model without your explicit act:

- on the command line, `--remote-confirmed`; without it the command prints what would be sent and stops;
- in the assistant window, the click on the remote card's “Send to …” button. The window calls `Client.confirm_remote(session, request)`, which
  reads the waiting request from the engine again, writes a one-time record for exactly its task, paths and model
  (a digest; `0600` under `$XDG_RUNTIME_DIR/wi/work-confirm`, good for 60 seconds), and only then allows the call.
  The tool takes the record by deleting it. A plain “allow” writes none, so the tool refuses with
  `remote_needs_confirmation`.

The assistant's model cannot make that record: it can only pass the tool's four declared arguments (anything else
is refused), no tool writes that folder, and a run's sandbox cannot see it. This protects against the model, not
against other programs running as your user, which can write that folder as you can.

Logins: opencode keeps them in its database beside every conversation, so nothing of it is bound. For a remote run
`opencode auth export <provider>` is asked for the one integration, written `0600` into the run's folder, and
imported by the sandbox's own opencode. A local run gets none.

## For a program that shows work requests

- `Client.permissions()` and the `permission` event carry `work` for a `wi_work` request:
  `{"task", "directory", "files", "model", "label", "remote", "network", "hosts", "warning"}`. Show LOCAL or REMOTE
  from `remote`. `network` is `model` (local), `hosts` (remote, only the listed names) or `open` (remote, the whole
  network); when `warning` is not empty the confirmation must show it.
- Local request: `reply_permission(session, request, True)`. Remote request: `confirm_remote(session, request)`
  on the owner's click, never `reply_permission`.
- `sessions()` and `get()` have `remote: bool` (a work run of the conversation went to a remote model);
  a `wi_work` tool part in `messages()` has `remote` and `remote_label`; `remote_calls(session)` lists them.
- The tool result's first line is the `Ran on …` line; written PNGs (at most two, small ones) arrive as image parts.

## Configuration

| Key | Default | Meaning |
| --- | --- | --- |
| `work_models` | the local model | `[{"name": "provider/model", "label": "…", "remote": true, "hosts": ["api.example.org"]}]`; the first is the default; `hosts` (remote only): the names its run may reach |
| `work_python` | none | absolute path of a Python with numpy, pandas and matplotlib; its folder is first on `PATH` |
| `work_bwrap` | `bwrap` on `PATH` | absolute path of bubblewrap |
| `work_output_dir` | `~/Documents/wi-work` | each run gets `<date-time>/` inside it |
| `work_timeout` | 600 | seconds |
| `work_roots` | the home folder | folders whose contents may be handed over |

Home Manager: `programs.workstation-intelligence.terminal.work.enable = true` sets `work_bwrap` and `work_python` from
nixpkgs; `work.models`, `work.outputDir`, `work.timeout` and `work.roots` set the rest. It needs `opencode` on `PATH`
and user namespaces (the NixOS default); with `systemd-run` on `PATH` and a user manager, a run also gets its memory limit.

```nix
programs.workstation-intelligence.terminal.work = {
  enable = true;
  roots = ["~/Documents" "~/Code"];
  models = [
    { name = "ollama-local/qwen3.5:9b"; label = "Local"; }
    { name = "example/big-model"; label = "Example cloud"; remote = true; hosts = ["api.example.org"]; }
  ];
};
```

Use `ollama-local/NAME` with the model name installed in Ollama. When exactly
one local model is configured, `wi_work` accepts `"model": "local"` as a
shortcut. A configured label named `Local` takes priority, even for a remote
model. Use the full model name to resolve ambiguity.

The `work.enable` option supplies the dependencies. Turning it off still permits
work if `bwrap` is on `PATH`, but leaves the analysis Python unspecified.
