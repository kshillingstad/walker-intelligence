# Example Home Manager module. Change model paths, monitor names and work roots before use.
# Omit the image or voice sections if you have no local weights for them.
{
  inputs,
  pkgs,
  ...
}: {
  imports = [inputs.workstation-intelligence.homeManagerModules.default];
  programs.workstation-intelligence = {
    enable = true; # notification digest and catch-up menus
    assistant.enable = true;
    ask.launcher = {
      enable = true;
      # changedCommand = ["pkill" "-RTMIN+8" "waybar"];   # refresh a bar indicator
      # memoryCommand = ["my-memory" "find"];             # your own memory search, if you have one
    };
    terminal = {
      enable = true;
      enabledQueries = ["docker.*" "system.*" "systemd.*" "git.changes"];
      ollama = {
        port = 11434; # Existing server. For a WI-managed server, remove this line and enable the service.
        # service.enable = true;
        # service.gpu = true; # CUDA by default, or set service.gpuBackend = "vulkan".
        model = "qwen3.5:9b";
      };
      pauseFile = "~/.local/state/intelligence-paused";
      assistant = {
        models = ["qwen3.5:9b"];
        modelLabels = {"qwen3.5:9b" = "Qwen 3.5";};
        approval = "smart";
        keepDays = 30;
      };
      desk = {
        browserNewWindow = ["firefox" "--new-window"];
        workWorkspace = "assistant-work";
        monitors = {
          Main = "DP-1";
          Side = "DP-2";
        };
      };
      image = {
        runner = "${pkgs.stable-diffusion-cpp-vulkan}/bin/sd-cli";
        presets = {
          fast = ["-m" "/srv/models/schnell-q6_K.gguf" "--cfg-scale" "1" "--steps" "4" "--offload-to-cpu" "--diffusion-fa" "--disable-image-metadata"];
          quality = ["--diffusion-model" "/srv/models/dev-q6_K.gguf" "--clip_l" "/srv/models/clip_l.safetensors" "--t5xxl" "/srv/models/t5xxl-q8_0.gguf" "--vae" "/srv/models/ae.safetensors" "--cfg-scale" "1" "--steps" "20" "--offload-to-cpu" "--diffusion-fa" "--disable-image-metadata"];
        };
        presetOptions.fast = {
          referenceArgs = ["--steps" "8"];
          strength = 0.75;
        };
      };
      voice = {
        enable = true;
        transcribe = ["${pkgs.whisper-cpp-vulkan}/bin/whisper-cli" "-m" "{model}" "-f" "{file}" "-nt" "-np" "{device}"];
        model = "/srv/models/ggml-base.en.bin";
      };
      work = {
        enable = true;
        roots = ["~/Documents" "~/Code"];
        # A remote model is optional. Each run on it needs your click.
        # models = [
        #   { name = "ollama-local/qwen3.5:9b"; label = "Local"; }
        #   { name = "example/big-model"; label = "Example cloud"; remote = true; hosts = ["api.example.org"]; }
        # ];
      };
      # browser.enable = true;          # see ../docs/BROWSER.md first
    };
  };
}
