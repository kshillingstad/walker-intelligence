# Images

Pictures are made on this machine by a one-shot program:
[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)'s
`sd-cli`, started once per picture. It exits when the picture is written, so
no server runs and no graphics memory is held between pictures.

## Ways to ask for a picture

| How | Who writes the prompt |
|---|---|
| **Image mode** in the assistant window (the picture button) | You. The words go to the program whole; no model reads them first. |
| `image: a red cube` (or `img:`) in the launcher | You. Opens a new conversation in image mode. |
| `wi image "a red cube"` | You. Prints the saved path. |
| `wi chat --image "a red cube"` | You. The picture is kept in a conversation and checked. |
| Asking the assistant in ordinary words ("draw a red cube") | The model, through its `image` tool. Turn on **Review picture prompts** in the approval menu to check or edit its wording in Smart or Auto. |

A description may be up to 6,000 characters. Nothing in `wi` shortens or
rewrites it; a longer one is refused, not cut.

```console
$ wi image "a lighthouse at dusk, oil painting"
Image · fast · 1024×1024 · 6.2 s
/home/you/Pictures/wi/20261226-223213-629269262.png
seed 629269262
$ wi image --preset quality --wide "a lighthouse at dusk"
$ wi image --seed 629269262 "a lighthouse at dusk, oil painting"    # the same picture again
$ wi image --ref ~/Pictures/sketch.png --strength 0.8 "a lighthouse at dusk, oil painting"
$ wi image status
```

`--quality` is short for `--preset quality`; `--wide` (1344×768) and `--tall`
(768×1344) change the shape from the square 1024×1024; `--open` shows the
result with `xdg-open`; `--json` prints the result as data.

## Presets

A **preset** is a name and the fixed arguments `sd-cli` gets for it: the model
files as absolute paths, the sampler settings and memory flags.

```nix
programs.workstation-intelligence.terminal.image = {
  runner = "${pkgs.stable-diffusion-cpp-vulkan}/bin/sd-cli";
  presets = {
    fast = ["-m" "/srv/models/schnell-q6_K.gguf" "--cfg-scale" "1" "--sampling-method" "euler" "--steps" "4"
            "--offload-to-cpu" "--diffusion-fa" "--disable-image-metadata"];
    quality = ["--diffusion-model" "/srv/models/dev-q6_K.gguf" "--clip_l" "/srv/models/clip_l.safetensors"
               "--t5xxl" "/srv/models/t5xxl-q8_0.gguf" "--vae" "/srv/models/ae.safetensors"
               "--cfg-scale" "1" "--guidance" "3.5" "--sampling-method" "euler" "--steps" "20"
               "--offload-to-cpu" "--diffusion-fa" "--disable-image-metadata"];
  };
};
```

- A name is lowercase letters, digits, `_` and `-`, at most 32 characters.
- `fast` is the default when there is one, otherwise the first one listed (alphabetical when the configuration is written by Home Manager).
- For each picture `wi` runs the program without a shell, as the preset's
  arguments followed by `-p PROMPT -s SEED -W WIDTH -H HEIGHT -o FILE`. The
  prompt is one argument, so one that starts with `-` or holds quotes,
  newlines or `$(…)` is only a prompt. A `<lora:…>` tag loses its opening
  bracket first, because `sd-cli` would otherwise open the file it names.
- Steps and guidance come from the preset. There is no per-picture override.
- `wi image status` lists the presets and says which model files are missing.
  Choose a preset in image mode or on the picture approval card. The model's
  [image tool](TOOLS.md#image) advertises only a prompt and a reference.

### Adding a model

1. Put the model on disk in a format `sd-cli` reads (a GGUF file, or
   safetensors). `sd-cli -M convert -m IN.safetensors --type q6_K -o OUT.gguf`
   converts and quantises one.
2. Add a preset with its arguments, as above.
3. Apply the configuration, check `wi image status`, then
   `wi image --preset NAME "…"`.

Model files are yours to obtain; none is shipped or downloaded.

## Reference pictures

A **reference** is one picture to start from. Choose it with `+` in image
mode or `--ref PATH` on the command line. To reuse an earlier attachment,
choose **Use as reference** under its preview in the chat. This switches to
image mode and loads the picture. Type your description and press **Send**.
The same button appears below pictures made directly in image mode.

Use a regular PNG, JPEG or WebP file up to 32 MB. The image program gets a
private copy after `wi` checks the file's first bytes. Remove documents and
extra pictures from the draft before switching to image mode.

In ordinary chat, `wi` saves a private copy of each picture and gives the
model its exact reference path. If any copy fails, the whole message stays
unsent. Check free space and write access to the engine's cache, then retry.
For an older chat with a missing path, use **Use as reference** or attach
the picture again.

**Strength** (0.05 to 1) is how far the new picture may move from the
reference; the default is the preset's, else 0.75. Without a size, the picture
takes the nearest of the three shapes to the reference's own.

With the default reference mode, describe the whole picture you want. For
a change such as "make the cube blue", use a preset with an instruction
model and `reference = "edit"`.

Per-preset options say what a preset does with a reference:

```nix
programs.workstation-intelligence.terminal.image.presetOptions = {
  fast = { referenceArgs = ["--steps" "8"]; strength = 0.75; };
  quality.strength = 0.8;
  sketch = { reference = false; promptWords = 60; };
};
```

| Option | Meaning |
|---|---|
| `reference = true` (default) | The reference is the picture to change: the program gets `-i COPY --strength S`. |
| `reference = "edit"` | For an instruction model such as FLUX.1 Kontext: the program gets `-r COPY` and no strength, and your words are the instruction. |
| `reference = false` | Asking this preset for a reference is an error that names the presets that take one. |
| `referenceArgs` | Arguments added after the preset's own only when a reference is given, so a later `--steps` wins. |
| `strength` | The preset's default strength. |
| `promptWords` | How many words this preset's text encoder reads. The description is still passed whole; the result says how many words were not used. |

The `"edit"` path passes the flags as `sd-cli --help` documents them and is
covered by tests against a stand-in program. It has not been run against a
real instruction model.

## The picture check

After a picture is made directly in a conversation (image mode, or
`wi chat --image`), the conversation's model is asked once, with the picture,
whether it shows what was asked for. It must answer one line: `match`,
`partial` or `mismatch`, and a short reason. Anything else, a failure, or 90
seconds without an answer leaves the picture "not checked". Pausing before
the check starts keeps the generated picture and skips the check.

The check is one model's opinion and can be wrong in both directions. It is
shown as a line under the picture and nothing is ever made again because of
it. Turn it off with `terminal.image.check = false`, or for one picture with
`wi chat --image --no-check`.

## What the program does while it runs

- Its progress is reported as "Loading the model…", "Step 3 of 4",
  "Decoding…".
- One picture is made at a time. A second request waits its turn and gives up
  after `image_timeout` seconds.
- After `image_timeout` seconds (default 300) the program's process group is
  killed. If `wi` itself is stopped, the program is killed with it and no
  partial file is left.
- `wi image stop` and `wi release` end a picture being made by another `wi`.
- If the program reports out of memory, every model Ollama holds is unloaded
  and the picture is tried once more.
- The Ollama model otherwise stays loaded, unless
  `terminal.image.keepQuestionModel = false`.

## Where pictures are kept

Pictures are saved in `image_dir` (default `~/Pictures/wi`) as
`<date>-<time>-<seed>.png`. The name never contains anything from the prompt.
Beside each is a `.json` sidecar file with the prompt, seed, preset, size and,
when one was used, the reference's name and the strength. Delete the two files
to delete a picture; `wi` keeps no other index of them. A picture made in a
conversation is also stored inside that conversation in the engine's own data
(see [SECURITY.md](SECURITY.md#what-is-stored-and-for-how-long)).

## ComfyUI

The code can also send prompts to a ComfyUI server in place of the program.
It is the backend used when no `runner` is configured; see
[LEGACY.md](LEGACY.md#comfyui-as-the-image-backend).
