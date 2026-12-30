# Images

With the local runner configured, WI starts
[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)'s
`sd-cli` once per picture. It exits after saving the picture and releases
its graphics memory. Without a runner, WI uses [ComfyUI](#comfyui).

## Ways to ask for a picture

| How | Who writes the prompt |
|---|---|
| **Image mode** in the assistant window (the picture button) | You. The prompt goes straight to the image program. |
| `image: a red cube` (or `img:`) in the launcher | You. Opens a new conversation in image mode. |
| `wi image "a red cube"` | You. Prints the saved path without starting a chat. |
| **Image** in the [Ask panel](LEGACY.md#wi-ask-the-small-panel) | You. Shows the result without starting a chat. |
| `wi chat --image "a red cube"` | You. Keeps the picture in a conversation and [checks it](#the-picture-check) by default. |
| Asking the assistant in ordinary words ("draw a red cube") | The chat model calls its `image` tool with your description. |

WI accepts descriptions up to 6,000 characters and rejects longer ones.
The local runner strips the opening bracket from LoRA tags to prevent
the prompt from loading files.

**Review picture prompts** lets you inspect, edit or deny the chat model's
request before generation in Smart or Auto. **Allow everything in this
conversation** skips review. Changing the chat model leaves the selected
image generator alone. WI has no separate safe and unrestricted image
pipelines or built-in content classifier.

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

In the assistant, click the picture button to put the image model picker
where the chat model usually appears. It shows the configured presets.
WI recognizes common FLUX.1, FLUX.2 Klein, FLUX 3 Image Klein and Z-Image Turbo filenames.
Other models use their preset names. Set `presetOptions.<name>.label` to
customize the entry in image mode, the picture approval card and the Ask panel.
Changing the label leaves `wi image --preset NAME` and saved recipes intact.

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
  presetOptions.quality.label = "FLUX.1 Dev · Quality";
};
```

- A name is lowercase letters, digits, `_` and `-`, at most 32 characters.
- `fast` is the default when there is one, otherwise the first one listed (alphabetical when the configuration is written by Home Manager).
- For each picture `wi` runs the program without a shell, as the preset's
  arguments followed by `-p PROMPT -s SEED -W WIDTH -H HEIGHT -o FILE`. The
  prompt is one argument, so one that starts with `-` or holds quotes,
  newlines or `$(…)` is only a prompt.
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

### FLUX 3 Image Klein

For the distilled checkpoint, use a runner with [FLUX 3 support](https://github.com/leejet/stable-diffusion.cpp/blob/400a530/docs/models/flux3.md).
The model needs the matching Qwen3-VL 4B encoder and FLUX.2 VAE. Start
with 16 steps, Euler, CFG 1 and the runner's default discrete scheduler.
On x86-64 NixOS with an NVIDIA driver, WI offers a pinned [CUDA 12 runner](https://github.com/leejet/stable-diffusion.cpp/releases/tag/master-1352-400a530).
Run `nix run .#wi-image-cuda -- --list-devices` from the checkout to verify
your GPU. The example uses the [Home Manager input](SETUP.md) and sample
model paths. On other hardware, point `runner` at a compatible `sd-cli`.

```nix
programs.workstation-intelligence.terminal.image = {
  runner = "${inputs.workstation-intelligence.packages.x86_64-linux.wi-image-cuda}/bin/sd-cli";
  presets.detail = [
    "--diffusion-model" "/srv/models/flux-3-image-klein-Q8_0.gguf"
    "--llm" "/srv/models/Qwen3-VL-4B-Instruct-Q4_K_M.gguf"
    "--vae" "/srv/models/flux2_ae.safetensors"
    "--cfg-scale" "1" "--steps" "16" "--sampling-method" "euler"
    "--offload-to-cpu" "--disable-image-metadata"
  ];
  presetOptions.detail.reference = "edit";
};
```

WI accepts one reference and sends your wording directly in image mode.
For this model, [describe the completed scene](https://huggingface.co/black-forest-labs/flux-3-image-klein)
including the edit, framing, background and light. Use a full caption even
when changing one detail.

You can use one `quality` preset for both creation and reference edits.
If it sets `reference = "edit"` and there is no separate `edit` preset, WI
resolves older `edit` recipes to `quality`. The same seed can produce a
different picture after changing models. When the assistant calls the
image tool with a reference and no preset or strength, WI prefers an
instruction editing preset. The CLI and image mode keep their own defaults.

Read the [model license](https://huggingface.co/black-forest-labs/flux-3-image-klein/blob/main/LICENSE.md#L179)
before use. Section 2(e) sets filtering or output review conditions for
the Qualifying User grant, including private display and transmission.
WI's prompt review and visual match check serve different purposes.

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

## The picture check

After a picture is made directly in a conversation (image mode, or
`wi chat --image`), the conversation's model is asked once, with the picture,
whether it shows what was asked for. It must answer one line: `match`,
`partial` or `mismatch`, and a short reason. Anything else, a failure, or 90
seconds without an answer leaves the picture "not checked". Pausing before
the check starts keeps the generated picture and skips the check.

This is a visual match check. It can be wrong and never triggers another
render. Turn it off with `terminal.image.check = false`, or for one picture
with `wi chat --image --no-check`.

**Where the picture goes.** The check sends the prompt and picture to
the conversation's selected model, including a private host you connected.
Disabling the check still leaves both in the chat for later turns. To
generate outside chat, use `wi image` or the Ask panel's Image mode.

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
