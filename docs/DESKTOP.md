# On the desktop

How a request gets from the launcher to the assistant, where the windows it
opens go, how a status bar can follow along, and how to switch everything off.
The desktop commands need Hyprland; `wi desk` talks to it through `hyprctl`.

## The front door

`wi launcher ask WORDS` is the one command the launcher calls. Nothing is read
in the launcher: the command hands the words on and returns as soon as they
are sent (it never waits for the answer). It starts the engine when needed.

What happens to the words, in order:

1. **An address.** If the whole argument is an `http://` or `https://`
   address, it is opened with `xdg-open`. This lets the command be Elephant's
   single web-search `command`.
2. **A picture.** The prefixes `image:` and `img:` (any case) bypass the
   routing model. The launcher sends the rest, up to 6,000 characters, to the
   assistant window in [image mode](ASSISTANT.md#image-mode). This uses your
   [image defaults](IMAGES.md#image-defaults), including prompt enhancement
   before rendering and the picture check afterward. Both start on.
   A request like "draw a fox" without the prefix goes
   through normal routing.
3. **A label.** Anything else, up to 2,000 characters, gets one short call to
   the local model, which picks one of two labels:
   - `act` runs a local [errand](#errands), such as moving an existing
     window or changing workspaces.
   - `chat` opens a conversation for questions, web requests and other work.
     A request containing a web address always gets a chat, even if the model
     chose `act`. The user can then review the address before opening it.

   The model is given the words and the name of a clearly recognised project,
   nothing else, and its reply is only ever compared with the two labels.
   Any other reply, an error, or ten seconds without one means `chat`: showing
   you something is the safe failure.

A project named clearly in the words ("list the open issues in acme-api")
becomes the conversation's folder; otherwise it is your home folder.

When the engine cannot start, Intelligence is paused, or the words are empty
or too long, the window is opened on no conversation so that it can say what
is wrong. Without the window installed the command exits with the error.

```console
$ wi launcher ask --print "move the terminal to workspace 3"
{"kind": "routed", "route": "errand", "by": "model", "project": null, "session": null, "opened": false, "seconds": 0.4}
$ wi launcher ask --print "image: a red cube"
{"kind": "routed", "route": "image", "by": "prefix", "project": null, "session": null, "opened": false}
```

`--print` previews the route without opening a URL, starting an errand or
creating a conversation. Ordinary requests still use the local model for
classification. The `by` field shows `model`, `fallback` (no usable label),
`url` for a web address that overrode an errand label or `prefix` for images.

The command also accepts `wi-ask:<url-encoded words>`, the form Elephant's
web-search entry passes. Enable the settings with
`programs.workstation-intelligence.ask.launcher.enable`; the Elephant and Walker
configuration is yours to write, and the [setup guide](SETUP.md#walker-and-hyprland)
shows the entry. `ask.launcher.route` set to `auto` or `menu` selects an
older behaviour described in [LEGACY.md](LEGACY.md).

The same thing from a terminal:

```console
$ wi chat "what is using port 8080"            # a conversation; the window opens
$ wi chat --errand "focus the terminal"
$ wi chat --session ses_a1b2c3 "and on port 9090?"
$ wi chat --attach ~/shot.png "what does this error say"
$ wi chat --model example/other-model:9b "and what would you say?"
$ wi chat --image --no-check "a lighthouse at dusk"  # skip the picture check
```

`--no-open` leaves the window alone, `--project NAME` picks the folder, and
`--json` prints the session, title, window status, kind and model under
`result`, plus `image` for a picture. With no words,
`wi chat` just opens the window.

## Errands

Errands run unattended. The engine enforces a smaller set of tools for them.

| | Conversation | Errand |
|---|---|---|
| `desk_act` (focus, move, go, open a page) | asks | denied |
| `desk_arrange` (focus, move, go) | denied | allowed |
| `desk_list`, `projects`, `calc` | allowed | allowed |
| `query`, `models` | allowed | denied |
| `memory_search` | asks | denied |
| `image_settings`, `image`, `work` | asks | denied |
| browser tools | web access requires this chat's permission, typing and presses ask each time | all denied |
| [tmux](TMUX.md) | read when enabled, connect once per chat and session for commands | all denied |

An errand cannot open pages, read tabs, run system queries or search memory.
It appears in the sidebar without opening the window. If the launcher
misclassifies a request that needs the web, start a chat to approve it.
See [what can leave this machine](SECURITY.md#what-can-leave-this-machine).

## Where windows go

Placement depends on one setting. With `terminal.desk.browserNewWindow` set to
your browser's new-window command (for example `["firefox" "--new-window"]`),
every page the assistant opens gets a new browser window on **the assistant's
workspace** (`terminal.desk.workWorkspace`, default the named workspace
`assistant-work`), moved there without taking focus. Without it (the default)
the page is opened with `xdg-open` or `terminal.desk.browser` as a tab, and
the tab may land in a window you are using; the result then says "the browser
reused an existing window, so it was not moved". The same happens whenever a
browser puts the page in a tab of an existing window, because only a new
window can be found and moved. The assistant compares the window list before
and after opening the page. If several new windows appear at once, it leaves
them in place and records none of them.

The model has no workspace, monitor or follow argument for an open: placement
is decided by `wi`. Each moved window is recorded with the conversation that
opened it in `$XDG_RUNTIME_DIR/wi/desk-opened.json` (at most 24, gone at
logout).

When a launcher chat begins with a request like "bring up", "open" or
"show me", up to three approved desktop opens appear in front during the
first two minutes. Include "background" in the request or set
`terminal.desk.foregroundErrands = false` to keep them on the work workspace.
This setting controls placement only. It never grants web access.

`desk_act` can also focus or move an existing window and switch workspaces.
In a chat, the window's [approval mode](ASSISTANT.md#approvals) determines
whether you see a card. **Auto** can approve these actions in background
chats.

### Taking and sending windows

```console
$ wi desk steal            # bring the assistant's newest window here and focus it
$ wi desk steal --all      # all of them
$ wi desk steal 0x55aa00   # that one (addresses from: wi desk opened --json)
$ wi desk send             # park the focused window on the assistant's workspace
$ wi desk opened           # what the assistant opened that still exists
$ wi desk close-opened     # ask those windows to close
```

`steal` again takes the one before. A window you took is yours: it leaves the
record and `close-opened` no longer closes it. Moving a conversation's window
away by hand also removes it from `opened` and keeps it out of `steal` and
`close-opened`. `send` refuses the assistant's own window
and any window on a hidden (`special:`) workspace; a sent window comes back
first and is never closed as one of the assistant's. `close-opened` asks
windows to close and never kills anything.

The rest of `wi desk` is what the tools use, also available to you:

```console
$ wi desk windows [--workspace N] [--monitor NAME]
$ wi desk monitors
$ wi desk workspaces
$ wi desk focus app:firefox
$ wi desk move title:Dashboard --workspace 3 [--follow]
$ wi desk go --workspace 3
$ wi desk open https://example.org [--background] [--new-window]
```

A window selector is a window id, `app:TEXT`, `title:TEXT` or plain text.
`terminal.desk.monitors` gives monitors your own names (`{ Main = "DP-1"; }`);
without an alias a monitor is named by its brand and model.

## The WI bar

`nix build .#wi-bar` builds a small GTK 4 bar for Wayland desktops with
layer shell. It reserves room for itself on each monitor so tiled windows
stay visible. By default it sits along the bottom. Set `WI_BAR_EDGE=right`
for a vertical task list. It leaves keyboard focus alone, uses the assistant's
[desktop palette](ASSISTANT.md) and adapts to monitor changes.

On displays at least 1,440 logical pixels wide, the right bar shows full
rows with task names and status. On narrower displays it uses a slim rail
with short captions. The two layouts reserve 232 and 70 pixels respectively,
including the gap at the edge. Hover to read the full title of a long task.
Set `WI_BAR_LAYOUT=rows` or `WI_BAR_LAYOUT=compact` to override the choice.

The [standalone Home Manager example](../examples/waybar/README.md)
sets `WI_BAR_EDGE=right` and points `WI_ACTIVITY` at a GTK popup.
It works without Waybar. Click Activity again or press Escape to dismiss it.

- **Workspace** shows how many windows are parked. **Back** returns from
  the assistant workspace.
- **Activity** opens the desktop's full list. The right bar counts all
  running and waiting tasks. The bottom bar shows a plus sign with the
  number of additional jobs that did not fit.
- **Needs approval** comes first, followed by **Running**. Click a title
  to open that exact chat. The compact rail keeps **Review** and **Running**
  in place even when idle. Click a single task to open its chat. When a
  count is higher, click to choose from Activity. The bar never answers
  an approval.
- **Processes** (**Stats** on the rail) lists tracked WI services and workers with their process
  IDs and resident memory. It omits command lines, unrelated processes and
  untracked children.

<p>
  <img src="screenshots/rows.png" alt="Full task names and status on the right bar">
  <img src="screenshots/rail.png" alt="Right rail with Desk, Activity, Review, Running and Stats">
  <img src="screenshots/processes.png" alt="The Stats popup listing three sample WI processes and their memory use">
</p>

Start `wi-bar` with the desktop service that enables Intelligence. Stop it
with that service to remove the bar on all monitors. Hiding or closing the
chat window leaves background work visible. Stopping the bar itself does
not cancel work. It shares one read-only poll across displays and never
starts the engine.

The host provides the following commands and settings. The bar passes
arguments directly, without a shell.

| Desktop integration | Purpose |
|---|---|
| `hyprctl` on PATH | Read the focused workspace and count its parked windows |
| `WI_WORKSPACE` | Name of the assistant workspace, default `assistant-work` |
| `assistant-work` on PATH | Switch to the assistant workspace or back |
| `assistant-open SESSION` on PATH | Open the selected chat |
| `WI_ACTIVITY` | Absolute path to the activity popup executable. Without it, Activity runs `assistant-open` with no arguments. |

The bar passes the clicked monitor's connector name to the popup as
`WI_ACTIVITY_MONITOR` when available. The right bar also passes
`WI_ACTIVITY_INSET`, the right margin in logical pixels for the popup card.
The example uses both values to put the card beside the clicked bar.

## A status bar indicator

These commands print one line of JSON each for a bar module. They never
start the engine or a model.

```console
$ wi asks --bar
{"running": 0, "unseen": 0, "tooltip": ""}
$ wi asks --activity
{"running": 0, "unseen": 0, "tooltip": "", "waiting": 0, "items": []}
$ wi voice status --json
{"state": "idle", "mode": "", "seconds": 0, "note": ""}
```

- `wi asks --bar`: `running` counts the conversations the engine is working on
  right now (it is asked once, briefly, and only if it is already running)
  plus running asks from the [legacy](LEGACY.md) history; `unseen` counts
  finished legacy asks not yet looked at; `tooltip` has one line per item,
  conversations first (at most four titles). A picture generated directly
  in a chat counts while it is being made and checked, even when the chat
  model is idle.
- `wi asks --activity` adds a count of conversations awaiting approval and
  a short list of session links. **Waiting is part of running.** Show
  `running - waiting` for work in progress and `waiting` for decisions.
  Each item has `session`, `title`, `kind` (chat or errand), `state`
  (waiting, running or recent) and `updated` (Unix seconds). Waiting comes
  first, followed by running, then up to four recent chats, twelve rows in
  total. Recent means last updated and carries no claim of success.
  Select a row with `wi chat --session ID` using the session ID as a
  separate argument. Keep titles as plain text. Reading either snapshot
  leaves a stopped engine stopped.
- `wi voice status --json`: `state` is `off`, `idle`, `starting`, `listening`
  or `transcribing`; `mode` is the recording's purpose; `note` says how the
  last recording ended, for 2.5 seconds (see [VOICE.md](VOICE.md)).

To make the bar redraw at the right moments, set
`ask.launcher.changedCommand` (for example
`["pkill" "-RTMIN+8" "waybar"]`). It is started with no arguments about
what changed: when a conversation is sent to, once more when its work ends
(a small watcher per conversation waits for that, for at most 30 minutes),
and on every change of the voice state.

## Switching it off

**Pause.** `terminal.pauseFile` names a marker file. While the file exists,
the engine is not started, the tools refuse (all but the plain listings
`projects`, `desk_list` and `calc`), and images, work and voice refuse with
"Intelligence is paused". The window says so and its input is off. Creating
and removing the file is up to your desktop (a bar toggle, a key). Notification
digests and catch-up keep working.

Pause leaves the running engine, work in progress and existing browser
connection in place. It also blocks model calls for `wi query`, which can
still answer using its rules. If a recording is active, run `wi voice cancel`
to stop it immediately. Releasing the key while paused discards the recording.

**Release.** `wi release` stops running legacy asks, work runs, the engine and
the image runner. With ComfyUI, it runs the configured stop command or asks
the server to free its models. It then unloads **all models held by Ollama**.
Voice recording, the window and notification services stay running.
Saved conversations remain available the next time you start the engine.

For a desktop toggle that also stops ongoing work, create the configured
pause file, then run `wi voice cancel`, `wi release` and `wi-assistant --quit`.
Remove the file to resume. With the
[login preload](ASSISTANT.md) (`assistant.preload`) on, also run
`systemctl --user start wi-assistant` when resuming: `--quit` closed the
preloaded window and the service only restarts after a crash, so without it
the next press starts the window cold. `wi release` alone leaves the window
running; a hidden window holds no model and never starts the engine itself.

`wi warm` does the opposite of release for the model: it loads the question
model now so the first question does not wait for it.
