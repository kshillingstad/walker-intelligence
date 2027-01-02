# Set up Workstation Intelligence

[Install](#install) · [First run](#first-run) · [Walker and Hyprland](#walker-and-hyprland) · [Upgrading](#upgrading)

To try the window before configuring a model, run this from a checkout
on a graphical desktop. It opens a separate window with sample chats.

```sh
WI_ASSISTANT_FAKE=1 nix run .#wi-assistant
```

## Install

For chat, put [opencode](https://opencode.ai) on `PATH` (tested with 2.5.1)
and run [Ollama](https://ollama.com) locally. Use `ollama list` to choose an
installed model with tool support. For picture attachments, choose one that
also supports vision. The `wi-assistant` package includes GTK 4, VTE for
[terminal agents](TMUX.md#follow-coding-agents-in-activity), `grim` and
`slurp`. [Terminal queries](TERMINAL.md#ask-a-question) can run on their own
without a model.

Add this input to your flake.

```nix
inputs.workstation-intelligence = {
  url = "github:kshillingstad/workstation-intelligence";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

Import the module in Home Manager. This example assumes your flake passes
`inputs` to Home Manager through `extraSpecialArgs`. Replace the model and
port with your own. The example enables a single read-only query.

```nix
{inputs, ...}: {
  imports = [inputs.workstation-intelligence.homeManagerModules.default];
  programs.workstation-intelligence = {
    assistant.enable = true;
    terminal = {
      enable = true;
      ollama = {
        port = 11434;
        model = "qwen3.5:9b";
      };
      enabledQueries = ["system.memory"];
    };
  };
}
```

The example uses an existing Ollama server. To run Ollama through Home Manager
with optional GPU acceleration, replace the `ollama` block using
[the managed service example](CONFIGURATION.md#run-ollama-with-home-manager).

Apply your Home Manager configuration. The module installs `wi` and
`wi-assistant` and writes `~/.config/wi/config.json`. Without Home Manager,
install those two named flake packages and use the
[JSON configuration keys](CONFIGURATION.md). The default flake package
provides [notification menus](NOTIFICATIONS.md).

## First run

```sh
wi engine status
wi queries
wi query "what is using the most memory"
wi chat "What is using the most memory?"
```

The query prints a process list. The chat opens the assistant and starts
the [engine](ASSISTANT.md#the-engine). On first use, WI creates a
large-context copy of your installed model in Ollama, such as
`qwen3.5:9b-32k`. This step downloads nothing. If the model is missing,
check the configured name against `ollama list`.

Press **F1** for the tools available in this setup and **Ctrl+/** for
keyboard shortcuts. Choose an [approval mode](ASSISTANT.md#approvals)
before letting the assistant work in the background.

For more options, start with the [workstation example](../examples/workstation.nix).
It includes voice, images, window placement and sandboxed work. See also
[window colors](CONFIGURATION.md#window-colors), [browser access](BROWSER.md),
[tmux sessions](TMUX.md) and [security and privacy](SECURITY.md).

## Walker and Hyprland

Set `programs.workstation-intelligence.ask.launcher.enable = true;` and add
`websearch` to [Walker](https://github.com/abenz1267/walker)'s default
providers. In [Elephant](https://github.com/abenz1267/elephant)'s
`websearch.toml`, replace the example command below with the value of
`programs.workstation-intelligence.ask.launcher.command`.

```toml
command = "/path/to/wi launcher ask"
always_show_default = true
engines_as_actions = false

[[entries]]
name = "Ask or search"
default = true
prefix = "?"
url = "wi-ask:%TERM%"
```

Try `? what is using the most memory` in Walker. A question opens a chat.
A desktop action can run as an [unattended errand](DESKTOP.md#errands).

To show or hide the assistant with **Super+I**, add this Hyprland bind.

```text
bind = SUPER, I, exec, wi-assistant --toggle
```

See [window placement](DESKTOP.md#where-windows-go),
[the WI bar](DESKTOP.md#the-wi-bar) and
[status bar integration](DESKTOP.md#a-status-bar-indicator).

## Upgrading

From the directory containing your own `flake.nix`, update the pinned input
and reapply your Home Manager configuration.

```sh
nix flake update workstation-intelligence
```

Finish any active tasks and save unsent drafts. Running processes can
still be using the old build. Restart the window and engine together.

```sh
wi-assistant --quit
wi engine stop
wi-assistant
```

The next message starts the updated engine. Restart it after changing
models, tools or instructions too. Startup applies the
[conversation retention policy](SECURITY.md#what-is-stored-and-for-how-long),
which defaults to 30 days. See [switching it off](DESKTOP.md#switching-it-off)
for pausing requests and releasing models.
