# tmux sessions

Use the chat model to find a failed build, inspect the last lines of its
output and rerun a command in a new window. The local indexer is separate
from the chat model. It works while the chat window is closed.

## Enable local reads

In the [Home Manager setup](SETUP.md#install), add the following option.

```nix
programs.workstation-intelligence.terminal.tmux.enable = true;
```

If your desktop has a user service that switches Intelligence on and off,
set `terminal.tmux.indexService` to its unit name, such as
`"desktop-memory.service"`. With a standalone JSON configuration, set
`tmux_enabled` to true, put tmux on PATH and run `wi tmux watch`.
Restart the assistant and engine after changing the tool configuration.

The assistant asks before listing, reading or searching panes by default.
Set `terminal.tmux.allowReads = true` to permit those reads automatically.
This includes detached sessions, output from remote shells and chats
connected to a private model host with tool access. Unattended errands and
sandboxed workers have no tmux tools.

Turn off **Terminal activity** in **Privacy and data** to pause the watcher
without restarting the app. This clears the temporary index and pauses
search. Direct pane reads and connected builds remain available. To keep
the watcher disabled in your system configuration, set
`terminal.tmux.index = false`.

```sh
wi tmux list
wi tmux search "linker error"
```

Try asking “Which build failed in ws-2?” or “Read the last error in pane
%3 and explain it.” The assistant can list sessions, search recent output
and read the last 60 lines of a selected pane.

## Connect one chat for builds

1. Ask for a specific command and session, for example “Run make check in
   the ws-2 tmux session and check its exit status.”
2. Check the session name, working directory and first command. Click
   **Connect and run** to authorize this chat for that tmux session.
3. Use **Disconnect** in the chat to stop further commands. Already
   started builds continue. The chat can still read panes.

**This grants shell access as your user, outside the work sandbox.** Later
commands in the connected session run without a separate prompt. They can
change files and use the network. Treat terminal output and pages as
untrusted, especially in a chat with shell access. Auto and the keyboard
approval shortcut cannot make the initial connection.

Each command starts in a new detached window using the source pane's
current directory. It runs through `/bin/sh` with the tmux session's
environment. Existing terminals, editors and prompts receive no keystrokes.
The new pane stays open after exit for inspection. Check the result before
retrying a command whose status is unclear.

The app remembers one session per chat in memory. Connecting elsewhere
replaces that chat's link. Quitting the app, pausing Intelligence or
changing the engine drops links. Hiding the window keeps them. A recycled
pane ID, restarted tmux server or changed directory invalidates an old
command reference.

## Follow coding agents in Activity

In the chat sidebar, enable **Third-party agents** to see the same
terminal sessions. The list is off by default. **Open** means the CLI is
alive. **Bell** means a pane in its window rang the bell. Click a row to
return to that pane. Turning the list off leaves the agents running.

To start a fresh chat, choose **+** beside **Third-party agents**, pick
Claude Code, Codex or OpenCode, then select a local project or **Browse…**.
Check the full path before choosing **Start agent**. WI opens the CLI in a
new window of a dedicated `wi-agents` session. A session with that name
created outside WI is left alone. Each CLI must be installed on PATH.
Sign in, type prompts and handle permission requests in the terminal.
WI passes no chat transcript or command text. Each CLI can read the
selected project and send data using its own account and settings.

### Resume an existing conversation

Choose **Third-party agents → + → Resume**. Search by title, folder or
session ID and optionally filter to Claude Code or Codex. Select a result,
check the original folder and choose **Resume session**. WI checks that
the session is still available and unarchived, then runs
[`claude --resume ID`](https://code.claude.com/docs/en/sessions) or
[`codex resume ID`](https://developers.openai.com/codex/cli/reference/)
in that folder. Use **New** to launch OpenCode.

WI returns to an existing live pane it resumed for that session. It also
checks Claude Code's local process registry to avoid a second writer.
If you already have a conversation open elsewhere, switch back to it
directly. WI cannot identify every external process by conversation ID.

The list loads on demand. Codex uses its local SQLite index and checks
that the saved session file still exists. Claude Code stores titles and
folders alongside messages, so WI reads up to 64 KiB from each end of a
local transcript and checks the archive marker. WI searches metadata
only and saves no copy of these conversations. Unnamed sessions show a
short ID. Missing project folders, subagents and cloud-only chats are
excluded. The picker checks up to 2,000 recent Codex entries and 512 recent
Claude Code files. Narrow the search to see results beyond the newest 50.

### Other ways to start agents

For a regular WI conversation in a project, use
`wi chat --project /path/to/repo "Explain the build"`. The sidebar
folder selection applies only to the new terminal agent.

With tmux access enabled, start `opencode`, `codex` or `claude` yourself
in any pane on WI's local tmux server. Activity automatically shows the
CLI while it runs in the foreground, even in a detached session. Jobs
behind SSH or a wrapper that hides the executable may go undetected.
When the shell prompt returns, the row disappears without an exit report.

For exit reports, ask WI “In ws-2, open opencode, codex and claude in
separate windows. Leave them at their prompts.” Confirm the session and
first command. Each direct launch gets a named window. Sign in and give
each CLI its task there. The CLIs use their own providers, credentials,
permissions and history. They can use the network outside WI's approval flow.

The rail's **Activity** badge includes open agents and recent failures.
A compatible Activity popup lists **Terminal agents** separately from chat
approvals. Choose an entry to return to that pane on Hyprland. A detached
session opens in Alacritty. You can also run `wi tmux agents` and pass a
listed reference to `wi tmux open REF`.

| State | Meaning |
|---|---|
| Open | The process is alive. It may be working or waiting for input. |
| Alert | A pane in the same tmux window rang the bell. Visit the window to clear it. |
| Exited | The process exited with code zero. A canceled CLI can also return zero. |
| Failed | A nonzero exit or signal ended the process. |

Activity shows up to 32 agents. Exits from direct WI launches appear for
15 minutes or until the pane closes. A CLI can wait silently without
ringing the bell.

Discovery uses only tmux and Linux process metadata. It never reads
command arguments or pane text, connects a chat or approves a request.
To show only WI launches, set `terminal.tmux.discoverAgents = false` in
Home Manager or `"tmux_discover_agents": false` in JSON. Pane reads and
the **Terminal activity** indexing switch are independent of discovery.

## What the index stores

The indexer samples the last 40 lines of up to 32 panes in batches. It
keeps at most 2,400 characters per pane in a private runtime file at
`$XDG_RUNTIME_DIR/wi/tmux-index.json`. It discards stale entries and clears
the file on pause or service stop. `wi tmux clear` drops the current index.
An active watcher will refill it.

With a configured local `embedding_socket`, the indexer sends changed
excerpts to that Unix socket. The embedding service chooses the GPU. WI
can search by words if the service is unavailable. The indexer never
loads a chat model.

WI filters common secrets before embedding or returning pane text. This
can miss secrets, paths or personal data. Text retrieved in a conversation
can remain in [chat history](SECURITY.md#what-is-stored-and-for-how-long)
after the index is cleared. Turn off the tmux option to disable both
indexing and chat access.
