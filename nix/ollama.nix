{
  config,
  lib,
  pkgs,
  ...
}: let
  terminal = config.programs.workstation-intelligence.terminal;
  cfg = terminal.ollama;
  service = cfg.service;
  backend =
    if service.gpu
    then service.gpuBackend
    else "cpu";
  package = pkgs."ollama-${backend}";
  address = "127.0.0.1:${toString cfg.port}";
in {
  options.programs.workstation-intelligence.terminal.ollama = {
    port = lib.mkOption {
      type = lib.types.nullOr lib.types.port;
      default =
        if service.enable
        then 11435
        else null;
      defaultText = lib.literalMD "`11435` when the service is enabled, otherwise `null`";
      description = "Local Ollama port used by WI and the optional user service.";
    };
    model = lib.mkOption {
      type = lib.types.str;
      default = "";
      description = "Installed local model to use for inference. Pull the model once as the user.";
    };
    auto = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Ask the local model for every question instead of only with --think.";
    };
    service = {
      enable = lib.mkEnableOption "a local, loopback-only Ollama user service and CLI for WI";
      gpu = lib.mkEnableOption "GPU acceleration for the WI-managed Ollama service";
      gpuBackend = lib.mkOption {
        type = lib.types.enum ["cuda" "vulkan"];
        default = "cuda";
        description = "Backend to use when GPU acceleration is enabled. Requires compatible host drivers.";
      };
    };
  };

  config = lib.mkMerge [
    {
      assertions = [
        {
          assertion = !service.gpu || service.enable;
          message = "Set terminal.ollama.service.enable to manage GPU acceleration with WI. External servers manage their own backend.";
        }
      ];
    }
    (lib.mkIf service.enable {
      assertions = [
        {
          assertion = terminal.enable && cfg.model != "";
          message = "The WI Ollama service requires terminal.enable and a non-empty terminal.ollama.model.";
        }
        {
          assertion = cfg.port != null && cfg.port >= 1024;
          message = "Choose an unprivileged terminal.ollama.port (1024–65535) for the WI Ollama user service.";
        }
      ];

      home.packages = [package];
      home.sessionVariables.OLLAMA_HOST = address;
      systemd.user.services.wi-ollama = {
        Unit.Description = "Workstation Intelligence local model server";
        Service = {
          ExecStart = "${lib.getExe package} serve";
          Nice = 10;
          Environment =
            [
              "OLLAMA_HOST=${address}"
              "OLLAMA_NO_CLOUD=1"
              "OLLAMA_KEEP_ALIVE=90s"
            ]
            ++ lib.optionals (backend == "cpu") ["CUDA_VISIBLE_DEVICES=-1" "OLLAMA_VULKAN=0"]
            ++ lib.optional (backend == "vulkan") "OLLAMA_VULKAN=1";
          Restart = "on-failure";
          RestartSec = 5;
        };
        Install.WantedBy = ["default.target"];
      };
    })
  ];
}
