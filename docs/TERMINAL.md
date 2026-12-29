# Shell commands

Use `wi` in a terminal to run a read-only query, explain a piped log or find
a missing program. These commands work without a display or a language model.
Some queries need the corresponding system tools, such as Docker or Git.
Package suggestions use `nix-locate` and may contact the Nix binary cache.

The assistant window and the launcher are the main way to use Workstation Intelligence (see the [README](../README.md));
the commands that drive those (`wi chat`, `wi engine`, `wi desk`, `wi image`, `wi work`, `wi voice`) are described in
their own documents. `wi --help` lists every command, and each accepts `--help`.

## Ask a question

```text
$ wi enable 'docker.*'
$ wi query "show me all the ports in use by docker containers"
Docker · local · 3 published bindings

HOST BINDING     CONTAINER    TARGET
127.0.0.1:5432   postgres     5432/tcp
0.0.0.0:8080     web            80/tcp
0.0.0.0:9090     prometheus   9090/tcp

Exposed only
web              9090/tcp
```

With the Zsh integration, type the same thing after `??`:

```text
❯ ?? show me all the ports in use by docker containers
❯ ?? only show localhost
❯ ?? what's using port 8080
❯ ?? show me the underlying command
❯ ?? export that as json
❯ ?? copy that
```

The question's text is never executed. It either selects one of the twelve catalog entries below, which runs a fixed argument list once you have enabled it, or produces a suggested command that waits for you to review. `wi query --show-command` prints what a catalog entry would run without running it.

The catalog, with each query's arguments, is in [TOOLS.md](TOOLS.md#typed-queries); the assistant's `query` tool runs the
same queries. What each one reads:

| Query | Reads |
| --- | --- |
| `docker.ports` | `docker ps` with ID, names, ports and networks only |
| `docker.containers` | `docker ps` (with `-a` for “all containers”): names, image, state and status |
| `docker.restarting` | `docker ps -a`, then restart counts for the candidates |
| `docker.memory` | `docker stats --no-stream` |
| `system.memory` | `/proc` process names and resident sizes |
| `system.disk` | `/proc/mounts` and `statvfs` |
| `system.port` | `ss -H -l -t -u -n -p` |
| `system.gpu` | `nvidia-smi --query-gpu=…` and `--query-compute-apps=…`: memory per program name |
| `systemd.failed` | `systemctl list-units --state=failed`, system and user |
| `files.biggest` | `du -x -k -d 1 .` |
| `git.changes` | `git log --since=…` and `git status` |
| `nix.lastfailure` | the 40 newest build logs and `nix-store --query --outputs` |

`wi queries` lists the catalog and shows which operations are enabled. Change
them with `wi enable NAME` and `wi disable NAME`, or edit
`terminal.enabledQueries` if Home Manager manages the file.

To turn on Docker lookups except memory usage, run `wi enable 'docker.*'` followed by `wi disable docker.memory`.
The saved list becomes `["docker.*", "!docker.memory"]`. The last matching rule wins, so future Docker queries
remain enabled. Use `wi enable docker.memory` to undo the exception or `wi disable '*'` to clear all grants.
The `WI_ENABLE` environment variable overrides the file while set.

### Docker ports

Rows are sorted by host port. IPv4 and bracketed IPv6 bindings, TCP, UDP and SCTP, and port ranges are kept as separate typed fields in JSON. Ports that are exposed but not published are listed apart. A container on host networking is named in a note because its ports cannot be listed this way. A binding does not prove that a process is listening or that the port is reachable from elsewhere. Only the local Docker socket is read: a `tcp://` or `ssh://` `DOCKER_HOST` or a non-default context is refused.

### Follow-ups

The last result is kept for ten minutes in `$XDG_RUNTIME_DIR/wi/` (memory-backed, mode 0600, at most 256 KiB), one per terminal. Filters such as “only show localhost”, “only udp” or “what's using port 8080” narrow that snapshot without calling Docker again and say so. “refresh” reruns the query, “copy that” puts the plain table on the clipboard (`wl-copy` on Wayland, otherwise the terminal's OSC 52 clipboard), and “forget that” deletes the snapshot. Changing the Docker endpoint or directory discards it. Without `XDG_RUNTIME_DIR` nothing is kept and follow-ups say there is no earlier result.

### How a question is interpreted

| Setting | How `wi query` chooses a query |
|---|---|
| Default | Tries fixed rules first, then optional embedding matching if the rules find no match. |
| `ollama_auto` with a configured model | Tries embeddings first, then Ollama. Falls back to rules if the model is unavailable. |
| `--think` | Asks the configured Ollama model first for this question. |
| `--no-ai` or [paused](DESKTOP.md#switching-it-off) | Uses rules only. Skips both Ollama and embeddings. |

The rules recognize fixed phrasings and refuse requests to change the system.
Embedding matching compares your question with catalog examples. Enable it
with `terminal.semanticMatching` and `embeddingSocket`.

Ollama receives the question and the query catalog. A selected operation runs
only if it is enabled and its arguments pass validation. If none fits, the
model can suggest a shell command and a short explanation. In Zsh the
suggestion appears on your prompt for editing. `wi` never executes it for you.

```text
❯ ?? how hot is my cpu
Suggested command · not run · reads only

$ sensors | grep -i 'core\|package' | head -n 5

This command uses the sensors utility to display current CPU temperatures.
```

## Zsh

```zsh
eval "$(wi shell-init zsh)"        # or source the file printed by: wi shell-init zsh --path
```

Set `WI_LEADER` (default `??`), `WI_BIN` and `WI_MISSING_COMMAND=1` before that line to change the defaults. Sourcing takes under a millisecond and starts no process.

- A line that starts with the leader is taken before the shell parses it, so wildcards, quotes, `$(…)` and `;` stay literal text. It is sent to `wi query -` on standard input, and it does not enter history or the `preexec` and `precmd` hooks.
- `??` alone lists the catalog. Anywhere else on a line, `??` is still an ordinary glob.
- Ctrl-C cancels a running query.
- Vi and Emacs keymaps, zsh-autosuggestions, zsh-syntax-highlighting and widgets that call `accept-line` keep working. No key binding is changed.

Other shells can call `wi query "…"` directly, or pipe the question in: `echo "what's eating my ram" | wi query -`.

### A program that is not installed

With `WI_MISSING_COMMAND=1`, pressing Enter on a simple command whose program does not exist shows a suggestion instead of running it:

```text
❯ nix shell nixpkgs#shellcheck --command shellcheck deploy.sh
shellcheck · nixpkgs#shellcheck · already in store  ^N next  Esc restore
```

The new line is on your prompt to edit. Enter runs it. Ctrl-N moves to the next suggestion, which includes other packages and a temporary interactive shell (`nix shell nixpkgs#shellcheck`). Escape puts your original line back, and Enter then runs it as typed, so the usual “command not found” still appears.

- A likely typo of an installed command is offered first (`dokcer` → `docker`).
- Packages come from `nix-locate`, so a program whose package has another name is found. The [nix-index-database](https://github.com/nix-community/nix-index-database) project provides a prebuilt index.
- `nixpkgs#…` resolves through the flake registry, which on NixOS is the system's pinned nixpkgs. Set `WI_NIXPKGS_REF` to use another reference.
- The label says whether the package is already in the store, will be downloaded (with its size) or must be built. Nothing is fetched to find out: the check evaluates the package and, when it is not in the store, asks the binary cache for metadata only. `wi missing --no-network` skips that question. Evaluation can add small `.drv` files to the store.
- Your arguments are kept exactly as typed, because the suggestion is your own line with a prefix.
- Lines with pipes, redirections, substitutions, `sudo`, variable assignments or paths are never touched. Nothing is installed and no profile or configuration changes. Store paths can stay cached after the command exits.

`wi missing -- shellcheck deploy.sh` prints the same suggestions outside Zsh.

## Explain a log

```text
$ nix build 2>&1 | wi explain
Nix evaluation failed: undefined variable

The Nix evaluator reported “undefined variable 'theme'”.
Likely cause  theme is used at modules/ui.nix:12:5 but not defined in scope.
Location      modules/ui.nix:12:5
Next step     Start at modules/ui.nix:12:5 and check where theme enters the scope.

Evidence · stdin
  1 │ error: undefined variable 'theme'
  2 │        at modules/ui.nix:12:5:
```

`wi explain build.log` reads one file. Use `2>&1 |` to include error output. The pipeline's status is `wi`'s: use `${pipestatus[1]}` in Zsh or `set -o pipefail` for the original command's.

- The first specific diagnostic wins over a later generic failure line. Nix, Python, Cargo and systemd journal output have their own rules. A build that succeeded with warnings is reported as such, and input with nothing to point at says so and exits 1.
- Evidence keeps original line numbers. Terminal escapes are removed, and likely secrets (tokens, keys, passwords, credentials in URLs, private keys) are replaced with `[redacted]` before anything is printed. Redaction is pattern-based and best effort: read the output before sharing it.
- Input is bounded. Beyond 8 MiB the first and last 1 MiB are analysed, the rest of the stream is still read so the producer is not interrupted, and a warning gives the omitted amount.
- Nothing is stored and no model is used by default. `--deep` sends the redacted evidence, at most 3,200 characters, to the configured local Ollama model and shows its reading as unverified text.
- The next step is a suggestion. `wi` never runs it.

## Projects

`wi projects` lists the git repositories under your project roots (default: your home directory) and `wi projects find TEXT` resolves a name or phrase to one: exact name, `owner/name`, a name inside the text ("review acme api prs"), then a unique prefix of four or more letters. The walk is live, 2 to 25 ms for a home directory, with no index or cache. It skips hidden directories, symlinks, `node_modules`, `target`, `result`, `__pycache__`, `venv`, `site-packages`, `vendor` and `models`, stops at the first `.git`, and visits at most 5000 directories. Remotes are read from `.git/config`; git is never run.

A match inside a longer sentence on a single plain word ("how much core memory is free", "why does my code produce core dumps") is reported as `weak`, so a caller can ask before acting. It is `strong` when a project word sits next to the name ("the core repo", "project core") or the sentence ends with "in", "for" or "on" and the name ("list the open prs in core"). Two projects that fit equally well give no match and the candidates. Settings in `config.json` (there is no module option for them): `project_roots`, `project_depth` (default 6) and `project_exclude` (path prefixes).

## Status and memory

`wi status` reports runtime, queries, source index, embedding, desktop and generation separately. It looks at paths and environment variables only: no socket is contacted and no model is woken.

`wi memory stats` lists each store's item count, size, space on disk, oldest entry, limit and lifetime without printing any stored text. Missing stores read as empty and are not created. `wi memory migrate` shows what an opt-in move to a versioned store would carry over. It only writes with `--apply`, copies rather than moves, and leaves the original untouched. A collector that follows the same layout reads the versioned store once it exists; delete that file to go back.

## Output and exit status

`--json` prints one JSON value: `version`, `operation`, `result`, `warnings`, `error`, and for a query `meta` with the
validated arguments, how the question was matched and the commands that ran.

`0` result · `1` no answer or no evidence · `2` invalid usage or input · `3` capability unavailable or not enabled ·
`4` operational failure · `130` interrupted.

## Limits

- Suggested commands come from a model and can be wrong. Read them before running; the effect label is a hint, not a
  guarantee.
- Without a model the catalog is all there is: unmatched questions get the closest examples.
- Redaction in `wi explain` is pattern-based and best effort.
- English phrasings only.
- `system.port` shows process names only for your own sockets, because it never escalates.
- `nix.lastfailure` is a heuristic: Nix keeps no failure list, so a garbage-collected output can look like a failure.
- Follow-up filters start from the stored result and do not stack.
- Zsh is the only shell integration.
