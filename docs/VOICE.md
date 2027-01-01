# Voice

`wi voice` is push to talk: hold a key, speak, release. The recording is
transcribed on this machine by whisper.cpp, and the words go where typing them
would: to the assistant, or into the focused window. Nothing listens until a
key goes down.

Voice is off until `terminal.voice.enable` (`voice_enabled`) is set, and
refuses while Intelligence is [paused](DESKTOP.md#switching-it-off).

## Setting it up

```nix
programs.workstation-intelligence.terminal.voice = {
  enable = true;
  transcribe = ["${pkgs.whisper-cpp-vulkan}/bin/whisper-cli" "-m" "{model}" "-f" "{file}" "-nt" "-np" "{device}"];
  model = "/srv/models/ggml-base.en.bin";
};
```

Bind a key's press to `start` and its release to `stop`. With Hyprland:

```
bind = SUPER, T, exec, wi voice start --then ask      # talk to the assistant
bindr = SUPER, T, exec, wi voice stop
bind = SUPER, D, exec, wi voice start --then type     # dictate into the focused window
bindr = SUPER, D, exec, wi voice stop
```

Or bind one key to `wi voice toggle`, which starts when idle and stops when
listening.

You need `pw-record` (PipeWire) and `whisper-cli` with a ggml model file, and
`wtype` for dictation. `wl-copy` is used for the clipboard.

## Modes

Each recording has a mode, chosen at the press with `--then` (default:
`voice_then`, which defaults to `ask`) and kept until the release, so two keys
can share one `stop`.

| Mode | What happens to the words |
|---|---|
| `ask` | The same call as `wi launcher ask`: a conversation in the assistant window, or an errand, exactly as if you had typed them. See [the front door](DESKTOP.md#the-front-door). |
| `type` | Typed into the focused window with `voice_type` (default `wtype --`), followed by a space unless `voice_type_space` is false. If typing fails, the words are copied to the clipboard instead. |
| `copy` | Put on the clipboard. |
| `print` | Printed. The assistant window's microphone button uses this to put the words in its input. |

What is typed is one line of at most 500 printable characters. No newline,
tab, escape or other control character reaches the typing program, so
dictation never presses Enter or a key chord, and the words follow `--` so
they are never read as an option. Release the modifier keys along with the
key: characters typed while Super is still held are shortcuts to the
compositor.

## Commands

- `wi voice start [--then MODE]` begins recording and returns at once. A
  second `start` while one is running (key repeat) changes nothing. A recorder
  that writes no sound within 3 seconds is stopped.
- `wi voice stop` ends the recording, transcribes it, deletes it and acts on
  its mode. A release during start-up (a tap) discards the audio. If voice
  is disabled or Intelligence is paused when you release the key, the recorder
  stops and discards the audio. If either is off when transcription finishes,
  the transcript is discarded before it can be sent, typed, copied or printed.
- `wi voice toggle [--then MODE]` does whichever fits.
- `wi voice cancel` stops and discards. It also works while paused.
- `wi voice status [--json]` prints the state for a status bar and always
  exits 0.

```console
$ wi voice status --json
{"state": "idle", "mode": "", "seconds": 0, "note": ""}
```

`state` is `off`, `idle`, `starting`, `listening` or `transcribing`.
`starting` becomes `listening` once the recorder is really capturing. `note`
says how the last key press ended, for 2.5 seconds, and is empty otherwise. It
is always one of these fixed phrases and never the words that were said:
"Sent", "Typed", "Copied", "Heard nothing", "Cancelled", "Too long,
discarded", "The microphone did not start", "Could not transcribe",
"Intelligence is paused", "Voice is off". The
[change command](DESKTOP.md#a-status-bar-indicator) runs on every change of
state and once more when a note expires.

## Level and end of speech

While the state is `listening`, `status` also reports `level` (0 to 1, the
loudness of the last 200 ms) and `quiet` (seconds since the last speech, 0
until speech has been heard in this recording). Both are measured on the
16-bit WAV file the recorder is already writing, reading at most its last 10
seconds; nothing else listens. A sound counts as speech after 0.1 s above the
noise floor, so a click does not. The floor follows the quiet moments and,
once 2 s are measured, is at least the quietest 20 ms of the last 2 s, so
steady noise (a fan, a busy room) stops counting as speech. A reader that
starts polling late only knows about speech in the last 10 seconds. The
[assistant window](ASSISTANT.md#focus-mode) uses them for its meter and, when
`voice_stop_on_pause` (`terminal.voice.stopOnPause`, 0.5 to 10 seconds,
default off) is set, stops a recording it started once `quiet` reaches it. The
words land in the input to check before sending; nothing is sent by itself.
Push-to-talk keys and `wi voice stop` are unaffected. In Python, `start`
returns the recording's `id` (a repeat returns the running one's), and
`cancel(env, id)` discards only that recording, so the window never cancels
one someone else started after its own ended. While a recording is current,
`status` also reports its `id` (it only names the audio file in the private
runtime folder), so the window can tell that the recording it reads is no
longer its own and stop waiting for it, rather than stopping someone else's.

## What is kept

- The audio is a single file of mode 0600 in `$XDG_RUNTIME_DIR/wi`
  (memory-backed on most systems, not disk). It is deleted right after
  transcription, on cancel, on any error, when the transcribing `stop` is
  killed, and at the next start if a crash left one behind.
- A recording nobody stops is ended and discarded after `voice_max_seconds`
  (default 30).
- The transcript is treated as untrusted text: control sequences, characters
  no key types and markers such as `[BLANK_AUDIO]` are removed, it is cut to
  500 characters, and it is passed on as one argument, never run. It is not
  written to the state file (`voice.json` holds the state, the mode, process
  ids, times and a fixed note) and is not shown in the bar.
- In `ask` mode the words become a message in a conversation, which is kept
  like any other.

Recording, transcription and typing are local programs started with fixed
argument lists.

## Settings

| Option (`terminal.voice.…`) | Config key | Default |
|---|---|---|
| `record` | `voice_record` | `pw-record --rate 16000 --channels 1 --format s16`; the file path is appended, and it is stopped with SIGINT |
| `transcribe` | `voice_transcribe` | `whisper-cli -m {model} -f {file} -nt -np {device}`; the placeholders are replaced as whole arguments |
| `model` | `voice_model` | none: the ggml model file |
| `device` | `voice_device` | the CPU (`-ng`); a number becomes `-dev N` |
| `driver` | `voice_driver` | none |
| `maxSeconds` | `voice_max_seconds` | 30 |
| `timeout` | `voice_timeout` | 60 seconds for the transcriber |
| `action` | `voice_then` | `ask` |
| `type` | `voice_type` | `wtype --` |
| `typeSpace` | `voice_type_space` | true |

`driver` names the one Vulkan driver file the transcriber may load, passed as
`VK_DRIVER_FILES`. A Vulkan build of whisper.cpp opens every graphics card
when it starts, even on the CPU. Pointing it at the integrated card's driver
file (on NixOS with an AMD one,
`/run/opengl-driver/share/vulkan/icd.d/radeon_icd.x86_64.json`) makes it see
only that card, as device 0, and leaves a discrete card untouched.
