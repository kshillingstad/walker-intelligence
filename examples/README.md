# Home Manager examples

[workstation.nix](workstation.nix) combines the chat window, launcher, local
models, image presets, voice and sandboxed work. Start with the
[minimal setup](../docs/SETUP.md#install) and copy the sections you need.

The [Hyprland example](waybar/README.md) adds a right-hand task rail,
an Activity popup and an optional Waybar shortcut to an existing setup.

## Optional Vulkan embeddings on NixOS

These are starting points for x86-64 NixOS with Mesa. Enable
`hardware.graphics.enable = true;` in the system configuration. Confirm that
your user has access to the graphics render node. Inspect the hardware first.

```sh
lspci -nn | grep -Ei 'VGA|Display|3D'
ls /run/opengl-driver/share/vulkan/icd.d
nix shell nixpkgs#vulkan-tools -c vulkaninfo --summary
```

Choose **one** Home Manager example alongside the main module.

- [AMD](amd.nix) uses RADV and a Raphael Radeon, PCI ID `1002:164e`.
- [Intel](intel.nix) uses ANV and an example Alder Lake-S UHD 770, PCI ID
  `8086:4680`. This example has been evaluated, not hardware tested.

Copy the example and [igpu.nix](igpu.nix) together and adjust `pciId` and
`deviceMatch` to match your own device. The vendor ICD hides other vendors,
Mesa requests the exact ID, and an extra name check stops startup when
Vulkan0 does not match. These selectors cannot distinguish two identical
devices. Confirm the selected device in the journal.

```nix
{
  imports = [
    inputs.workstation-intelligence.homeManagerModules.default
    ./amd.nix # or ./intel.nix
  ];
}
```

Provide your own compatible embedding GGUF at
`~/.local/share/workstation-intelligence/model.gguf` before starting the service.
For example, review the terms of
[EmbeddingGemma 300M Q8_0](https://huggingface.co/ggml-org/embeddinggemma-300M-GGUF)
and install the model locally. No model weights are included in this project.
The MIT license covers the code only.

After applying your configuration, check the model and ranker.

```sh
systemctl --user status workstation-embeddings workstation-intelligence
journalctl --user -u workstation-embeddings -b -n 40
curl --unix-socket "$XDG_RUNTIME_DIR/workstation-embeddings/model.sock" http://localhost/health
```

The model runs on a private Unix socket. Without it, the menu continues
to show deterministic summaries. Stop both units to pause embedding work.
