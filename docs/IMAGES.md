# Images

With the local runner configured, WI starts
[stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)'s
`sd-cli` once per picture. It exits after saving the picture and releases
its graphics memory. Without a runner, WI uses [ComfyUI](#comfyui).

## Generate, edit or make a variation

Suppose you want a picture of a mug. The choice depends on what you already
have and what you want to keep.

| Goal | What to use | Example prompt |
|---|---|---|
| Make a new picture | **Generate** with no reference. Describe the finished picture. | “A blue ceramic mug on a pale oak table, side view, morning light.” |
| Change one detail in a picture | **Edit image** with a reference. Name the change and what should stay. | “Change the glaze to blue. Keep the logo, handle and background.” |
| Explore a different look | **Vary image** with a reference. Describe the whole new scene. A lower **Change** value stays closer to the original. | “A watercolor of a blue mug on a pale oak table, loose brushwork.” |

One model can support several workflows. [FLUX 3 Image Klein](#flux-3-image-klein)
can both create and edit. For its edits, describe the complete finished scene
with the change included.

In a typical ComfyUI graph, trace the sampler's **latent_image** input.
**Empty Latent Image** gives generation a blank starting point. A variation
uses **VAE Encode** to start from your picture, and **denoise** controls how
far it can change. An instruction edit uses the picture as context for the
requested change.

A **LoRA** (low-rank adaptation) is a small set of learned adjustments for a
compatible base model. For example, a woodcut LoRA could give the mug carved
lines and ink textures. In a ComfyUI workflow, a LoRA loader applies those
adjustments to the model before sampling. In WI, [choose a style](#using-a-lora)
to apply an adapter. **Enhance prompt** works on the text instead.

### Choose an image model

In ordinary chat, try “Which of my image models would suit a poster
with a short headline? Explain the trade-offs before generating.”
The assistant can use [the local model list](TOOLS.md#models) to check
available settings. Model tips are starting points. Your preset determines
which controls are available.

| Goal | First choice if installed | What to watch for |
|---|---|---|
| Explore compositions quickly | [FLUX.1 Schnell](https://huggingface.co/black-forest-labs/FLUX.1-schnell) | Start with four steps. A style trained for Dev needs a different base. |
| Make a watercolor wallpaper | [FLUX.1 Dev](https://huggingface.co/black-forest-labs/FLUX.1-dev) with a [matching LoRA](MODELS.md#lora-adapters) | The bundled recipe uses 20 steps. Reduce style strength if the paint overwhelms the subject. |
| Change a detail in a photo | [FLUX 3 Image Klein](https://huggingface.co/black-forest-labs/flux-3-image-klein#prompting) | Describe the whole finished scene, including what stays. A short instruction can change the framing. |
| Lay out a poster or sign | [Ideogram 4.6 Dev](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev) | Quote the exact headline, specify placement and check the lettering. Review the noncommercial license before use. |

To compare presets, keep the same prompt and shape. Switch off enhancement
and clear the style for a baseline. A shared seed can help compare small
changes within one model. Switching models can change the composition even
with the same seed.

### Using a LoRA

1. [Add a compatible adapter](MODELS.md#lora-adapters) to your model folder.
   In **Image** mode, choose its installed base model, such as **FLUX.1 Dev**.
2. Open the **This chat** gear and find **Style (LoRA)**. It appears when
   WI finds a matching adapter for the local runner. Choose one style or
   **None**. **Strength** ranges from 0.05 to 1.5 and starts at the
   adapter's configured value or 0.8.
3. Describe the scene normally. The prompt helper knows you chose a style
   but receives neither its filename nor its activation words. The local
   runner puts any activation words before your prompt. Typing LoRA tags
   cannot load an adapter.

To compare strengths, select a finished picture in the strip, turn on
**Keep seed** and adjust only **Strength**. **Change** controls how far
a variation can move from a reference picture.

Changing the image model clears the style. If the selected file disappears,
changes or gets a new activation phrase, choose the style again or select
**None**. WI needs room in the picture folder for a temporary copy of
the adapter while rendering.

## Ways to ask for a picture

| How | Who writes the prompt |
|---|---|
| **[Image](ASSISTANT.md#image-mode)** in the assistant window | You, with **Enhance prompt** on by default. For your exact wording, turn it off and select **None** for style. |
| `image: a red cube` (or `img:`) in the launcher | Opens a new image conversation with your [saved defaults](#image-defaults). |
| `wi image "a red cube"` | You. Prints the saved path without starting a chat. |
| **Image** in the [Ask panel](LEGACY.md#wi-ask-the-small-panel) | You. Shows the result without starting a chat. |
| `wi chat --image "a red cube"` | You. Keeps the picture in a conversation and [checks it](#the-picture-check) by default. |
| Asking the assistant in ordinary words ("draw a red cube") | The chat model calls its `image` tool with your description. |

WI accepts descriptions up to 6,000 characters and rejects longer ones.

### Prompt enhancement

**Enhance prompt** keeps your words and asks an on-device Ollama model for short
additions. For the blue mug, it might suggest “Soft side lighting. Matte
ceramic texture.” For instruction edits it can only add a reminder about
what to preserve. It receives text alone, without your reference picture
or chat history. Describe any details it needs to preserve.

**This chat → Prompt model** lets you choose the helper. **Auto** uses your
on-device chat model or, for a private-server chat, the default model on
this device.

Choose **Preview** beside the input to edit the suggestion before rendering.
**Undo** brings back your original text. If you go straight to **Generate**,
WI enhances automatically. Expand **Run details and enhanced prompt**
under the result to see the text it used.
If the helper is unavailable, the description exceeds 3,200 characters
or the suggestion fails a check, WI tells you it used the original.
**Stop** cancels the request.

The CLI, Ask panel and chat image tool skip automatic enhancement.
**Review picture prompts** lets you inspect, edit or deny the chat model's
request before generation in Smart or Auto. **Allow everything in this
conversation** skips review. Changing the chat model leaves the selected
image generator alone. WI has no separate safe and unrestricted image
pipelines or built-in content classifier.

### Image defaults

In **Image** mode, choose the model by the input. Open the **This chat**
gear to change shape, [style](#using-a-lora), enhancement, the prompt model or the
[picture check](#the-picture-check). Each chat keeps its own choices while
the window is open. You can also [change settings in ordinary chat](ASSISTANT.md#set-up-pictures-in-ordinary-chat)
without rendering. To try a new setting on the same subject, type
“try again” in Image mode. The [**Try again** button](ASSISTANT.md#edit-or-refine-a-picture)
reuses the earlier recipe with a new seed.

Choose **Use as image defaults** to save those settings for new chats.
For picture checks, only the on-device preference carries over. Checking
a picture on a private server always requires a separate opt-in. Steps,
reference strength and seed stay out of the saved defaults.

### Command line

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

`--quality` is short for `--preset quality`. Use `--wide` (1344×768) or
`--tall` (768×1344) to change the shape from the square 1024×1024.
`--open` shows the result with `xdg-open`. `--json` prints the result as data.

## Presets

A **preset** gives `sd-cli` the model paths, sampler settings and memory flags.
For automatic discovery, choose **Models and servers… → Model folder…**
and add a [supported bundle](MODELS.md#image-bundles) under `image/`.

In the assistant, turn on **Image** to choose a preset. **This chat** lets
you adjust steps, reuse a previous picture's seed and choose a shape.
For wallpapers, choose **Desktop** (1536×864) or **Ultrawide** (1728×720).
These are base render sizes without an extra upscaling pass. Both `wi image`
and `wi chat --image` accept `--size desktop` and `--size ultrawide`.
**Auto shape** keeps to square, wide or tall for references and uses square
without a reference.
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
    quality = ["--diffusion-model" "/srv/models/flux1-dev-q6_K.gguf" "--clip_l" "/srv/models/clip_l.safetensors"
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
- **This chat → Steps** is available for runner presets with an explicit
  `--steps` value from 1 to 60. A reference can have a different default
  in `referenceArgs`. **Reset** restores the applicable default. **Try again**
  keeps an override. Guidance always comes from the preset.
- `wi image status` lists the presets and says which model files are missing.
  Choose a preset in Image mode or on the picture approval card. A chat
  model with tools can also [request a specific recipe](TOOLS.md#image).

### Adding a model

1. Put the model on disk in a format `sd-cli` reads (a GGUF file, or
   safetensors). `sd-cli -M convert -m IN.safetensors --type q6_K -o OUT.gguf`
   converts and quantises one.
2. Add a preset with its arguments, as above.
3. Apply the configuration, check `wi image status`, then
   `wi image --preset NAME "…"`.

WI ships without weights. Supply your own files or use the
[model cache](MODELS.md#optional-model-cache).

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

WI accepts one reference.
For this model, [describe the completed scene](https://huggingface.co/black-forest-labs/flux-3-image-klein)
including the edit, framing, background and light. Use a full caption even
when changing one detail.

You can use one `quality` preset for both creation and reference edits.
If it sets `reference = "edit"` and there is no separate `edit` preset, WI
resolves older `edit` recipes to `quality`. The same seed can produce a
different picture after changing models. When the assistant calls the
image tool with a reference and no preset or strength, WI prefers an
instruction editing preset. Image mode also selects an edit preset when
you add a reference unless you already chose a model or restored a version.
The CLI keeps its own default.

Read the [model license](https://huggingface.co/black-forest-labs/flux-3-image-klein/blob/main/LICENSE.md#L179)
before use. Section 2(e) sets filtering or output review conditions for
the Qualifying User grant, including private display and transmission.
WI's prompt review and visual match check serve different purposes.

## Reference pictures

A **reference** is one picture to start from. Choose it with `+` in image
mode or `--ref PATH` on the command line. To reuse an earlier attachment,
choose **Use as reference** under its preview in the chat. This switches to
image mode and loads the picture. You can also paste a picture with
**Ctrl+V**. The newest picture replaces the reference.

Use a regular PNG, JPEG or WebP file up to 32 MB. The image program gets a
private copy after `wi` checks the file's first bytes. Remove documents and
extra pictures from the draft before switching to image mode.

In ordinary chat, `wi` saves a private copy of each picture and gives the
model its exact reference path. If any copy fails, the whole message stays
unsent. Check free space and write access to the engine's cache, then retry.
For an older chat with a missing path, use **Use as reference** or attach
the picture again.

- **Vary image** uses the **This chat → Change** slider. Describe the
  entire picture. Strength (0.05 to 1) controls how far it may move from the
  reference. The default is the preset's strength or 0.75.
- **Edit image** uses a preset with `reference = "edit"`. For an instruction
  model, try “make the cube blue”. [FLUX 3 Image Klein](#flux-3-image-klein)
  works best with a full description of the edited scene.

With **Auto shape**, WI chooses the closest of the three shapes to the reference.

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

Turn on **This chat → Check result** before generating to ask the chat model
to compare the finished picture with your original request, even when
**Enhance prompt** adds detail. Changing the model beside this checkbox also
changes the chat model. The check returns `match`,
`partial` or `mismatch` with a short reason. It can be wrong and never
triggers another render. A failed check, a pause before it starts or a
90-second timeout leaves the saved picture unchecked.

- **On this device**, the checkbox starts at `terminal.image.check`
  (default true) unless you [saved a default](#image-defaults) in the
  window. Turn off both **Enhance prompt** and **Check result** to render
  without a chat model.
- **On a private server**, checks start off. Enabling a check sends the
  picture and prompt to that server. The app never saves this permission
  across restarts. Even with checks off, the picture and prompt stay in
  the conversation and can reach the server in a later turn.
- **On the command line**, `wi chat --image` follows `terminal.image.check`.
  Use `wi chat --image --no-check` to skip one check. To generate outside
  chat, use `wi image` or the Ask panel's Image mode.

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
A `.json` file beside each picture contains the prompt before style
activation words, seed, preset, size and any step override. Styled pictures
also record the adapter ID, label and strength. A reference adds its name
and, for variations, the change strength.
Delete both files to remove the saved picture and its recipe. Pictures made
in a conversation have a [separate copy in chat history](SECURITY.md#what-is-stored-and-for-how-long).

## ComfyUI

The code can also send prompts to a ComfyUI server in place of the program.
It is the backend used when no `runner` is configured; see
[LEGACY.md](LEGACY.md#comfyui-as-the-image-backend).
