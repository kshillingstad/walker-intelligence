{
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.programs.walker-intelligence;
  term = cfg.terminal;
  pkg = pkgs.callPackage ./package.nix {};
  cli = pkgs.writeShellScript "intelligence-menu" ''
    ${lib.optionalString cfg.useSeenFile ''export INTELLIGENCE_SEEN="$XDG_RUNTIME_DIR/waybar-notifications-seen"''}
    ${lib.optionalString (cfg.embeddingSocket != null) ''export INTELLIGENCE_SOCKET="$XDG_RUNTIME_DIR"/${lib.escapeShellArg cfg.embeddingSocket}''}
    exec ${lib.getExe pkg} "$@"
  '';
  menu = name: title: parent: {
    text =
      builtins.replaceStrings ["@name@" "@title@" "@parent@" "@program@" "@extras@"]
      [
        name
        title
        parent
        (toString cli)
        (
          if name == "intelligence"
          then cfg.extraLua
          else ""
        )
      ]
      (builtins.readFile ./menu.lua);
  };
  wiConfig =
    {enabled = term.enabledQueries;}
    // lib.optionalAttrs (term.semanticMatching && cfg.embeddingSocket != null) {embedding_socket = cfg.embeddingSocket;}
    // lib.optionalAttrs (term.ollama.port != null) {
      ollama_port = term.ollama.port;
      ollama_model = term.ollama.model;
    };
in {
  options.programs.walker-intelligence = {
    enable = lib.mkEnableOption "Walker notification digests";
    useSeenFile = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Honor hidden IDs in the optional Waybar runtime file.";
    };
    parent = lib.mkOption {
      type = lib.types.strMatching "[a-zA-Z0-9_-]*";
      default = "";
      description = "Parent Elephant menu for Intelligence.";
    };
    extraLua = lib.mkOption {
      type = lib.types.lines;
      default = "";
      description = "Trusted Lua appended to GetEntries in the Intelligence menu.";
    };
    embeddingSocket = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Optional local llama.cpp embedding socket relative to XDG_RUNTIME_DIR.";
    };
    terminal = {
      enable = lib.mkEnableOption "the headless wi command. Independent of the Walker menus";
      package = lib.mkOption {
        type = lib.types.package;
        default = pkgs.callPackage ./wi.nix {};
        defaultText = lib.literalExpression "pkgs.callPackage ./wi.nix {}";
        description = "The wi package.";
      };
      enabledQueries = lib.mkOption {
        type = lib.types.listOf (lib.types.strMatching "[a-z0-9.*-]+");
        default = [];
        example = ["docker.*" "system.*" "git.changes"];
        description = ''
          Read-only queries a question may run without asking, by name or pattern.
          See `wi queries`. Nothing runs from a question unless it is listed here.
        '';
      };
      semanticMatching = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          Use embeddingSocket to match unfamiliar phrasings to a query. Rules are always
          tried first and remain the fallback when the server is absent.
        '';
      };
      ollama = {
        port = lib.mkOption {
          type = lib.types.nullOr lib.types.port;
          default = null;
          description = "Local Ollama port for explicit `wi query --think` and `wi explain --deep` requests.";
        };
        model = lib.mkOption {
          type = lib.types.str;
          default = "";
          description = "Installed local model used for those explicit requests.";
        };
      };
      zsh = {
        enable = lib.mkEnableOption "the Zsh question leader";
        leader = lib.mkOption {
          type = lib.types.strMatching "[^[:space:]'\\\\]{1,8}";
          default = "??";
          description = "Prefix that turns a prompt line into a question for `wi query`.";
        };
        missingCommand = lib.mkEnableOption ''
          an editable suggestion when Enter is pressed on a program that is not installed:
          a typo fix, or a temporary `nix shell` command found through nix-locate
        '';
      };
    };
  };
  config = lib.mkMerge [
    (lib.mkIf cfg.enable {
      home.packages = [pkg];
      xdg.configFile = {
        "elephant/menus/intelligence.lua" = menu "intelligence" "Intelligence" cfg.parent;
        "elephant/menus/alert-groups.lua" = menu "alert-groups" "Alert groups" "intelligence";
        "elephant/menus/alert-messages.lua" = menu "alert-messages" "Messages" "alert-groups";
      };
      systemd.user.services.walker-intelligence = lib.mkIf (cfg.embeddingSocket != null) {
        Unit = {
          Description = "Select representative alerts using local embeddings";
          PartOf = ["graphical-session.target"];
        };
        Service = {
          ExecStart = "${cli} rank";
          Restart = "on-failure";
          RestartSec = 10;
          UMask = "0077";
          Nice = 10;
        };
        Install.WantedBy = ["graphical-session.target"];
      };
    })
    (lib.mkIf term.enable {
      home.packages = [term.package];
      xdg.configFile."wi/config.json".text = builtins.toJSON wiConfig;
    })
    (lib.mkIf (term.enable && term.zsh.enable) {
      # After plugins and other hooks, so the saved accept-line already includes their wrappers.
      programs.zsh.initContent = lib.mkOrder 1450 ''
        WI_BIN=${lib.getExe term.package}
        WI_LEADER=${lib.escapeShellArg term.zsh.leader}
        WI_MISSING_COMMAND=${
          if term.zsh.missingCommand
          then "1"
          else "0"
        }
        source ${term.package}/share/wi/wi.zsh
      '';
    })
  ];
}
