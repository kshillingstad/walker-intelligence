# Walker Intelligence

A local notification digest for [Walker](https://github.com/abenz1267/walker),
[Elephant](https://github.com/abenz1267/elephant) and
[Mako](https://github.com/emersion/mako). Open one menu, scan critical alerts
first, and drill into a group to preview the original messages.

```text
Intelligence
  Alert digest · 7 alerts in 3 groups
    Critical · Monitor · Failures  ×3
      Build failed — Timeout · repeated 3 times
    Calendar · Reminders  ×2
      Review meeting — In 10 minutes  /  Planning meeting — Tomorrow
    Forge · Replies  ×2
      Alex replied — Fixed in the next release  /  Sam replied — Reproduced
```

These examples are synthetic. The menu reads current Mako notifications and
retained history. It never dismisses a message or opens links. Select an
original and press Enter to copy it. Your clipboard manager may retain copies.

## Install with Home Manager

You need a running Mako, Walker and Elephant with the menus provider enabled.
Add an input to your flake.

```nix
inputs.walker-intelligence = {
  url = "github:kshillingstad/walker-intelligence";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

Import the module in your Home Manager configuration. The example assumes
`inputs` is in scope and Hyprland is configured by Home Manager.

```nix
{
  imports = [inputs.walker-intelligence.homeManagerModules.default];
  programs.walker-intelligence.enable = true;
  wayland.windowManager.hyprland.extraConfig = ''
    bind = SUPER, I, exec, walker -m menus:intelligence
  '';
}
```

Apply your configuration and restart Elephant and Walker if they were already
running. You can also launch with `walker-intelligence`. To add the menu to
an existing Elephant hub, set `programs.walker-intelligence.parent = "hub";`
and add a hub entry with `submenu = "intelligence"`.

For a one-column layout, merge these settings into Walker's config.toml.
Retain existing sections and bindings.

```toml
[columns]
"menus:intelligence" = 1
"menus:alert-groups" = 1
"menus:alert-messages" = 1

[providers.actions]
"menus:alert-groups" = [
  { action = "menus:parent", label = "back", bind = "Escape", after = "Nothing" },
]
"menus:alert-messages" = [
  { action = "copy", label = "copy", default = true, bind = "Return", after = "Close" },
  { action = "menus:parent", label = "back", bind = "Escape", after = "Nothing" },
]
```

Try the text digest directly with a running Mako session.

```sh
nix run github:kshillingstad/walker-intelligence -- digest
```

## How it works

- Groups are keyed by critical urgency, application and event type. English
  patterns identify failures, recoveries, reminders, replies and other events.
  Fallback groups use the supplied category or general activity. Unrelated
  notifications can share a group, especially for browsers and chat apps.
- The digest collapses duplicates and extracts short excerpts, including the
  latest event and a distinct example. It does not generate new claims.
- Optional local embeddings select a representative second excerpt near the
  group center. Up to 12 distinct excerpts per group are considered. The
  model is never required to open the menu.
- Mako owns the history. The ranker polls every 15 seconds while a local model
  socket exists. It keeps excerpts and vectors in process memory and writes
  only hashed selections in the user runtime directory. Menus and previews
  expose notification text to the local launcher. No cloud service is used.

## Optional iGPU examples

See [Intel and AMD setup](examples/README.md). If a compatible llama.cpp server
already runs, simply set `programs.walker-intelligence.embeddingSocket` to its
Unix socket path relative to `$XDG_RUNTIME_DIR`. This starts the ranker without
starting another model. The standalone CLI uses the default digest unless
`INTELLIGENCE_SOCKET` points at that socket.

## Development

```sh
python3 -m unittest -v
nix flake check
tests/installed.sh "$(nix build .#wi --no-link --print-out-paths)/bin/wi" "$PWD/fixtures"
```

Tested with Elephant 2.22 and Walker 2.17 on Linux. MIT licensed.

## Terminal

`wi` answers questions with fixed read-only queries, explains piped logs and suggests how to run a program that is not installed. It needs no display, model or network.

```text
❯ ?? show me all the ports in use by docker containers
Docker · local · 3 published bindings

HOST BINDING     CONTAINER    TARGET
127.0.0.1:5432   postgres     5432/tcp
0.0.0.0:8080     web            80/tcp
0.0.0.0:9090     prometheus   9090/tcp

❯ ?? only show localhost
❯ nix build 2>&1 | wi explain
❯ wi status
```

```sh
nix run github:kshillingstad/walker-intelligence#wi -- queries
```

```nix
programs.walker-intelligence.terminal = {
  enable = true;
  enabledQueries = ["docker.*" "system.*"];
  zsh.enable = true;              # the ?? leader
  zsh.missingCommand = true;      # editable nix shell suggestions
};
```

See [Terminal intelligence](docs/TERMINAL.md) for the query catalog, follow-ups, Zsh behaviour, privacy limits, JSON output and measurements.

## Desktop workflows

The default module installs the notification experience. Optional desktop workflows currently need a downstream adapter.

- [Delivery roadmap](https://github.com/kshillingstad/walker-intelligence/issues/1) tracks five milestones, starting with a headless CLI for investigating build failures.
- [Implementation plan](docs/IMPLEMENTATION_PLAN.md) describes the proposed commands, data lifetimes, permission boundaries and release checks.
- [Experiments](docs/EXPERIMENTS.md) explores chat handoffs, last-success comparisons, screenshot-to-source navigation and other ideas outside the release plan.

### Understand a window

The optional GTK4 review panel shows a short local interpretation, a suggested next step, and the lines that support it. Expand the captured text to check OCR or search related memory on demand. The initial analysis uses rules and excerpts. It can misinterpret logs, quoted errors and noisy captures. Nothing in the window runs as a command.

For desktop adapters, pass `interfaces.review.show` as the `present` callback of `interfaces.walker.Flows`. It requires PyGObject, GTK4 and wl-copy. To offer **Think deeper**, bind the optional `port` argument to a dedicated local Ollama server with cloud features disabled. Leave it unset to hide the action. Choose an installed model and click **Run locally** to send the captured text to that server. No images, memory matches or other windows are included. The provider asks for five minutes of idle residency and skips requests when it detects a different loaded model. It does not install models or reserve VRAM.
