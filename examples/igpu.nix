# Home Manager module factory. Requires a NixOS Mesa Vulkan driver and a local GGUF.
{
  driver,
  pciId,
  deviceMatch,
  model ? "%h/.local/share/workstation-intelligence/model.gguf",
}: {
  pkgs,
  lib,
  ...
}: let
  llama = pkgs.llama-cpp.override {vulkanSupport = true;};
  server = "${llama}/bin/llama-server";
  check = pkgs.writeShellScript "check-igpu" ''
    set -eu
    devices=$(${server} --list-devices 2>&1)
    printf '%s\n' "$devices" >&2
    printf '%s\n' "$devices" | ${pkgs.gnugrep}/bin/grep -Ei 'Vulkan0: .*('${lib.escapeShellArg deviceMatch}')' >/dev/null
  '';
in {
  programs.workstation-intelligence = {
    enable = true;
    embeddingSocket = "workstation-embeddings/model.sock";
  };
  systemd.user.services.workstation-embeddings = {
    Unit = {
      Description = "Local embeddings on a selected Mesa iGPU";
      ConditionPathExists = model;
      PartOf = ["graphical-session.target"];
    };
    Service = {
      Environment = [
        "VK_DRIVER_FILES=/run/opengl-driver/share/vulkan/icd.d/${driver}_icd.x86_64.json"
        "MESA_VK_DEVICE_SELECT=${pciId}!"
      ];
      RuntimeDirectory = "workstation-embeddings";
      RuntimeDirectoryMode = "0700";
      UMask = "0077";
      ExecStartPre = check;
      ExecStart = "${server} -m \"${model}\" --alias gemma --embeddings --host %t/workstation-embeddings/model.sock --device Vulkan0 --split-mode none -ngl 99 -c 2048 -b 2048 -ub 2048 -np 1 -t 2 -tb 2 --poll 0 --poll-batch 0 --cache-ram 0";
      Nice = 10;
    };
    Install.WantedBy = ["graphical-session.target"];
  };
}
