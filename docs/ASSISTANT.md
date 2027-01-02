# The assistant window

`wi-assistant` is the window for conversations with the local assistant: the list of conversations on the left, the
open one on the right, one input at the bottom. It holds no conversations of its own. Everything is read from, and sent
to, [the engine](#the-engine), so what you ask in the launcher, in a terminal (`wi chat`) or here is the same history,
and an errand that never opened the window is listed with the rest.

```console
$ wi-assistant                       # show the window
$ wi-assistant --session ses_a1b2c3  # show this conversation (what `wi chat` runs)
$ wi-assistant --new                 # a blank conversation
$ wi-assistant --image "a red cube"  # a picture from these words in a new conversation (also --image=WORDS)
$ wi-assistant --toggle              # for one hotkey: show it; hide it when it is the focused window
$ wi-assistant --quit                # close it (for switching Intelligence off)
$ wi-assistant --hidden              # start it without showing it, with the engine (for a login preload)
```

The launcher and the talk key lead here: `wi launcher ask` starts a new conversation and shows it, unless a local model
labels the words an errand ("bring up the build dashboard"), which runs unattended and is only listed. See
[the front door](DESKTOP.md#the-front-door).

One application handles all the windows. A second call goes to the main window. Closing
the main window or using `--quit` closes all views. The engine keeps the conversations.
Escape closes what is open on top (the quick switcher, a sheet) and otherwise only hides the window: the program
stays, and the desktop's key or another `wi-assistant` shows it again where it was. `--toggle` only hides a focused
window, so the same key brings it back at once; a window that is shown but not focused is brought to the current
workspace instead. The Wayland app id (the class in compositor rules) is
`wi-assistant`. Chat and terminal pop-outs use `wi-chat` and `wi-agent` so the compositor can tile them separately.
The application id on the session bus is `dev.wi.Assistant`. An example for Hyprland follows.

```
bind = SUPER, I, exec, wi-assistant --toggle
windowrule = match:class ^wi-assistant$, float on, center on, size 1080 740
```

After the first showing the window comes back at once, since the program stays. The first press after login still
starts Python and GTK and attaches to the engine, a second or two (more if the engine is not running).
`wi-assistant --hidden` pays that at login instead: it builds the window without showing, focusing or mapping it, starts the engine
if it is not running and reads the focus settings, and never listens. The next `wi-assistant`, `--toggle` or `--listen`
is handed to it and shows the window at once (full screen in focus mode). `--hidden` goes alone, and handed to a window
that is already running it does nothing: it never shows or hides it. With Home Manager, `assistant.preload = true` runs
it as the `wi-assistant` systemd user service with the graphical session
([configuration](CONFIGURATION.md#the-assistant-window-assistant)). It costs an idle window process and a running
engine from login. As with any graphical user service, the compositor must export its environment to systemd first,
and here that includes `PATH`: an engine the window starts runs opencode from it and gives its tools the same `PATH`,
shared with the keys and other clients. uwsm does, as does `dbus-update-activation-environment --systemd --all`
(Home Manager's `wayland.windowManager.hyprland.systemd.variables = ["--all"]`) or
`systemctl --user import-environment PATH WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE` in its startup. The service
appends `~/.nix-profile/bin`, `/etc/profiles/per-user/$USER/bin` and `~/.local/bin` to the `PATH` it gets, so a Home
Manager profile's opencode is found even where none is exported.
Stopping the service (or logging out) closes the window as Close does, and only the window: the engine and other
clients' recordings stay. A Home Manager switch leaves a running window alone; the new one runs from the next login, or
the next press once the window is closed. Closing the window or `--quit` ends it for the session; the next press starts
it the ordinary way. While Intelligence is paused the preload builds the window and starts no engine; `wi release`
leaves the hidden window running, holding no model, and it never starts the engine again by itself
([switching Intelligence off](DESKTOP.md)).

The [window colors](CONFIGURATION.md#window-colors) follow the Home Manager palette.
Run `wi-assistant --quit` and reopen it after a theme change. Hiding the window
keeps its current colors.

## What it shows

- **Third-party agents** is off by default. With [tmux enabled](TMUX.md#enable-local-reads),
  turn it on at the bottom of the sidebar to see agents above your WI chats.
  Choose **+** to [start, resume or archive a session](TMUX.md#follow-coding-agents-in-activity).
  An agent started here opens in the chat area. Choose **Open in new window**
  to tile its terminal beside a chat. Closing the terminal view leaves the agent running.
- **The list** is grouped by day (Today, Yesterday, a weekday, Previous 30 days, then months). Each row is the title and
  the start of the last answer. A spinner marks a conversation that is working, `asks` one that waits for your answer,
  `errand` one that ran unattended, a model's label one that is not on the default model, `remote` one whose work was
  sent to a remote model, and a dot one that finished while you were looking elsewhere (it goes when you open it). Search filters by title and preview as you type and, from three characters, also asks
  the engine, which finds older conversations by title. Right-click a row or use **⋮** beside the title to
  open the chat in a new window, rename it or delete it with confirmation.
- **Side by side.** Choose **Open in new window** to move an existing chat and its draft, or press
  **Ctrl+Shift+N** for a new chat. Each extra window has its own input. Click a detached chat in the
  main list to raise it. **Ctrl+Shift+F11** hides or restores the toolbar. Approval prompts stay visible.
  Moving a chat clears temporary web and tmux permissions and the **Allows all** override.
  Close a pop-out to return the chat to the main list. Save or send the draft first.
- **The conversation** shows your words on the right and the answers as they arrive.
  A tool call opens to its arguments and output.
- **Copy Markdown** below a finished reply keeps its formatting and code fences.
  It excludes tool output and reasoning. **Copy code** copies an inline snippet
  directly or opens a chooser when the reply has several. Code blocks and
  tables have their own buttons. Copying a block preserves indentation and tabs
  and leaves out the fences. **Copy command** on a tmux card copies the command
  without connecting or running it.
- **Save .scad…** appears when a finished reply contains one complete code
  block tagged `openscad` or `scad`. Choose a new local filename. WI saves
  the editable source without running it. Review it before opening in OpenSCAD.
- **Pictures** open in the chat when you click the preview. Use **1:1** to
  scroll at actual size, **Fit** to see the whole image and **F11** to switch
  fullscreen. **Escape** returns to your draft. A preview blocks chat and
  approval shortcuts. **Copy image** on the card or in the preview puts a
  full-resolution PNG on the desktop clipboard. **Ctrl+C** does the same in
  the preview. You can close the preview and paste into any app that accepts
  images. Your clipboard manager may keep a copy.
- **Open in browser** hands one local image to the desktop's HTML application.
  It needs no automation or web connection. The browser may keep history.
  In the image's **⋯** menu, **Open in image viewer** uses the desktop image
  handler, **Open folder** selects the saved file when possible and **Copy path**
  copies its location. A saved picture can have a separate conversation copy.
  ComfyUI pictures also offer a link to the studio. Inline textures stay small.
  The viewer rejects images over 8,000 pixels on a side or 40 megapixels.
- **A work step** (the assistant handed a task to the work tool) is one line with the tool's own first line: “Ran on
  … (this device)” or “(REMOTE: left this device)”, and a `REMOTE` tag when the run's own record says it left. It opens
  to the steps the run took. Pictures it wrote are shown as pictures; every other file is a row with Open (`xdg-open
  PATH`) and Open folder. Only files that really are in the work output folder are listed. See
  [Work and remote models](#work-and-remote-models).
- **Approvals** stay above the input, even when you are reading older messages.
  The oldest request in this chat is first. When more are waiting, the heading
  shows the count. Long details scroll inside the card so the buttons stay
  visible. **Alt+A** accepts and **Alt+D** denies without moving focus out of the
  input. Remote work needs a click to send. When you answer, a short receipt
  stays in the conversation. See [Approvals](#approvals).
- **The input** sends on Enter; Shift+Enter is a new line. The `+` attaches a picture (PNG, JPEG, WebP or GIF, at most
  four, each under `chat_attach_bytes`), a document (see [Documents](#documents); files dropped on the window are
  attached too) or a region of the screen: `slurp` picks it, its answer must be exactly `X,Y WxH`,
  and `grim` writes that region to a private file under the engine's cache, deleted once sent or removed (one a picture started from is kept for Try again until the window closes). The window
  steps aside while you pick. Attachments are chips you can remove before sending. The microphone records with
  [`wi voice`](VOICE.md) in `print` mode: press to start, press to stop, and the words land in the input for you
  to read and send. While an answer is being written the send button is a stop button.
- **Ctrl+V** in the input pastes an image from the clipboard. **+ → Paste image**
  does the same. Text paste still works. A copied picture becomes a removable
  attachment and stays unsent until you send. The normal chat limit is four
  images, 4 MiB each by default. In [Image mode](#image-mode) the new image
  replaces the one reference. Use PNG, JPEG or WebP for a reference.
- **Privacy and data** in the approvals menu lets you review and
  [delete local data](SECURITY.md#deleting). This is available with the
  engine stopped too.
- **The model menu** in chat mode shows the current chat model, even
  when only one is configured. Open it to refresh availability, switch the
  next reply to a different model, or [add a model or server](#models-and-servers).
  Unavailable models are greyed out. Each new chat starts with the
  configured local model. You can change it before sending the first message.
- The picker gives short tips for recognized models. In a chat with
  tools, ask “Which of my models can edit an image, and which would you
  choose for a poster?” The assistant can [check the configured choices](TOOLS.md#models)
  and use the same tips. [Compare image models](IMAGES.md#choose-an-image-model).
- **This chat** (the gear by the input) opens **Chat settings** with the
  conversation title. Change [reasoning](#thinking-and-effort) and the
  [work model](#work-and-remote-models) here. Switch to [Image mode](#image-mode)
  to see picture controls in the same menu.
- **Ask again** under a finished answer lists the other installed models. It starts a new conversation with the
  same title on that model, sends the same words (and the pictures and documents that went with them, if their files
  are still there) and opens it, so the two answers sit next to each other in the list.
- **The `?` button** beside the title shows the keys, and the approval menu has “What can it do?”: see
  [Keys](#keys) and [What it can do](#what-it-can-do).

## Models and servers

Open **Models and servers…** from the chat model menu or the approvals menu.
Entries marked **Managed** come from your [configuration](CONFIGURATION.md#private-model-hosts).
Choose **Model folder…** to [discover local files or import from a cache](MODELS.md).

1. For another on-device Ollama model, choose **Edit models**. For a private
   server, start a trusted tunnel first. Choose **Add server**, give it a name,
   select Ollama or llama.cpp and enter the forwarded **Local port** on
   `127.0.0.1`.
2. Choose **List installed** and select models, or enter an exact tag or ID
   and click **Add**. This sends no chat and downloads no weights. You can
   give each model a short menu label.
3. Private models start with **Chat only**. Enable **Tools** for a model to
   let it request actions under your usual [approvals](#approvals) and
   receive tool results.
4. Finish any active work and choose **Save**. WI reloads the idle engine
   if needed. Reconnect private servers and tmux sessions in each chat.

Select a private model in the chat menu and confirm **Connect**. The
server can receive the full conversation, including earlier messages,
attachments and tool results. Start a new chat first to leave older content
out. The banner shows the destination. **Use this device** switches back.

Each new chat starts on this device. Switching models or closing the app
ends the chat's connection grant. A dropped connection stops the request.
Choosing a server leaves voice, unattended errands and separate work
approvals unchanged.

### Thinking and effort

Open **This chat** before your first message or between replies. Supported
on-device models in WI's OpenCode engine offer one of these controls.

| Model | Control | Choices |
|---|---|---|
| Qwen 3.5, Gemma 4 | **Thinking** | Off, On |
| GPT-OSS | **Effort** | Low, Medium, High |
| Qwen 4 | **Effort** | Off, Low, High, Extra high |

Try **Off** or **Low** for quick replies and **On** or **High** for a
multi-step problem. More reasoning can take longer. **Default** restores
the [configured setting](CONFIGURATION.md#config-keys-with-no-module-option).
WI saves the choice with this conversation until you switch chat models.
It leaves the work model, approvals and standalone OpenCode sessions alone.

## Focus mode

Focus mode is the same window, full screen and voice first: one key shows it and starts listening, a figure-of-eight
of light (the orb) follows your voice beside the conversation, and the edge of the screen glows softly while the
assistant works. It is the earlier GTK overlay's flow rebuilt inside this window: the same conversations, approvals,
keys and engine, with no second program, no layer above the desktop and no keyboard grab.

```console
$ wi-assistant --listen              # show the window and start listening in it
$ wi-assistant --toggle --listen     # for one hotkey: show and listen; hide when it is the focused window
```

With Hyprland, for example:

```
bind = SUPER, I, exec, wi-assistant --toggle --listen
```

- **Settings.** `assistant_focus` (`terminal.assistant.focus`, default off) shows the window full screen each time it
  is shown, with the conversation list folded away and its search cleared; Ctrl+K and Ctrl+J still reach every
  conversation, Ctrl+F opens the switcher, F11 leaves and re-enters full screen, and Escape hides the window at once
  instead of leaving full screen first. `voice_stop_on_pause` (`terminal.voice.stopOnPause`, 0.5 to 10 seconds, default
  off) ends a recording the window started once you have been quiet that long. Both work without the other:
  stop-on-pause also works in the ordinary window, and focus mode without it waits for you to press the key again.
- **One hotkey.** While the window's own recording listens, `--toggle --listen` stops it instead of hiding the window
  (the words land in the input), so the key that started it ends it; the next press hides the window. A press while it
  is still starting does nothing, and a recording someone else started is left alone and the window hides. A hidden
  window never keeps its own recording open: a plain `--toggle` that hides it first stops a listening recording (the
  words land in the input, unsent) and gives up one still starting, as Escape does.
- **Listening.** `--listen` does what the mic button does: the words land in the input to be read and sent, and nothing
  is ever sent by itself. It starts nothing when voice is off or Intelligence is paused; the window says why. A
  recording someone else started (a push-to-talk key, `wi voice start`) is never taken over: the window says one is
  already running, neither stops nor cancels it, and its words go where that recording was meant to go. The window
  cancels its own recording by the id `wi.voice` gave it, so a late cancel never reaches one started since. Alt+S starts
  or stops the window's recording from the keyboard. Escape cancels the window's own recording before it does anything
  else; pressed while the recording is still starting, the cancel waits for the start's reply, which says whose it is. If a recording ends without the window ending it (the time limit, no microphone, the recorder failed) the
  window shows the reason. When `wi voice status` names another recording (the window's own was ended elsewhere and
  someone else's runs now), the window's mic goes back to rest and says so; it never stops the other one.
- **Level.** While the window's recording listens, the window reads `level`, `quiet` and `id` from
  [`wi voice status`](VOICE.md#level-and-end-of-speech) about ten times a second, off the main loop. The ordinary window
  shows the level as a thin meter beside the mic; where the orb has its place, the orb shows it instead.
- **The orb.** Drawn only while the window's recording is starting, listening or transcribing, in a space to the right
  of the conversation column when the window is full screen and its conversation side (all of it in focus mode) is at
  least 1200 pixels wide; below 1360 pixels the column narrows to leave the orb 160. It is never larger than 420 by
  220 pixels, centred in that space, because every frame is drawn in full on the main loop. Otherwise it is hidden.
  It opens with the level, settles while the words are transcribed and fades out when the words arrive. It stops
  drawing entirely when it is hidden, faded out, or the window is hidden, and draws at most 30 frames a second.
- **Working light.** While the open conversation is running, a full-screen window's edge breathes with the theme's
  accent color: a CSS animation of the colors alone, in a few steps a second rather than every frame, since each step
  repaints the whole window (nothing is drawn by Python).
- **Motion.** With the desktop's animations off (`gtk-enable-animations`), the orb is a still figure that only changes
  size with the level, and the edge light is steady.
- **Left out.** The overlay's arrival sweep, floating dust, filament backdrop, letter-by-letter titles and the dissolve
  on close are not part of the window. The overlay's plain-Enter approval is not either: requests are still answered
  with their buttons, Alt+A and Alt+D.

## Keys

Ctrl+/ (or the `?` button) shows this list in the window. The window's keys, the list it shows and the table below all
come from one table (`KEYS` in `panel/assistant_model.py`), and a test holds this document to it.

| Keys | What it does |
|---|---|
| **Conversations** | |
| Ctrl+Tab | The next conversation, most recent first |
| Ctrl+Shift+Tab | The previous conversation |
| Ctrl+1…9 | The nth conversation in the list |
| Ctrl+K | Quick switcher: type to filter, Up and Down, Enter to jump |
| Ctrl+J | The next conversation that needs you: waiting for approval, then finished unseen, then still running |
| Ctrl+N | A new conversation |
| Ctrl+Shift+N | A new chat in a separate window |
| Ctrl+Down | One row down in the list |
| Ctrl+Up | One row up in the list |
| Ctrl+F | Search the list (the switcher while the list is folded away) |
| **Window** | |
| Ctrl+L | Focus the input |
| Alt+S | Start or stop speaking into the input |
| Ctrl+/ | Show these keys |
| F1 | Show what the assistant can do |
| F11 | Toggle fullscreen for the chat or image preview |
| Ctrl+Shift+F11 | Hide or show the toolbar |
| Escape | Cancel the window's recording, else close what is open on top, else hide the window |
| **Requests** | |
| Alt+A | Allow a request except remote work or a new host or tmux connection |
| Alt+D | Deny the waiting request |
| **Pictures** | |
| Alt+Left | Image mode: the picture made before |
| Alt+Right | Image mode: the picture made after |
| **Input** | |
| Enter | Send |
| Shift+Enter | A new line |
| **Desktop** | |
| Super+I | Show or hide the assistant |
| Super+Shift+I | Send the focused window to the assistant's workspace |
| Super+Ctrl+I | Bring the assistant's latest window here |
| Super+Alt+I | Go to the assistant's workspace |
| Super+T | Talk |
| Super+D | Dictate |

The desktop's keys are set by the desktop configuration, not by this window: yours may differ.

Ctrl+Tab and Ctrl+Shift+Tab go through the list as it is shown (the most recently active conversation first) and around at the ends.
Ctrl+K opens the quick switcher: type to filter by title and preview, Up and Down choose, Enter jumps, Escape closes.
Ctrl+J goes to the next conversation that needs you, in this order: one waiting for your approval, one that finished
while you were elsewhere (the dot in the list), one that is still running; pressed again it goes on to the next, and
it says so when nothing needs you. Sending work to a remote model requires a click on its own button.

The conversation follows new replies while you are at the bottom. Scroll up
to read earlier messages without losing your place as replies arrive. Choose
**Latest** to resume following the conversation. A new approval leaves your
draft, expanded tool steps and focus in place.

## Image mode

1. Turn on **Image** and choose an [image model](IMAGES.md#presets) by the
   input. Describe your picture in up to 6,000 characters.
2. Open **This chat** to adjust the shape or prompt. **Auto shape**
   follows a reference or makes a square. **Enhance prompt** is on by
   default. Choose a [local text model](IMAGES.md#prompt-enhancement)
   under **Prompt model**. For your exact wording, turn enhancement off
   and leave [**Style (LoRA)**](IMAGES.md#using-a-lora) at **None**.
3. Optionally, choose **Preview** by the input to edit the suggestion or
   **Undo** to restore your original text.
4. Press **Generate**. WI uses your edited preview as written. If you skip
   the preview, it adds detail automatically when **Enhance prompt** is on.

In **This chat**, **Check result** asks the model beside it to
[compare the picture with your request](IMAGES.md#the-picture-check) after
rendering. Changing that model also changes the chat. Turn off both
**Enhance prompt** and **Check result** to render without loading a chat model.
A private server needs its own opt-in for checks. Even with checks off, a
later chat turn can send the prompt and picture to the selected server.

Image settings belong to this chat until the window closes. Choose
**This chat → Use as image defaults** to save the image model, shape, style,
**Enhance prompt**, **Prompt model** and on-device check preference for new
chats. This never grants permission to send a picture to a server.
The launcher shortcut `image: a red cube` (or `img:`) starts a new image
chat with those defaults. Turn **Image** off to return to chat.

### Set up pictures in ordinary chat

With **Image** off and a chat model that supports tools, try this sequence.

1. “Which of my models would you use for an ultrawide watercolor wallpaper?
   Explain the trade-offs. Don't generate anything yet.”
2. “For this chat, set the shape to ultrawide and select your suggested
   model. Just change the settings.” Switch on **Image** to inspect the
   model and **This chat** controls, then switch it off to continue chatting.
3. “Draw a white lighthouse on a rocky headland in fog at dawn. Leave
   the left third of the image open for desktop icons.”

The settings change affects only this conversation in the running app.
Ask “Reset the image settings for this chat” to start over. To choose a
different model or shape for one picture, say “for this picture only.”
WI gives the chat model your current choices as guidance. Check **Run
details and prompt** below a result for the settings and words actually
used. After enhancement, look for **Run details and enhanced prompt**.
If the model leaves out your selected settings, WI fills them in on a
review card. Check the choices and press **Make it**. You can also ask
the chat to set the on-device prompt helper, turn enhancement on or off
and toggle local result checks for Image mode. Server access still
requires a separate decision.

### Edit or refine a picture

- **Use as reference** below a picture opens image mode and keeps your draft.
  You can also use **+** or paste one image. WI suggests an edit model when
  available unless you already picked a preset. For **Edit image**, describe
  the change following the [model's guidance](IMAGES.md#generate-edit-or-make-a-variation).
  For **Vary image**, describe the whole scene. Higher values on the
  **This chat → Change** slider allow larger changes.
- **This chat → Steps** adjusts sampling from 1 to 60 on supported presets.
  More steps take longer. **Reset** restores the preset's step count.
- **Stop** cancels this picture and returns your prompt. The **Try again**
  button reuses the rendered prompt and its settings with a fresh seed,
  skipping enhancement.
- To try the **current controls**, adjust them in **This chat** and type
  “try again” in Image mode. WI reuses the previous picture's description
  in this chat. “Try again with more fog” adds a change to that description.
  Use **Preview** to inspect the prompt when enhancement is on. If the
  last turn has no usable picture, select a thumbnail or describe the
  scene again. Attach any needed reference yourself.
- Select a thumbnail above the input to restore its available settings
  and the words used for rendering. WI skips enhancement when you reuse
  that prompt unchanged. **Alt+Left** and **Alt+Right** move between
  versions. Use **This chat → Keep seed** to compare variations with the same
  starting noise.

### Review a chat request

Turn **Image** off and describe the picture in chat. You can ask for a
model, shape or style by name, such as “Use FLUX.1 Dev and the Waterscape
style for an ultrawide wallpaper of a lighthouse in fog.” WI asks the
chat model to [check presets and compatible styles](TOOLS.md#models)
and explain its choice before rendering.

To see what the model actually requested, enable **Review picture prompts**
in the approvals menu. This setting applies across chats.
In Smart and Auto, the card lets you change the prompt, preset or shape
before **Make it**, or choose **Deny**. If you change the request, WI
declines the original tool call and renders your version without enhancement
in the same conversation. **Allow everything in this conversation** skips review.

## Approvals

The menu beside the title controls which requests the running app can answer
for you. Choices take effect immediately, including for pending requests.
Read-only tools that the engine already allows keep working in every mode.

| Setting | What runs without a card |
|---|---|
| **Ask every time** | Nothing that needs approval. Selecting this clears remembered grants. |
| **Smart** (default) | Pictures and validated changes to a chat's image settings. In the visible chat, focus or move windows and switch workspaces. |
| **Auto** | Smart actions in all chats, even when the window is hidden, plus validated local sandbox work with model-only network access. |
| **Allow everything in this conversation** | A broader grant for this chat until the app exits. It can skip picture review and approve other open requests. The exceptions below still apply. |

**Auto can run code and read files.** Limit `terminal.work.roots` to folders
you are comfortable sharing. When the sandbox receives a folder, it can read
its contents, including hidden files. See [what a run can see](WORK.md#what-a-run-can-see).

**Background indexing** in **Privacy and data** lets you pause clipboard
and terminal collection independently on supported desktops. The switches
apply at the next collection check. [What they cover](SECURITY.md#background-indexing).

**Desktop memory searches always ask.** Terminal reads ask by default.
Neither Auto nor the single-chat override can approve these requests.
Results can reach a connected private model.

**Connecting [tmux](TMUX.md) is a separate decision in every mode.**
Only **Connect and run** lets this chat start commands in the selected
session. Those commands run as your user outside the sandbox. **Disconnect**
blocks new commands and leaves existing builds running.

**Web access requires a decision for each chat.** The first request has an
**Allow once** button. A plain public HTTPS address can also offer **Trust
site in this chat**. The grant covers direct opens on that exact origin.
**Allow web in Auto for this chat** is a separate option in the approvals
menu during Auto. It permits screened public HTTPS opens and reads of the
current page, including in the background. **Revoke web access** returns to
asking. [Web permissions and limits](BROWSER.md#what-is-enforced-and-where)
explain what still prompts and what a page can disclose.

**Remote or unverified work models, browser typing and pressing browser
controls always require a decision.** Only the **Send to** button confirms
a remote task. Smart and Auto also ask about unknown or malformed requests.

- **Review picture prompts** lets you edit or deny a chat tool's image request.
  It applies when generating. Choose **Ask every time** to review changes
  to the chat's image settings too. A prompt you are editing stays open
  when you switch to Auto.
- **Always in this chat** on a card remembers that action category until
  the app exits. It is offered for pictures and window actions.
  **Ask next time** on an automatic receipt returns to Ask every time.
- The window saves Ask, Smart, Auto and the picture review preference in
  `assistant.json` next to the active config. This overrides the
  [starting mode](CONFIGURATION.md#approvals).
- Quitting stops automatic answers. Pending requests wait until the app
  reopens. [Errands](DESKTOP.md#errands) have separate rules.

## Work and remote models

The assistant can hand a task to the work tool ([`wi work`](WORK.md)): a sandboxed OpenCode run that reads only
the files it is given and writes into one new output folder. `work_models` lists the models such a run may use; one
whose provider is not the local one is **remote**: its task and the files it reads leave this device.

- Open **This chat** in chat mode to choose a **work model** when several
  are configured. Choosing sends nothing. Every new conversation starts
  local. WI adds `[work model: NAME]` after your message for the assistant
  and hides that line in your bubble. Approvals apply to the actual request.
- **A local work request** that needs approval gets a card that says, in plain words: the task, the files or folder it reads, where the
  results are written, and the model with LOCAL spelled out. Its button is **Run here**.
- **A remote work request** is a card of its own colour that says the same with REMOTE spelled out, and the line “This
  leaves this device: the task and the files it reads go to PROVIDER/MODEL” (and, when the run would share this
  computer's network, that too). It has two answers besides Deny. **Run locally instead** sends nothing: the request is
  refused with a note asking for the same task on the local work model, and that one request then runs without a
  second card if it arrives in the same turn. A later request or failed refusal brings the card back. **Send to MODEL** records your
  confirmation for exactly this task, these files and this model (`confirm_remote`, good once, for a minute) and then
  allows the request. No approval mode, no “allow always” and no key answers a remote request; were it allowed any
  other way, the tool itself would refuse to run it.
- **The remote banner** stays across the top of a conversation that has left this device, naming the model, and from
  the moment you click Send while the hand-off runs. It is drawn from the engine's own records (the conversation's
  flag and each work step's mark of where it ran) and from the window's knowledge of what it sent itself, never from
  anything a model or a tool wrote. **Back to local** on it resets the conversation's work model; the banner itself
  stays, since the conversation did leave. Such a conversation carries a `remote` tag in the list.
- **Try on a stronger model**, in **Ask again** under a finished answer or work step that stayed on this device (shown when a remote
  work model is configured and available), asks the assistant, in the same conversation, to hand the same question
  (and its documents) to the work tool with the remote model. That by itself sends nothing off this device: the
  assistant's request then shows the remote card, and Send on it is still your click.

## Documents

The `+` button's file chooser, and files dropped on the window, attach documents as well as pictures. What a file is
comes from its content, never its name: a picture goes to the vision model as before; plain text (UTF-8, strictly:
notes, Markdown, code, CSV, JSON, logs), a PDF and a `.docx` or `.odt` file are documents; anything else is refused.
A document is a chip with its name and size, at most eight of them.

- A **small text** (at most 12,000 characters, counted over all attached documents) is sent with your words, between
  two marker lines that name it as data and carry a fresh random tag, so nothing in the text can close the block: a
  quick question needs no tool.
- **Anything larger, and every PDF or office document**, is named to the assistant by its full path in one fixed,
  delimited list after your words (its two marker lines carry a fresh random tag too, so a file's name cannot
  stand in for them). The assistant can read them with the work tool.
  Individual paths are checked against the allowed roots and private
  folders. The [sandbox](WORK.md#what-a-run-can-see) sees the whole tree
  under any directory it is given.

A file is looked at off the main loop: only its first 64 KiB are read to tell what it is. Refused: what is not a
regular file (a folder, a device, a pipe is never opened to wait on), a link that leads out of your home folder or to a file in a hidden or private folder (even a small text: a link's name hides where it leads), an
empty file, one over 200 MB, and a path that cannot be written on one printable line. A file's name is only ever data:
it is cleaned where it is shown and travels as one line of the list. In image mode the attachment is the reference
picture, and a document is not taken.

## What it can do

F1, or “What can it do?” in the approval menu, shows a page read at that moment from the configuration the engine is
generated from (`wi.engine.capabilities`), never from a model and never from a list kept by hand: the models and the
default; the work models, each local or remote; the image presets and which can start from a reference; every tool
the assistant is given, by name with its one-line description, grouped (looks things up, acts on the desktop, makes
pictures, does work, uses your browser when that is enabled) and whether it runs by itself or asks (the engine's rule
for it, then this window's approval mode); the approval mode; where conversations, pictures and work results are
kept, and what can leave this device through web access or a model handoff. See [SECURITY.md](SECURITY.md#what-can-leave-this-machine).

## The engine

The engine is an `opencode serve` process that `wi` owns: started on demand on a random port of 127.0.0.1, with a
generated configuration, and used by the window, `wi chat` and the launcher alike.

```console
$ wi engine status
The engine is running on port 40123 (pid 4242) with qwen3.5:9b-32k, local only
* qwen3.5:9b  “Qwen 3.5”  as qwen3.5:9b-32k
  example/other-model:9b  as example/other-model:9b-32k
$ wi engine models      # the same list, without the first line
$ wi engine stop        # the next ask starts it again
$ wi engine start
```

- **Its own directories.** `HOME` and the XDG directories of the server are folders under `engine_home` (default
  `~/.local/share/wi/engine`, mode 0700). Nothing of your environment is passed on but `PATH`, locale and time zone, so
  the server does not see the providers or logins of your own opencode.
- **Provider checks.** The engine enables local Ollama and any private hosts you configured.
  It disables OpenCode's model server probes and verifies the exact set of loopback addresses
  and absence of stored logins. It checks each new conversation's provider, model and tools
  before sending anything.
- **The password** is chosen by `wi` and passed in the server's environment. It is stored only in
  `$XDG_RUNTIME_DIR/wi/engine.json` (0600) with the server's pid and start time, and is never on a command line or in
  any output. A recorded server is reused only when that process still runs with the same start time and answers to it.
- **Agents.** `assistant` handles conversations and `errand` runs unattended errands.
  [TOOLS.md](TOOLS.md#what-each-agent-may-call) lists their permissions. Both deny built-in
  OpenCode tools. Private host models without tool access use `chat-only`, which denies all tools.
- **Models.** `engine_models` (`terminal.assistant.models`) lists installed Ollama models; the first is the default and
  the only one the launcher and voice use. Unset, it is `agent_base_model`, else `ollama_model`. Each is used through a
  large-context copy (`qwen3.5:9b` becomes `qwen3.5:9b-32k`, from `agent_context`), created in Ollama the first time it
  is used; creating one copies metadata and downloads nothing. A listed model that is not installed is shown as such
  and never pulled. [Models and servers](#models-and-servers) adds your own entries alongside this list.
  After changing the managed list outside the app, run `wi engine stop` when idle.
- **Instructions.** The built-in `wi/instructions.md`, your monitor aliases, then your own `instructions_file`
  (default `~/.config/wi/instructions.md`) as plain text, first 4,000 characters.
- **Retention.** Conversations untouched for `engine_keep_days` (default 30) are deleted when the engine starts. See
  [SECURITY.md](SECURITY.md#what-is-stored-and-for-how-long) for everything that is kept and how to delete it.

The window never starts the engine just by opening. When the engine is stopped it says so and offers Start; sending
starts it too. If the engine goes away the window says so and keeps what it shows, and attaches again by itself once
something else (an errand, the launcher) has started it. An engine restarted underneath the window is noticed by
comparing the recorded server with the one the window is attached to: it reads the list and the open conversation again
and says “Reconnected”. What you typed and attached stays. While Intelligence is [paused](DESKTOP.md#switching-it-off)
the window says so and the input is off.

## Text is never trusted

Whatever a model, a tool, a file name or a title says is cleaned of control and direction-override characters and then
escaped whole. The only markup GTK is given is the few spans this program writes around that escaped text, so `<b>` in an
answer is shown as `<b>`. Nothing shown is ever run: the programs started here (`slurp`, `grim`, `xdg-open`,
`nautilus`) get fixed argument lists, with a path as one whole argument.

## Trying it without a model

`WI_ASSISTANT_FAKE=1 wi-assistant` shows the window over made-up conversations. `WI_ASSISTANT_SELFTEST=1 wi-assistant`
builds it over the same stand-in, drives it through its controls and exits 0 or 1; `WI_ASSISTANT_SELFTEST=hidden` does
the same without showing a window. `wi-assistant --snapshot /path/window.png` saves a picture of the running window,
drawn by GTK from its own widgets rather than read from the screen. With the self-test, `WI_ASSISTANT_SHOT=PATH` also saves a picture of the window, and `WI_ASSISTANT_DEBUG=1` makes the window print errors and the time to first text to standard error. From a checkout, `nix run .#wi-assistant` runs it.

## Limits

- Deleting or renaming is by the pointer; there is no key for it yet.
- The work model you choose, and Try on a stronger model, reach the work tool through the assistant: it is told which
  model to ask for, and a small local model may still ask for another or not hand off at all. Whatever it asks for,
  the card says what would really run, and a remote run is only ever your click.
- Before allowing typing or a button press, check the page in your browser. The card shows the field or control
  the assistant named and, when known, the last site it requested. A redirect or navigation can change the
  destination. After following a link, the card omits the site.
- A question answered without any tool (when it was about this computer, your memory or a file) cannot be told apart
  from one that needed none, so nothing marks it.
- Image guidance comes from the preset. **This chat** lets you adjust steps on [supported presets](IMAGES.md#presets).
- A document is not previewed, and an attached PDF or office document is only useful when the work model's sandbox can
  read it (`work_python`).
- While a card waits, or a picture is being made, Send is a Stop button: what you type stays in the input until then.
- For a targeted change such as “make the cube blue”, choose a preset with
  `reference = "edit"`. Strength-based variations can change the whole picture.
- A directly made picture waits in the conversation's inbox until the next turn delivers it; the window reads the inbox,
  other opencode clients would not show it before then.
- The screenshot commands are fixed (`slurp`, then `grim -g`); there is no configuration key for another tool.
- A long answer is drawn up to 60,000 characters, your own message up to 12,000 and a code block up to 20,000; Copy
  still takes all of a block.
- A word longer than 200 characters outside a code block (a long address, an encoded blob) is drawn with invisible
  breaks so it can wrap, and text selected from it carries them. Code blocks are exactly what was written.
- Tables are shown as they were written, in monospace, not laid out.
- The Nix package includes a WebP loader. When running from source, GTK needs
  the corresponding image loaders to show WebP and GIF previews.
