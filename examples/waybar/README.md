# A right rail and Activity popup for Hyprland

This Home Manager example adds WI’s [task rail](../../docs/DESKTOP.md#the-wi-bar)
and a small GTK 4 popup. It works with or without Waybar. It assumes a
Hyprland session that starts `graphical-session.target` and makes `hyprctl`,
`WAYLAND_DISPLAY` and `HYPRLAND_INSTANCE_SIGNATURE` available to user services.

![Full rows with two sample tasks](../../docs/screenshots/rows.png)
![Compact rail with separate counts for Review and Running](../../docs/screenshots/rail.png)

Each monitor gets full rows at 1,440 logical pixels or wider and a compact
rail below that. Set `systemd.user.services.wi-bar.Service.Environment =
["WI_BAR_LAYOUT=compact"];` in Home Manager to keep the rail slim, or use
`WI_BAR_LAYOUT=rows` to always show names.

Add these imports to your Home Manager configuration, using your WI flake
input name. Keep your existing model settings.

```nix
{ inputs, ... }: {
  imports = [
    inputs.workstation-intelligence.homeManagerModules.default
    "${inputs.workstation-intelligence}/examples/waybar"
  ];
}
```

[The module](default.nix) enables the CLI and chat, supplies GTK and the
desktop commands, and starts `wi-bar.service` with the graphical session.
After activating Home Manager, run `systemctl --user start wi-bar` to try
it immediately. Stop it with `systemctl --user stop wi-bar`.

- **Workspace / Back** visits parked windows on `assistant-work` and returns.
  Override the name with `programs.workstation-intelligence.terminal.desk.workWorkspace`.
- **Activity** reads `wi asks --activity` once per open. Choose a pending,
  running or recent task to open that chat. Click Activity again, click
  outside the card or press Escape to close. The [popup](activity.py) covers
  reserved space so it receives the second click on the rail.
- With [tmux integration](../../docs/TMUX.md) enabled, **Activity** also
  lists coding agents. Select one to return to its pane. A terminal alert
  never approves a command.
- **Review** and **Running** on the compact rail show separate counts.
  A single task opens directly. Several tasks open Activity for selection.
- **Processes** shows the WI processes. Hiding chat leaves the rail visible.
  The compact rail shortens Workspace and Processes to Desk and Stats.

## Optional Waybar shortcut

Add `custom/wi` to an existing module list and put this entry in Waybar's
JSON configuration. Use a Nerd Font for the glyph or replace it with `WI`.

```json
{
  "custom/wi": {
    "format": "󰧑",
    "tooltip-format": "Open assistant",
    "on-click": "assistant-open"
  }
}
```

For a keyboard shortcut, bind `SUPER, I, exec, assistant-toggle` in Hyprland.
An optional right-click pause action needs your own backend stop/resume
command. Stopping the rail alone does not pause work.
