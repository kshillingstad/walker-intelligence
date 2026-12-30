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
| `3d/` | Storage only. For editable parts, ask a chat model for [OpenSCAD source](ASSISTANT.md#what-it-shows). |

Run `wi models list` to see configured chat tags, import candidates, image
preset IDs and missing components. Discovery checks names and headers.
The runtime determines compatibility. Removing the folder in WI leaves
your files and imported models in place.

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

## Optional model cache

A cache supplies weights for local inference. To send a chat to another
computer, configure a [private model host](CONFIGURATION.md#private-model-hosts)
separately.

```nix
programs.workstation-intelligence.terminal.modelCache = {
  registry = "192.168.1.20:9188";
  hfHost = "model-server";
  hfRoot = "/srv/models/huggingface/hub";
};
```

For JSON configuration, use `model_cache` with keys `registry`, `hf_host`
and `hf_root`. Configure only the sources you use. The Ollama registry
uses HTTP on a trusted private IPv4 address. For Hugging Face, give the
absolute path to an existing Hub cache. Leave `hfHost` empty for a local
cache or use a verified SSH alias with noninteractive login and Python 3.

```sh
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

The `ideogram` bundle pins the three files for [Ideogram 4.6 Dev](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev)
for noncommercial use. **Verify** checks the cached files against their
sizes and SHA-256 hashes. **Seed** copies matching files from the model
folder into the Hub cache. The Ollama registry is read-only.

For one GGUF or safetensors file, use the publisher's full commit, byte
count and SHA-256 digest. Choose `llm`, `image`, `shared` or `3d` for the destination.

```sh
wi models pull hf --kind llm --repo "$OWNER/$REPO" --file "$FILE" \
  --revision "$COMMIT" --bytes "$BYTES" --sha256 "$SHA256"
```
