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
```

The launcher and the talk key lead here: `wi launcher ask` starts a new conversation and shows it, unless a local model
labels the words an errand ("bring up the build dashboard"), which runs unattended and is only listed. See
[the front door](DESKTOP.md#the-front-door).

There is one window. A second call is handed to the running one, which shows itself and does what was asked. Closing
the window and `--quit` quit the program: nothing stays in the background, and the engine keeps the conversations.
Escape closes what is open on top (the quick switcher, a sheet) and otherwise only hides the window: the program
stays, and the desktop's key or another `wi-assistant` shows it again where it was. `--toggle` only hides a focused
window, so the same key brings it back at once; a window that is shown but not focused is brought to the current
workspace instead. The Wayland app id (the class in compositor rules) is
`wi-assistant`; the application id on the session bus is `dev.wi.Assistant`. With Hyprland, for example:

```
bind = SUPER, I, exec, wi-assistant --toggle
windowrule = match:class ^wi-assistant$, float on, center on, size 1080 740
```

The [window colors](CONFIGURATION.md#window-colors) follow the Home Manager palette.
Run `wi-assistant --quit` and reopen it after a theme change. Hiding the window
keeps its current colors.

## What it shows

- **The list** is grouped by day (Today, Yesterday, a weekday, Previous 30 days, then months). Each row is the title and
  the start of the last answer. A spinner marks a conversation that is working, `asks` one that waits for your answer,
  `errand` one that ran unattended, a model's label one that is not on the default model, `remote` one whose work was
  sent to a remote model, and a dot one that finished while you were looking elsewhere (it goes when you open it). Search filters by title and preview as you type and, from three characters, also asks
  the engine, which finds older conversations by title. Right-click a row (or use the button beside the title) to
  rename or delete; delete asks first.
- **The conversation** shows your words on the right and the answers as they arrive.
  A tool call opens to its arguments and output.
- **Copy Markdown** below a finished reply keeps its formatting and code fences.
  It excludes tool output and reasoning. **Copy code** copies an inline snippet
  directly or opens a chooser when the reply has several. Code blocks and
  tables have their own buttons. Copying a block preserves indentation and tabs
  and leaves out the fences. **Copy command** on a tmux card copies the command
  without connecting or running it.
- **Pictures** open in the chat when you click the preview. Use **1:1** to
  scroll at actual size, **Fit** to see the whole image and **F11** to switch
  fullscreen. **Escape** returns to your draft. A preview blocks chat and
  approval shortcuts. **Copy image** and **Ctrl+C** in the preview copy
  full-size pixels to the desktop clipboard.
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
- **The model menu** beside the microphone names the model that answers and lists the configured ones
  (`engine_models`, by their labels; see [the engine](#the-engine)); one that is not installed is greyed
  and says so (opening the menu looks again, so a model pulled meanwhile can be chosen). With one model configured there is no menu. Choosing a model in an open conversation changes it from the
  next message on, and a small note ("Switched to …") marks the place. With no conversation open the choice is for the
  next new one. The window remembers the choice only until it is closed; the launcher and voice always use the
  default. The first answer after a change takes a few seconds longer while Ollama swaps the models, shown as the usual
  "Working…".
- **Private hosts** appear in the same menu when [configured](CONFIGURATION.md#private-model-hosts).
  Connecting authorizes that host and model for the selected chat. The banner identifies
  the destination. **Use this device** switches back. New chats start on this device and
  reopening the app requires a new connection before you continue a host chat.
  If a connection drops, WI stops and lets you choose what to do. Host selection never
  changes the launcher, voice, unattended errands or the separate work approval.
- **The work model menu** beside it (“Work: …”, shown when more than one work model is configured) names the model a
  hand-off to the work tool uses in this conversation: see [Work and remote models](#work-and-remote-models).
- **Ask again** under a finished answer lists the other installed models. It starts a new conversation with the
  same title on that model, sends the same words (and the pictures and documents that went with them, if their files
  are still there) and opens it, so the two answers sit next to each other in the list.
- **The `?` button** beside the title shows the keys, and the approval menu has “What can it do?”: see
  [Keys](#keys) and [What it can do](#what-it-can-do).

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
| Ctrl+Down | One row down in the list |
| Ctrl+Up | One row up in the list |
| Ctrl+F | Search the list |
| **Window** | |
| Ctrl+L | Focus the input |
| Ctrl+/ | Show these keys |
| F1 | Show what the assistant can do |
| F11 | Toggle fullscreen for the chat or image preview |
| Escape | Close what is open on top, else hide the window |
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

Click the picture button to switch the chat and work menus to an **image model** picker.
Choose a [preset](IMAGES.md#presets) such as **FLUX.1 Schnell · Fast**. The row above the prompt
controls shape (auto, square, wide or tall), seed and reference strength. **Send** passes up to
6,000 characters directly to the image program. The window remembers your preset and shape until
it closes. Turn image mode off to return to the same chat model.

For pictures requested by the assistant, enable **Review picture prompts** in the approvals menu.
The card lets you switch image models or edit the prompt before clicking **Make it**.

To reuse an attachment, click **Use as reference** under the picture in
your message. This opens image mode and keeps your draft. Choose a preset
that supports a reference and send when ready. If an old attachment has
expired, attach the original again. When a picture cannot be saved for use
by the tools, the app keeps the draft and explains the problem.

In image mode the `+` chooses a **reference**: one picture (the newest replaces it) to start the new one from. A
strength slider appears with it, set to the preset's own default (`image_runner_options`); it is not shown for a preset
that takes no reference or takes it as an instruction model. A reference gives a new picture in the likeness of the old
one, so describe all of what you want, not the change (see [IMAGES.md](IMAGES.md#reference-pictures)).

A request shows as your bubble (with the reference, small), then the program's progress (“Loading the model…”,
“Step 3 of 20”) with Stop, which ends this picture only (the program, or its wait behind another picture) and gives
your words back. A picture in progress holds up its own conversation, not the others. Then the picture, with its preset,
time and reference in small print, and one line under it: whether it matches the request, as the conversation's model
judged it ([the check](IMAGES.md#the-picture-check)), with **Try again** (the
same words, preset, shape and reference; a new picture) and **Use as reference** (the picture becomes the reference
of your next request, and image mode stays on). The check is a hint and never makes anything by itself. The picture and
its request are part of the conversation: switch image mode off and ask about it, and the model has seen it.

A picture the model made through its own tool carries the preset it used in small print, too. From the launcher,
`image: a red cube` (or `img:`) opens a new conversation here in image mode with those words.

**The refine strip.** In image mode every picture made in the conversation is a thumbnail in a strip above the input,
oldest first, its words in its tooltip. A click loads that picture's request back into the input (its words, preset,
shape, reference and strength) and scrolls the conversation to it; nothing is made until you send. Alt+Left and
Alt+Right, or the arrows beside the strip, step through the versions. **Keep seed** (enabled once a version is chosen)
makes the next picture from that version's seed, so only your change of words changes the picture; without it, and
with Try again, each picture gets a new seed. A picture the assistant made through its tool is in the strip with what
its tool step shows: the preset, the seed, and the words as far as the step's one line holds them. Steps and guidance
are not offered: the image program takes them from the preset (`image_runner_presets`) and has no per-request
override.

**Changing the words of a picture the assistant asks to make.** Its card shows the words it would use in a field you
can edit, with the preset and the shape, and **Make it** and **Deny**. Unchanged, Make it allows the request as it is.
Changed (words, preset or shape), the picture is made from yours: the engine's answer to a request can only allow or
refuse it, not alter its arguments, so the window refuses the assistant's request (its turn ends there) and hands your
words to the image program directly, in the same conversation, exactly as image mode does. To review picture requests in Smart and Auto,
turn on **Review picture prompts** in the approval menu.

## Approvals

The menu beside the title controls which requests the running app can answer
for you. Choices take effect immediately, including for pending requests.
Read-only tools that the engine already allows keep working in every mode.

| Setting | What runs without a card |
|---|---|
| **Ask every time** | Nothing that needs approval. Selecting this clears remembered grants. |
| **Smart** (default) | Pictures in any chat. In the visible chat, focus or move windows and switch workspaces. |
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

- **Review picture prompts** lets you edit or deny a picture before it runs.
  A prompt you are editing stays open when you switch to Auto.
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

- **The work model menu** (“Work: Example”, with a `remote` tag when it is one) sets what a hand-off from this
  conversation would use. Choosing sends nothing. The local model is the default, the choice is the conversation's
  own, and every new conversation starts local again. The choice travels to the assistant as one fixed line after your
  words (`[work model: NAME]`, not drawn in your bubble); the approval rules apply to the actual request.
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
  and never pulled. The engine reads the list when it starts: after changing it, run `wi engine stop`.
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
- Image steps and guidance cannot be set per picture: the image program takes them from the preset.
- A document is not previewed, and an attached PDF or office document is only useful when the work model's sandbox can
  read it (`work_python`).
- While a card waits, or a picture is being made, Send is a Stop button: what you type stays in the input until then.
- A reference changes the whole picture a little or a lot; it cannot recolour one thing or follow “make it blue”. That
  needs an instruction model (an `"edit"` preset), which is plumbed but was not run.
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
