# Terminal intelligence

`wi` is the headless side of Walker Intelligence. It answers questions with fixed read-only queries, explains piped logs and suggests how to get a missing program. It needs Python 3 and nothing else: no display, session bus, model or network. It is tested with Python 3.14.

[Roadmap](https://github.com/kshillingstad/walker-intelligence/issues/1) · [Implementation plan](IMPLEMENTATION_PLAN.md) · [Experiments](EXPERIMENTS.md)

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

A question can only select an entry from the catalog below. Its text is matched, never executed: nothing in it reaches a shell, and each query runs a fixed argument list. Requests to change something (`stop`, `restart`, `delete`…) are refused. A query runs only after you enable it by name or pattern, and `wi query --show-command` prints what it would run without running it.

| Query | Ask | Reads |
| --- | --- | --- |
| `docker.ports` | show me all the ports in use by docker containers | `docker ps` with ID, names, ports and networks only |
| `docker.restarting` | what containers are restarting | `docker ps -a`, then restart counts for the candidates |
| `docker.memory` | which containers are using the most memory | `docker stats --no-stream` |
| `system.memory` | what's eating my ram | `/proc` process names and resident sizes |
| `system.disk` | how much disk space do I have left | `/proc/mounts` and `statvfs` |
| `system.port` | which process is listening on port 8080 | `ss -H -l -t -u -n -p` |
| `systemd.failed` | show me failed systemd services | `systemctl list-units --state=failed`, system and user |
| `files.biggest` | find the biggest directories here | `du -x -k -d 1 .` |
| `git.changes` | what changed in git since yesterday | `git log --since=…` and `git status` |
| `nix.lastfailure` | show me the last failed nix build | the 40 newest build logs and `nix-store --query --outputs` |

`wi queries` shows the catalog and what is enabled. `--json` prints one value: `version`, `operation`, `result`, `warnings`, `error`, and `meta` with the validated arguments, how the question was matched and the commands that ran.

### Docker ports

Rows are sorted by host port. IPv4 and bracketed IPv6 bindings, TCP, UDP and SCTP, and port ranges are kept as separate typed fields in JSON. Ports that are exposed but not published are listed apart. A container on host networking is named in a note because its ports cannot be listed this way. A binding does not prove that a process is listening or that the port is reachable from elsewhere. Only the local Docker socket is read: a `tcp://` or `ssh://` `DOCKER_HOST` or a non-default context is refused.

### Follow-ups

The last result is kept for ten minutes in `$XDG_RUNTIME_DIR/wi/` (memory-backed, mode 0600, at most 256 KiB), one per terminal. Filters such as “only show localhost”, “only udp” or “what's using port 8080” narrow that snapshot without calling Docker again and say so. “refresh” reruns the query, “copy that” puts the plain table on the clipboard (`wl-copy` on Wayland, otherwise the terminal's OSC 52 clipboard), and “forget that” deletes the snapshot. Changing the Docker endpoint or directory discards it. Without `XDG_RUNTIME_DIR` nothing is kept and follow-ups say there is no earlier result.

### Matching

Rules are tried first and need no model. Two optional steps exist for phrasings the rules miss:

- **Embeddings.** With `embedding_socket` set to a llama.cpp embedding server, the question is compared with the catalog's example phrasings. On the paraphrase set in `fixtures/intent/paraphrases.json`, EmbeddingGemma 300M Q8_0 raised correct matches from 45 to 56 of 68 with no wrong operation and no match for any of 20 unrelated questions (`tests/intent_eval.py`). The first question after the model restarts embeds the examples (about 370 ms on a CPU), later ones add one request (about 60 ms). The answer notes that a similarity match was used. If the server is absent or slow, rules alone decide.
- **`wi query --think`.** Asks the configured local Ollama model to pick a catalog entry and arguments. This is explicit, because it loads a model on the discrete GPU. The reply is validated like any other input: an unknown entry or a bad argument means no match. Models never write commands. With a port but no model configured, the error lists the installed models; `WI_OLLAMA_MODEL=name` selects one for a single command.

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
- Nothing is stored and no model is used. `--deep` sends the redacted evidence, at most 3,200 characters, to the configured local Ollama model and shows its reading as unverified text.
- The next step is a suggestion. `wi` never runs it.

## Status and memory

`wi status` reports runtime, queries, source index, embedding, desktop and generation separately. It looks at paths and environment variables only: no socket is contacted and no model is woken.

`wi memory stats` lists each store's item count, size, space on disk, oldest entry, limit and lifetime without printing any stored text. Missing stores read as empty and are not created. `wi memory migrate` shows what an opt-in move to a versioned store would carry over. It only writes with `--apply`, copies rather than moves, and leaves the original untouched. A collector that follows the same layout reads the versioned store once it exists; delete that file to go back.

## Exit status

`0` result · `1` no answer or no evidence · `2` invalid usage or input · `3` capability unavailable or not enabled · `4` operational failure · `130` interrupted.

## Home Manager

```nix
programs.walker-intelligence.terminal = {
  enable = true;                                  # installs wi; works without the Walker menus
  enabledQueries = ["docker.*" "system.*" "git.changes"];
  semanticMatching = true;                        # uses programs.walker-intelligence.embeddingSocket
  ollama = { port = 11434; model = "…"; };        # only for --think and --deep
  zsh = {
    enable = true;
    leader = "??";
    missingCommand = true;                        # needs nix-locate on PATH
  };
};
```

All of it is off by default, and `programs.walker-intelligence.enable` behaves as before. Outside Home Manager, `wi enable <name>` writes `~/.config/wi/config.json`.

## Resources and dependencies

Measured with `tests/bench.py` on the installed package (Ryzen 9 7900X3D, Linux 7.3, Python 3.14, 40 runs, each a fresh process, Docker replaced by a fixture):

| Case | p50 | p95 | Peak memory |
| --- | --- | --- | --- |
| `wi --version` | 14 ms | 16 ms | 17 MiB |
| `wi status --json` | 40 ms | 43 ms | 22 MiB |
| Docker ports, 20 containers | 49 ms | 53 ms | 23 MiB |
| Follow-up filter | 42 ms | 45 ms | 22 MiB |
| Question with no match | 57 ms | 60 ms | 25 MiB |
| `wi explain`, 64 KiB log | 40 ms | 43 ms | 17 MiB |
| `wi explain`, 8 MiB log | 1.6 s | 1.7 s | 73 MiB |

The first run of each case was close to its median. Sourcing `wi.zsh` takes 0.7 to 0.9 ms, and a full interactive Zsh start measured 41.9 ms with it and 40.7 ms without. Live queries add the tool's own time: on the same machine most answered in 60 to 90 ms, and the Nix build check took 1.2 s. A missing-program suggestion takes about 40 ms when Nix's evaluation is cached and 0.5 to 0.9 s when it is not.

There is no background process. Runtime tools are found on `PATH` when a query needs them: `docker`, `ss`, `systemctl`, `du`, `git`, `nix-store`, and `nix-locate` and `nix` for missing programs. The discrete GPU is used only by `--think` and `--deep`.

## Limits

- The catalog is small on purpose. Unmatched questions get the closest examples, not a generated command.
- English phrasings only.
- `system.port` shows process names only for your own sockets, because it never escalates.
- `nix.lastfailure` is a heuristic: Nix keeps no failure list, so a garbage-collected output can look like a failure.
- Follow-up filters start from the stored result and do not stack.
- The Zsh integration is the only shell integration. Ctrl-C during a query echoes the cancelled line once more.
- `wi memory migrate` cannot tell saved window captures from one-off captures in the legacy store, and says so.
