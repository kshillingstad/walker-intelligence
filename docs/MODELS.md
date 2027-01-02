# Add models without rebuilding

Open the [chat model menu](ASSISTANT.md#models-and-servers) and choose
**Models and servers… → Model folder…**. Select an existing directory you
trust and choose **Save folder**. Use real directories and files throughout.
WI skips symbolic links. Keep private weights off shared or unencrypted drives.

| Under the selected folder | What happens |
|---|---|
| `llm/` | Put single-file chat GGUFs here. Reopen the chat picker, choose **Import…**, then **Import and add**. Ollama stores a local copy. |
| `image/` | Complete bundles appear in the **Image** picker. Put files here or use one subfolder per model. |
| `image/shared/` | Encoders and VAEs that several bundles use. Files beside the model take priority. |
| `lora/<family>/` | [LoRA adapters](#lora-adapters) appear under compatible local image presets. |
| `3d/` | Storage only. For editable parts, ask a chat model for [OpenSCAD source](ASSISTANT.md#what-it-shows). |

Run `wi models list` to see configured chat tags, import candidates, image
preset IDs and missing components. Discovery checks names and headers.
The runtime determines compatibility. Removing the folder in WI leaves
your files and imported models in place.

## Paste a Hugging Face URL

Choose **Models and servers… → Add from Hugging Face…**. Pick a destination
and paste a public repository or file link. **Inspect** looks up public
metadata at huggingface.co without credentials. It sends the repository
and revision. No chat or prompt is included. Select a single GGUF or
safetensors file, check the pinned revision and size, and choose how to
use it. Private, gated and split files need a different workflow.

**Download** uses the configured cache. Allow an upstream download
explicitly for a missing file. For a chat GGUF, confirm the separate
Ollama import. For an adapter, choose the family it was trained for.
Image models still need the [matching components](#image-bundles).

### Installing on a registered server

Chat registration alone never enables installs. Configure both ends
with Home Manager. The following example enables a dedicated SSH alias
only for an existing server named `studio` on the given forwarded port.

```nix
programs.workstation-intelligence.terminal.modelInstallers.studio = {
  sshHost = "studio-model-installer";
  port = 11436;
};
```

On the server, enable the WI command with a local cache, an existing
destination directory and an explicit repository policy.

```nix
programs.workstation-intelligence.terminal = {
  enable = true;
  modelCache.hfRoot = "/srv/huggingface/hub";
  modelReceiver = {
    library = "/srv/models";
    repositories = [ "owner/repository" ];
    sha256 = []; # Deny all until populated with approved file digests.
  };
};
```

Use a verified SSH host key and a dedicated identity. Restrict that key
on the server to a forced command such as
`restrict,command="/absolute/path/to/wi models receive-hf"`. A client-side
command cannot limit what an unrestricted SSH key can do. The receiver
uses only its local configuration and a small JSON request on stdin.
No new listening socket is needed. A missing `sha256` list allows any
verified file in the approved repositories. The default file limit is
32 GiB. Cache misses and imports require both server opt-in
(`allowUpstream` or `importGguf`) and a user action. An imported tag still
needs approval in any inference allowlist and selection in the chat picker.

## Image bundles

Configure a compatible [sd-cli runner](IMAGES.md#presets) once. These
example filenames match WI's built-in recipes. Provide exactly one of
each required component.

| Main file | Components |
|---|---|
| `schnell-aio-q6_K.gguf` | Self-contained |
| `flux1-dev-q6_K.gguf` or `flux1-kontext-dev-Q6_K.gguf` | `clip_l.safetensors`, `t5xxl-q8_0.gguf`, `ae.safetensors` |
| `flux-2-klein-4b.safetensors` | `qwen_3_4b.safetensors`, `flux2_ae.safetensors` |
| `flux-2-klein-9b.safetensors` | `qwen_3_8b.safetensors`, `flux2_ae.safetensors` |
| `flux-3-image-klein-Q8_0.gguf` | `Qwen3-VL-4B-Instruct-Q4_K_M.gguf`, `flux2_ae.safetensors` |
| `ideogram_4.6-Q4_K_M.gguf` | `Qwen3-VL-8B-Instruct-Q4_K_M.gguf`, `flux2_ae.safetensors` |
| `z_image_turbo-Q3_K.gguf` | `Qwen3-4B-Instruct-2507-Q4_K_M.gguf`, `ae.sft` |
| `qwen-image-Q8_0.gguf` | `Qwen2.5-VL-7B-Instruct-Q8_0.gguf`, `qwen_image_vae.safetensors` |
| `qwen_image_2.1-Q4_K.gguf` | `Qwen3VL-8B-Instruct-Q4_K_M.gguf`, `qwen_image_2.1_vae_bf16.safetensors`. Add `mmproj-Qwen3VL-8B-Instruct-F16.gguf` for edits. |
| `ming_image_0.1_design_bf16.safetensors` | `ming_image_0.1_ling_mini_2.0_bf16.safetensors`, `ming_image_vae_bf16.safetensors`, `tokenizer.json` |

Use a [configured preset](IMAGES.md#presets) for other architectures.
Renaming a file cannot change its architecture. WI ignores scripts in the folder.

## LoRA adapters

Put a trusted `.safetensors` adapter directly under `lora/<family>/` in
your model folder. Match the exact base model it was trained for. WI
recognizes the family from the local runner's main weights filename.

| Base model | Folder under `lora/` |
|---|---|
| FLUX.1 Dev, Schnell or Kontext | `flux1-dev`, `flux1-schnell` or `flux1-kontext-dev` |
| FLUX.2 Klein 4B or 9B | `flux2-klein-4b` or `flux2-klein-9b` |
| FLUX 3 Image Klein or Klein Base | `flux3-image-klein` or `flux3-image-klein-base` |
| Qwen Image or Qwen Image 2.1 | `qwen-image` or `qwen-image-2-1` |
| Z-Image Turbo, Ideogram 4.6 Dev or Ming-Image Design | `z-image-turbo`, `ideogram-4-6` or `ming-image-0-1-design` |

Run `wi models list` to see discovered styles under each preset, then
[choose one in Image mode](IMAGES.md#using-a-lora). Use
`wi models list --json` to inspect activation words and strengths.

For `lora/flux1-dev/waterscape.safetensors`, an optional `waterscape.json` beside it
sets the menu label, activation words and initial strength. Omit any
fields you don't need. WI skips invalid settings, malformed adapter
headers and conflicting base model declarations.

```json
{
  "label": "Waterscape",
  "trigger": "watercolor illustration in the style of WTRSCPE003",
  "strength": 1
}
```

### Pull a pinned style

With a [Hub cache](#optional-model-cache) configured, this command installs
the adapter and JSON file above. Check the terms for both
[FLUX.1 Dev](https://huggingface.co/black-forest-labs/FLUX.1-dev) and
[Waterscape](https://huggingface.co/bingbangboom/flux-waterscape) first.
This example uses installed weights or the cache. If the file is
missing, add `--allow-upstream` to let the cache host download it.

```sh
wi models pull hf --kind lora --family flux1-dev \
  --repo bingbangboom/flux-waterscape --file WTRSCPE003.safetensors \
  --as waterscape.safetensors --revision b22fed490f51489da03968129f32bce85538efd2 \
  --bytes 171969424 --sha256 18bf4b57aecdd1555d9eb90ec245a6a511d22f3bf6dfe329583e3a3dd2646f5d \
  --label Waterscape --trigger 'watercolor illustration in the style of WTRSCPE003' \
  --strength 1
wi models list
```

`--as` sets the local filename. The label, trigger and strength stay
in the local JSON file. A pull preserves existing files and reports
conflicting settings.

## Optional model cache

A cache supplies weights for local inference. To send a chat to another
computer, configure a [private model host](CONFIGURATION.md#private-model-hosts)
separately.

```nix
programs.workstation-intelligence.terminal.modelCache = {
  registry = "192.168.1.20:9188";
  ollamaHost = "model-server";
  hfHost = "model-server";
  hfRoot = "/srv/models/huggingface/hub";
};
```

For JSON configuration, use `model_cache` with keys `registry`, `ollama_host`,
`hf_host` and `hf_root`. Configure only the sources you use. The Ollama
registry uses HTTP on a trusted private IPv4 address for pulls. Set
`ollamaHost` to list tags on its source server via loopback port 11434.
For Hugging Face, provide the absolute path to the Hub cache. Leave
`hfHost` empty for a local folder. Each remote host needs a verified SSH
alias, noninteractive login and Python 3.

```sh
wi models cache                       # Both configured sources, newest first
wi models cache ollama --filter qwen  # Matching tags on the cache host
wi models cache hf --sort size        # Largest weights first
wi models cache local                 # This machine's installed Ollama tags
```

Listings read metadata only. The date is the last modification in UTC.
Sizes are per tag or file and can count shared weights more than once.
The cache host can have tags that the registry doesn't serve. Pulls take
explicit library tags. Use `--json` for exact byte counts, Unix timestamps,
Hub revisions and available SHA-256 digests. Use `wi models list` to
check the pickers offline.

```sh
wi models seed gemma4:12b --allow-upstream
wi models pull gemma4:12b
wi models pull ideogram
wi models verify ideogram
wi models seed ideogram
```

**Pulls use installed weights and the cache by default.** A missing tag or
file stops the pull. Add `--allow-upstream` to let local Ollama download
the tag or the cache host fetch missing Hub files. Add `--hf-auth` only
when the Hub download needs the cache host's token. Keep tokens out of
WI settings. Pulling a model sends no chat content.

**Seed an Ollama tag once** to share it across machines. With
`--allow-upstream`, WI asks `ollamaHost` over SSH to download that exact
library tag if missing. Existing tags are left in place. Run `pull` on
each client to install it from the registry and add it to the picker.
Seeding alone leaves the local picker unchanged.

The `ideogram` bundle pins the three files for [Ideogram 4.6 Dev](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev)
for noncommercial use. **Verify** checks the cached files against their
sizes and SHA-256 hashes. **Seed** copies matching files from the model
folder into the Hub cache. The Ollama registry is read-only.

For one GGUF or safetensors file, use the publisher's full commit, byte
count and SHA-256 digest. Choose `llm`, `image`, `shared`, `3d` or
[`lora` with `--family`](#pull-a-pinned-style) for the destination.

```sh
wi models pull hf --kind llm --repo "$OWNER/$REPO" --file "$FILE" \
  --revision "$COMMIT" --bytes "$BYTES" --sha256 "$SHA256"
```
