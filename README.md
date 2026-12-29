# Workstation Intelligence

A local assistant for Linux desktops. Ask what broke a build, find a window
or check which container owns a port. Use the GTK app, the `wi` command or
[Walker](https://github.com/abenz1267/walker).

[Setup](docs/SETUP.md) · [Configuration](docs/CONFIGURATION.md) · [Privacy and permissions](docs/SECURITY.md) · [Development](docs/DEVELOPMENT.md)

![The assistant showing a sample build conversation and the command, directory and session before connecting to tmux](docs/screenshots/assistant.png)

## Try it

Preview the app on a graphical Linux desktop with Nix. The demo uses sample
conversations and runs without a model.

```sh
WI_ASSISTANT_FAKE=1 nix run github:kshillingstad/workstation-intelligence#wi-assistant
```

For real chats, [set up Home Manager, Ollama and opencode](docs/SETUP.md#install).
The [terminal](docs/TERMINAL.md) can answer enabled system queries without a model.

## Follow background work

![The WI task bar with a task awaiting approval and a running errand](docs/screenshots/tasks.png)

The [desktop bar](docs/DESKTOP.md#the-wi-bar) can sit along the bottom or
right edge. Click a task to jump to its chat. Approval cards stay above
the input while you scroll. The [Home Manager example](examples/waybar/README.md)
adds a right rail and an Activity popup to Hyprland.

| Guide | What you can do |
|---|---|
| [Chat](docs/ASSISTANT.md) | Attach files, switch models and choose what runs automatically. |
| [tmux](docs/TMUX.md) | Search recent output and connect one chat to a session for builds. |
| [Browser](docs/BROWSER.md) | Read tabs and approve typing or button presses. |
| [Voice](docs/VOICE.md) · [Images](docs/IMAGES.md) | Dictate a question or edit a picture using a reference. |
| [Tools](docs/TOOLS.md) · [Sandbox](docs/WORK.md) | Choose system queries and run isolated coding tasks. |
| [Notifications](docs/NOTIFICATIONS.md) | Review alerts and catch up from Walker. |

Browser and tmux access are opt-in. **Connecting tmux lets that chat run
shell commands as your user** until you disconnect. Screenshots show sample data.
