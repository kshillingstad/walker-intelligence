# Development

## Testing

Run these from the repository root.

```sh
python3 -B -m wi --help
python3 -B -m unittest tests.test_wi_engine
python3 -B -m unittest discover -s tests -t .
nix flake check --print-build-logs
```

The Python suite uses temporary directories and fixtures. It needs
local sockets for test services and runs without a display or a live
model. Use the second command to run a single test module.

[CI](../.github/workflows/check.yml) runs the
[flake checks](../flake.nix), including package builds, the Python suite,
the [installed CLI checks](../tests/installed.sh) and Home Manager module
evaluation. The `assistant-ui` check drives the installed GTK window on a
private Xvfb display and verifies that it produces a snapshot.
The `waybar-example` check builds the [standalone rail and Activity
popup](../examples/waybar/README.md) with the packaged desktop helpers.

To watch the scripted interactions on a graphical desktop, run
`WI_ASSISTANT_SELFTEST=1 nix run .#wi-assistant`. See
[testing the window](ASSISTANT.md#trying-it-without-a-model) for snapshot
and debugging options. The [developer tools](../tests/tools/README.md)
include separate instructions for running live conversations.

## Repository map

| Area | Entry points |
|---|---|
| CLI | [Command dispatch](../wi/cli.py), [individual commands](../wi/commands/), [configuration](../wi/config.py) |
| Local chat | [Engine and conversations](../wi/engine.py), [model instructions](../wi/instructions.md), [tool server](../wi/mcp.py) |
| Desktop workflows | [Launcher routing](../wi/launcher.py), [window tracking](../wi/deskwork.py), [sandboxed work](../wi/work.py) |
| GTK assistant | [Application](../panel/assistant.py), [widgets](../panel/assistant_view.py), [display-independent logic](../panel/assistant_model.py) |
| Appearance | [Shared palette](../panel/theme.py), [assistant stylesheet](../panel/assistant.css), [WI bar](../panel/bar.py) |
| Desktop integrations | [Notifications](../ambient/), [Walker and Zsh](../desktop/), [browser tools](../wi/browser.py), [tmux tools](../wi/tmux_mcp.py) |
| Packaging | [Flake outputs](../flake.nix), [package definitions](../nix/), [Home Manager module](../nix/module.nix) |
| Tests | [Python tests](../tests/), [fixtures](../tests/fixtures/), [demo backend](../panel/assistant_demo.py), [GTK self-test](../panel/assistant_selftest.py) |
