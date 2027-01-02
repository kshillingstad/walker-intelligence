{
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.programs.workstation-intelligence;
  term = cfg.terminal;
  tmuxPackage = config.programs.tmux.package or pkgs.tmux;
  colorType = lib.types.strMatching "#[0-9a-fA-F]{6}";
  base16 = name: builtins.match "base0[0-9A-F]" name != null;
  # Some desktops pass their palette to all Home Manager modules as c. It may also be absent
  # or unrelated, so only inspect values under the sixteen Base16 names.
  desktopColors = config._module.args.c or {};
  pkg = pkgs.callPackage ./ambient.nix {};
  cli = pkgs.writeShellScript "intelligence-menu" ''
    ${lib.optionalString cfg.useSeenFile ''export INTELLIGENCE_SEEN="$XDG_RUNTIME_DIR/waybar-notifications-seen"''}
    ${lib.optionalString (cfg.embeddingSocket != null) ''export INTELLIGENCE_SOCKET="$XDG_RUNTIME_DIR"/${lib.escapeShellArg cfg.embeddingSocket}''}
    exec ${lib.getExe pkg} "$@"
  '';
  askBody = ''
    table.insert(entries, 1, {
      Text = "Ask a question", Subtext = "Ask about this computer in plain words",
      Icon = "dialog-question-symbolic",
      Actions = { ask = "(sleep 0.2; ${lib.getExe cfg.ask.package}) >/dev/null 2>&1 &" },
    })
  '';
  imageBody = lib.optionalString cfg.ask.imageEntry ''
    table.insert(entries, 2, {
      Text = "Make an image", Subtext = "Describe a picture and generate it locally",
      Icon = "image-x-generic-symbolic",
      Actions = { image = "(sleep 0.2; ${lib.getExe cfg.ask.package} --image) >/dev/null 2>&1 &" },
    })
  '';
  studioAt =
    if cfg.ask.imageEntry
    then 3
    else 2;
  studioBody = lib.optionalString (term.image.startCommand != []) ''
    table.insert(entries, ${toString studioAt}, {
      Text = "Open ComfyUI", Subtext = "Start the image studio and open it in the browser",
      Icon = "applications-graphics-symbolic",
      Actions = { image = "(sleep 0.2; ${lib.getExe term.package} image open) >/dev/null 2>&1 &" },
    })
    table.insert(entries, ${toString (studioAt + 1)}, {
      Text = "Stop ComfyUI", Subtext = "Free the graphics card",
      Icon = "media-playback-stop-symbolic",
      Actions = { image = "${lib.getExe term.package} image stop >/dev/null 2>&1 &" },
    })
  '';
  # Lua does not expand "~", so a leading "~/" becomes $HOME there.
  luaString = builtins.replaceStrings ["\\" "\"" "\n"] ["\\\\" "\\\"" "\\n"];
  # Generative entries are left out while the desktop toggle's marker file exists.
  unlessPaused = body:
    if term.pauseFile == null
    then body
    else ''
      local pausefile = "${luaString term.pauseFile}"
      if pausefile:sub(1, 2) == "~/" then pausefile = (os.getenv("HOME") or "") .. pausefile:sub(2) end
      local marker = io.open(pausefile)
      if marker then marker:close() end
      if not marker then
      ${body}
      end
    '';
  askEntry = lib.optionalString cfg.ask.enable (unlessPaused (askBody + imageBody + studioBody));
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
          then askEntry + cfg.extraLua
          else ""
        )
      ]
      (builtins.readFile ../desktop/walker/menu.lua);
  };
  launcher = cfg.ask.launcher;
  hostLabel =
    lib.types.addCheck lib.types.str (s:
      builtins.stringLength s <= 80 && builtins.match "[^[:cntrl:]]+" s != null && s == lib.trim s);
  hostModel = tag:
    builtins.stringLength tag
    <= 128
    && builtins.match "([A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*(:[A-Za-z0-9][A-Za-z0-9._-]*)?" tag != null
    && builtins.match "(.*[-:]cloud.*|.*:local)" (lib.toLower tag) == null;
  validHostModels = host: let
    tags = builtins.attrNames host.models;
  in
    tags
    != []
    && lib.all hostModel tags
    && (host.backend != "ollama" || lib.allUnique (map (tag: lib.removeSuffix ":latest" (lib.toLower tag)) tags))
    && lib.all (tag: builtins.hasAttr tag host.models) host.toolModels;
  hostPorts = map (host: host.port) (builtins.attrValues term.assistant.hosts);
  # `image.fast` and `image.quality` are the two presets of older configurations; `image.presets` names any number.
  imagePresets = lib.filterAttrs (_: argv: argv != []) ({inherit (term.image) fast quality;} // term.image.presets);
  # Per preset, only what was set: wi fills in the rest (a reference is the picture to change, at strength 0.75).
  imageOptions = lib.mapAttrs (_: o:
    lib.optionalAttrs (o.reference != true) {inherit (o) reference;}
    // lib.optionalAttrs (o.label != "") {inherit (o) label;}
    // lib.optionalAttrs (o.referenceArgs != []) {reference_args = o.referenceArgs;}
    // lib.optionalAttrs (o.strength != null) {inherit (o) strength;}
    // lib.optionalAttrs (o.promptWords != null) {prompt_words = o.promptWords;})
  term.image.presetOptions;
  wiConfig =
    {enabled = term.enabledQueries;}
    // lib.optionalAttrs launcher.enable {
      launcher_open = launcher.open;
      launcher_terminal = launcher.terminal;
      launcher_memory = launcher.memoryCommand;
      launcher_memory_min = launcher.memoryMinimum;
      launcher_web = launcher.webSearch;
    }
    // lib.optionalAttrs (launcher.enable && launcher.changedCommand != []) {asks_changed = launcher.changedCommand;}
    // lib.optionalAttrs (launcher.enable && launcher.route != null) {launcher_route = launcher.route;}
    // lib.optionalAttrs (term.handoff.send != null) {handoff_send = term.handoff.send;}
    // lib.optionalAttrs (term.handoff.agent != null) {handoff_agent = term.handoff.agent;}
    // lib.optionalAttrs (term.handoff.directory != null) {handoff_directory = term.handoff.directory;}
    // lib.optionalAttrs (term.semanticMatching && cfg.embeddingSocket != null) {embedding_socket = cfg.embeddingSocket;}
    // lib.optionalAttrs (term.ollama.port != null) {
      ollama_port = term.ollama.port;
      ollama_model = term.ollama.model;
      ollama_auto = term.ollama.auto;
    }
    // lib.optionalAttrs (term.modelCache != null) {
      model_cache = {
        inherit (term.modelCache) registry;
        ollama_host = term.modelCache.ollamaHost;
        hf_host = term.modelCache.hfHost;
        hf_root = term.modelCache.hfRoot;
      };
    }
    // lib.optionalAttrs (term.modelInstallers != {}) {
      model_installers = lib.mapAttrs (_: entry: {
        ssh_host = entry.sshHost;
        inherit (entry) port;
      }) term.modelInstallers;
    }
    // lib.optionalAttrs (term.modelReceiver != null) {
      model_receiver = {
        inherit (term.modelReceiver) library repositories sha256;
        allow_upstream = term.modelReceiver.allowUpstream;
        import_gguf = term.modelReceiver.importGguf;
        max_bytes = term.modelReceiver.maxBytes;
      };
    }
    // lib.optionalAttrs (term.image.startCommand != []) {comfyui_start = term.image.startCommand;}
    // lib.optionalAttrs (term.image.stopCommand != []) {comfyui_stop = term.image.stopCommand;}
    // lib.optionalAttrs (term.image.url != null) {comfyui_url = term.image.url;}
    // lib.optionalAttrs (term.image.backend != null) {image_backend = term.image.backend;}
    // lib.optionalAttrs (term.image.runner != null) {image_runner = term.image.runner;}
    // lib.optionalAttrs (imagePresets != {}) {image_runner_presets = imagePresets;}
    // lib.optionalAttrs (imageOptions != {}) {image_runner_options = imageOptions;}
    // lib.optionalAttrs (term.image.enhance != null) {image_enhance = term.image.enhance;}
    // lib.optionalAttrs (term.image.check != null) {image_check = term.image.check;}
    // lib.optionalAttrs (term.assistant.approval != null) {assistant_approval = term.assistant.approval;}
    // lib.optionalAttrs term.assistant.focus {assistant_focus = true;}
    // lib.optionalAttrs (term.image.timeout != null) {image_timeout = term.image.timeout;}
    // lib.optionalAttrs (term.image.directory != null) {image_dir = term.image.directory;}
    // lib.optionalAttrs (!term.image.keepQuestionModel) {image_keep_llm = false;}
    // lib.optionalAttrs (term.desk.browser != []) {desk_browser = term.desk.browser;}
    // lib.optionalAttrs (term.desk.browserNewWindow != []) {desk_browser_new_window = term.desk.browserNewWindow;}
    // lib.optionalAttrs (term.desk.monitors != {}) {desk_monitors = term.desk.monitors;}
    // lib.optionalAttrs (term.desk.workWorkspace != null) {desk_work_workspace = term.desk.workWorkspace;}
    // lib.optionalAttrs (!term.desk.foregroundErrands) {desk_foreground_errands = false;}
    // lib.optionalAttrs (term.assistant.models != []) {engine_models = term.assistant.models;}
    // lib.optionalAttrs (term.assistant.modelLabels != {}) {engine_model_labels = term.assistant.modelLabels;}
    // lib.optionalAttrs (term.assistant.hosts != {}) {
      engine_hosts = lib.mapAttrs (_: host:
        {
          inherit (host) label port models;
          tool_models = host.toolModels;
        }
        // lib.optionalAttrs (host.backend != "ollama") {inherit (host) backend;})
      term.assistant.hosts;
    }
    // lib.optionalAttrs (term.assistant.home != null) {engine_home = term.assistant.home;}
    // lib.optionalAttrs (term.assistant.instructionsFile != null) {instructions_file = term.assistant.instructionsFile;}
    // lib.optionalAttrs (term.assistant.keepDays != null) {engine_keep_days = term.assistant.keepDays;}
    // lib.optionalAttrs (term.assistant.attachBytes != null) {chat_attach_bytes = term.assistant.attachBytes;}
    // lib.optionalAttrs (term.assistant.open != []) {chat_open = term.assistant.open;}
    // lib.optionalAttrs (term.assistant.open == [] && cfg.assistant.enable) {chat_open = [(lib.getExe cfg.assistant.package) "--session" "{id}"];}
    // lib.optionalAttrs term.work.enable {
      work_bwrap = lib.getExe pkgs.bubblewrap;
      work_python = "${term.work.python}/bin/python";
    }
    // lib.optionalAttrs (term.work.models != []) {work_models = term.work.models;}
    // lib.optionalAttrs (term.work.outputDir != null) {work_output_dir = term.work.outputDir;}
    // lib.optionalAttrs (term.work.timeout != null) {work_timeout = term.work.timeout;}
    // lib.optionalAttrs (term.work.roots != []) {work_roots = term.work.roots;}
    // lib.optionalAttrs (term.indexSources != []) {index_sources = term.indexSources;}
    // lib.optionalAttrs term.tmux.enable {
      tmux_enabled = true;
      tmux_discover_agents = term.tmux.discoverAgents;
      tmux_index_enabled = term.tmux.index;
      tmux_allow_reads = term.tmux.allowReads;
    }
    // lib.optionalAttrs term.browser.enable {browser_enabled = true;}
    // lib.optionalAttrs (term.browser.endpointFile != null) {browser_endpoint_file = term.browser.endpointFile;}
    // lib.optionalAttrs (term.browser.endpoint != null) {browser_endpoint = term.browser.endpoint;}
    // lib.optionalAttrs term.browser.localAddresses {browser_local_addresses = true;}
    // lib.optionalAttrs (term.pauseFile != null) {pause_file = term.pauseFile;}
    // lib.optionalAttrs term.voice.enable {voice_enabled = true;}
    // lib.optionalAttrs (term.voice.record != []) {voice_record = term.voice.record;}
    // lib.optionalAttrs (term.voice.transcribe != []) {voice_transcribe = term.voice.transcribe;}
    // lib.optionalAttrs (term.voice.model != null) {voice_model = toString term.voice.model;}
    // lib.optionalAttrs (term.voice.device != null) {voice_device = term.voice.device;}
    // lib.optionalAttrs (term.voice.driver != null) {voice_driver = term.voice.driver;}
    // lib.optionalAttrs (term.voice.maxSeconds != null) {voice_max_seconds = term.voice.maxSeconds;}
    // lib.optionalAttrs (term.voice.timeout != null) {voice_timeout = term.voice.timeout;}
    // lib.optionalAttrs (term.voice.action != null) {voice_then = term.voice.action;}
    // lib.optionalAttrs (term.voice.type != []) {voice_type = term.voice.type;}
    // lib.optionalAttrs (term.voice.typeSpace != null) {voice_type_space = term.voice.typeSpace;}
    // lib.optionalAttrs (term.voice.stopOnPause != null) {voice_stop_on_pause = term.voice.stopOnPause;}
    // lib.optionalAttrs term.agent.enable {
      agent_enabled = true;
      agent_base_model = term.agent.baseModel;
      agent_context = term.agent.contextLength;
      agent_allow = term.agent.allow;
    };
in {
  # The project was renamed. No alias: a configuration that still sets the old namespace fails with this message.
  imports = [
    ./ollama.nix
    (lib.mkRemovedOptionModule ["programs" "walker-intelligence"]
      "The project is now Workstation Intelligence: set programs.workstation-intelligence instead (same options), and rename the flake input to workstation-intelligence.")
  ];
  options.programs.workstation-intelligence = {
    enable = lib.mkEnableOption "Walker notification digests";
    palette = lib.mkOption {
      type = lib.types.attrsOf colorType;
      default =
        lib.optionalAttrs (builtins.isAttrs desktopColors)
        (lib.filterAttrs (name: value: base16 name && colorType.check value) desktopColors);
      defaultText = lib.literalExpression "config._module.args.c or {}";
      apply = lib.filterAttrs (name: _: base16 name);
      example = {
        base00 = "#2e3440";
        base05 = "#e5e9f0";
        base0C = "#88c0d0";
      };
      description = ''
        Base16 colors for the assistant window and Ask panel, from `base00` through `base0F`.
        Set `{}` to use the built-in colors even when the desktop supplies a palette.
      '';
    };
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
    # The assistant window (`wi-assistant`): the conversations of `wi chat`, see docs/ASSISTANT.md. With the terminal
    # enabled, `wi chat` opens this very binary unless `terminal.assistant.open` says otherwise.
    assistant = {
      enable = lib.mkEnableOption "the assistant window";
      package = lib.mkOption {
        type = lib.types.package;
        default = pkgs.callPackage ./assistant.nix {};
        defaultText = lib.literalExpression "pkgs.callPackage ./assistant.nix {}";
        description = "The wi-assistant package.";
      };
      preload = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Start the assistant window hidden at login (`wi-assistant --hidden`, with the engine), so even the first press shows it at once. It costs an idle window process and a running engine from login.";
      };
    };
    ask = {
      enable = lib.mkEnableOption "the desktop Ask panel";
      package = lib.mkOption {
        type = lib.types.package;
        default = pkgs.callPackage ./panel.nix {};
        defaultText = lib.literalExpression "pkgs.callPackage ./panel.nix {}";
        description = "The wi-ask package.";
      };
      imageEntry = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Show “Make an image” (the Ask panel's Image mode) in the Intelligence menu. Turn it off when images are asked for in the assistant.";
      };
    };
    # Asking from the launcher. Walker and Elephant are configured by the user, so these options only write the wi
    # settings (and install the answer menu for the routes that use one). In the user's own Elephant and Walker configuration:
    #   elephant/websearch.toml (Elephant appends the shell-quoted, URL-escaped value to the command itself)
    #     command = "<ask.launcher.command>"
    #     always_show_default = true
    #     engines_as_actions = false
    #     [[entries]]                      # first, so a web-search prefix still searches the web on Enter
    #     name = "Search the web"
    #     url = "https://www.google.com/search?q=%TERM%"
    #     [[entries]]                      # the row shown under every search; "?" goes straight to it
    #     name = "Ask or search"
    #     default = true
    #     prefix = "?"
    #     url = "wi-ask:%TERM%"
    #   walker config.toml: add "websearch" to the default providers. That is all for the default route. With
    #   route = "auto" or "menu" the answer menu also needs Return bound under [providers.actions]:
    #     "menus:answer" = [
    #       { action = "copy", label = "copy", bind = "Return", after = "Close" },
    #       { action = "run", label = "run", bind = "Return", after = "Close" },
    #       { action = "agent", label = "agent", bind = "Return", after = "Close" },
    #       { action = "command", label = "command", bind = "Return", after = "Close" },
    #       { action = "web", label = "web", bind = "Return", after = "Close" },
    #       { action = "session", label = "open", bind = "Return", after = "Close" },
    #     ]
    ask.launcher = {
      enable = lib.mkEnableOption "asking from the Walker launcher (needs terminal.enable)";
      command = lib.mkOption {
        type = lib.types.str;
        readOnly = true;
        default = "${lib.getExe term.package} launcher ask";
        defaultText = lib.literalExpression ''"''${lib.getExe terminal.package} launcher ask"'';
        description = "The program for Elephant's websearch `command`. Elephant appends the quoted value itself.";
      };
      terminal = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = ["alacritty"];
        description = "Terminal started for a suggested command. The command arrives on its prompt, unrun, through WI_PREFILL.";
      };
      open = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = ["walker" "-m" "menus:answer"];
        description = "Program and arguments that open the answer menu.";
      };
      memoryCommand = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [];
        example = ["recall" "find"];
        description = ''
          Program and arguments that print related items from your own memory search as a JSON list of
          {kind, title, text, score}. The question is passed as one final argument after `--`. Matches appear in
          the answer menu beside the answer. Empty: no memory rows.
        '';
      };
      memoryMinimum = lib.mkOption {
        type = lib.types.float;
        default = 0.4;
        description = ''
          Similarity below which a memory match is dropped, so unrelated questions show none. With
          EmbeddingGemma, related questions scored 0.41 to 0.67 for their best three matches and unrelated
          ones 0.09 to 0.30.
        '';
      };
      changedCommand = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [];
        example = ["pkill" "-RTMIN+8" "waybar"];
        description = ''
          Program and arguments started, detached, whenever the list of recent asks changes, so the bar can refresh.
          No ask text is passed to it. Empty: nothing is started.
        '';
      };
      webSearch = lib.mkOption {
        type = lib.types.strMatching "https://[^[:space:]]*%s[^[:space:]]*";
        default = "https://www.google.com/search?q=%s";
        description = "Web search address, with %s for the question. Used only when the user selects Search the web.";
      };
      route = lib.mkOption {
        type = lib.types.nullOr (lib.types.enum ["chat" "auto" "menu"]);
        default = null;
        description = ''
          With `chat` (the default), the assistant handles local window arrangements as unattended errands.
          Other questions open a conversation in the assistant window (`assistant.enable`). Both `auto` and
          `menu` use the legacy answer menu. For requests without a quick answer, `auto` recommends the shell
          agent or a separate OpenCode session. You choose whether to send the question.
        '';
      };
    };
    terminal = {
      enable = lib.mkEnableOption "the headless wi command. Independent of the Walker menus";
      modelInstallers = lib.mkOption {
        default = {};
        description = "Optional SSH installers keyed by registered server ID. Only matching local ports are eligible.";
        type = lib.types.attrsOf (lib.types.submodule {
          options = {
            sshHost = lib.mkOption {
              type = lib.types.strMatching "[A-Za-z0-9][A-Za-z0-9_.-]{0,127}";
              description = "Trusted SSH alias for wi models receive-hf on this server.";
            };
            port = lib.mkOption {
              type = lib.types.ints.between 1024 65535;
              description = "Local forwarded inference port of this registered server.";
            };
          };
        });
      };
      modelReceiver = lib.mkOption {
        default = null;
        description = "Opt in to wi models receive-hf over SSH. Requires a local terminal.modelCache.hfRoot.";
        type = lib.types.nullOr (lib.types.submodule {
          options = {
            library = lib.mkOption {
              type = lib.types.str;
              description = "Absolute path of an existing model folder on this server.";
            };
            repositories = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              description = "Exact Hugging Face owner/repository pairs accepted by this server.";
            };
            sha256 = lib.mkOption {
              type = lib.types.nullOr (lib.types.listOf (lib.types.strMatching "[a-f0-9]{64}"));
              default = null;
              description = "Optionally restrict approved repositories to these exact file digests. An empty list denies all.";
            };
            allowUpstream = lib.mkEnableOption "user-approved public downloads on a cache miss";
            importGguf = lib.mkEnableOption "explicit GGUF imports into the server's local Ollama";
            maxBytes = lib.mkOption {
              type = lib.types.ints.positive;
              default = 34359738368;
              description = "Maximum bytes per received model file.";
            };
          };
        });
      };
      modelCache = lib.mkOption {
        default = null;
        description = "Optional sources for explicit model listings and pulls. No background downloads.";
        type = lib.types.nullOr (lib.types.submodule {
          options = {
            registry = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Trusted private Ollama registry IPv4 address and port.";
            };
            ollamaHost = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Verified SSH alias for listing the registry host's Ollama tags on loopback port 11434.";
            };
            hfHost = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Verified SSH host alias for the Hugging Face cache. Leave empty for a local cache.";
            };
            hfRoot = lib.mkOption {
              type = lib.types.str;
              default = "";
              description = "Absolute Hugging Face hub cache directory on the cache machine.";
            };
          };
        });
      };
      package = lib.mkOption {
        type = lib.types.package;
        default = pkgs.callPackage ./wi.nix {};
        defaultText = lib.literalExpression "pkgs.callPackage ./wi.nix {}";
        description = "The wi package.";
      };
      enabledQueries = lib.mkOption {
        type = lib.types.listOf (lib.types.strMatching "!?[a-z0-9.*-]+");
        default = [];
        example = ["docker.*" "system.*" "git.changes"];
        description = ''
          Read-only queries a question may run without asking, by name or pattern.
          Prefix a pattern with `!` to exclude matches, for example `["docker.*" "!docker.memory"]`. Last match wins.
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
      image = {
        backend = lib.mkOption {
          type = lib.types.nullOr (lib.types.enum ["runner" "comfyui"]);
          default = null;
          description = "What makes images: `runner`, a program started for each picture, or `comfyui`, a server. Unset: the runner when `runner` is set, else ComfyUI.";
        };
        runner = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = lib.literalExpression ''"''${pkgs.stable-diffusion-cpp-vulkan}/bin/sd-cli"'';
          description = "Absolute path of stable-diffusion.cpp's `sd-cli`. It runs once per image, without a shell, and exits; nothing stays loaded.";
        };
        presets = lib.mkOption {
          type =
            lib.types.addCheck (lib.types.attrsOf (lib.types.listOf lib.types.str))
            (v: builtins.isAttrs v && lib.all (n: builtins.match "[a-z][a-z0-9_-]{0,31}" n != null) (builtins.attrNames v));
          default = {};
          example = lib.literalExpression ''
            {
              fast = ["-m" "/srv/models/schnell-q6_K.gguf" "--cfg-scale" "1" "--steps" "4" "--offload-to-cpu" "--diffusion-fa" "--disable-image-metadata"];
              poster = ["--diffusion-model" "/srv/models/dev-q6_K.gguf" "--steps" "20"];
            }
          '';
          description = ''
            Presets by name (lowercase letters, digits, `_` and `-`), each the fixed arguments of one way to make an
            image: model files as absolute paths, sampler and memory flags. wi adds `-p`, `-s`, `-W`, `-H` and `-o`.
            `wi image --preset NAME` picks one; `fast` is the default when there is one, else the first by name.
          '';
        };
        presetOptions = lib.mkOption {
          type = lib.types.addCheck (lib.types.attrsOf (lib.types.submodule {
            options = {
              label = lib.mkOption {
                type = lib.types.singleLineStr;
                default = "";
                example = "FLUX.1 Schnell · Fast";
                description = "Image model menu label, up to 40 characters. Leave empty to use the detected model or preset name.";
              };
              reference = lib.mkOption {
                type = lib.types.either lib.types.bool (lib.types.enum ["edit"]);
                default = true;
                description = ''
                  Whether the preset can start from a reference picture (`wi image --ref`, the assistant's image mode).
                  `true`: the picture is the one to change (`-i` and `--strength`); describe the whole new picture.
                  `"edit"`: the picture is handed to an instruction model as `-r` (FLUX.1 Kontext), with no strength.
                  `false`: asking this preset for a reference is an error that names the presets that take one.
                '';
              };
              referenceArgs = lib.mkOption {
                type = lib.types.listOf lib.types.str;
                default = [];
                example = ["--steps" "8"];
                description = "Arguments added after the preset's own only when a reference is given, so a later `--steps` wins.";
              };
              strength = lib.mkOption {
                type = lib.types.nullOr (lib.types.numbers.between 0.05 1);
                default = null;
                example = 0.8;
                description = "How far a new picture moves from its reference when none is asked for. Default 0.75.";
              };
              promptWords = lib.mkOption {
                type = lib.types.nullOr lib.types.ints.positive;
                default = null;
                description = ''
                  How many words of a description this preset's text encoder reads. Unset: all of them (FLUX with T5).
                  A longer description is still passed whole; the result says how many words were not used.
                '';
              };
            };
          })) (v: builtins.isAttrs v && lib.all (n: builtins.match "[a-z][a-z0-9_-]{0,31}" n != null) (builtins.attrNames v));
          default = {};
          example = lib.literalExpression ''
            {
              fast = {referenceArgs = ["--steps" "8"]; strength = 0.75;};
              quality.strength = 0.8;
            }
          '';
          description = "The menu label, reference picture settings and prompt length of each preset in `presets`.";
        };
        enhance = lib.mkOption {
          type = lib.types.nullOr lib.types.bool;
          default = null;
          description = ''
            Default for Enhance prompt in the assistant's Image mode. An on-device Ollama model
            adds visual detail before generation. Defaults to true. Saving image defaults in
            the app overrides this setting for new chats.
          '';
        };
        check = lib.mkOption {
          type = lib.types.nullOr lib.types.bool;
          default = null;
          description = ''
            After a picture is made directly in a conversation (`wi chat --image`, the assistant's image mode), ask the
            conversation's model once whether it shows what was asked for. Defaults to true.
          '';
        };
        fast = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          description = "The same as `presets.fast`, kept for existing configurations; `presets.fast` wins when both are set.";
        };
        quality = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          description = "The same as `presets.quality`, as for `fast`.";
        };
        timeout = lib.mkOption {
          type = lib.types.nullOr (lib.types.ints.between 10 3600);
          default = null;
          description = "Seconds one image may take before it is stopped. Defaults to 300.";
        };
        url = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "http://127.0.0.1:8188";
          description = "Local ComfyUI address for `wi image` and the Ask panel's Image mode. Defaults to port 8188 on this machine.";
        };
        startCommand = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = ["docker" "compose" "-f" "/srv/comfyui/compose.yml" "up" "-d"];
          description = "Program and arguments that start ComfyUI when an image is requested and it is not running. Run without a shell.";
        };
        stopCommand = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          description = "Program and arguments for `wi image stop`, to release the GPU.";
        };
        directory = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          description = "Where generated images are saved. Defaults to ~/Pictures/wi.";
        };
        keepQuestionModel = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = "Leave the question model loaded while an image is made. With ComfyUI this covers the fast preset only: its quality preset always unloads it.";
        };
      };
      pauseFile = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        example = "~/.local/state/intelligence-paused";
        description = ''
          A marker file the desktop's Intelligence toggle creates while paused. While it exists, wi does not use the
          local model, images or the agent, and the Walker menu leaves out Ask, Make an image and ComfyUI. A leading `~/` is expanded.
        '';
      };
      desk = {
        browser = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = ["brave"];
          description = "Command `wi desk open` starts with the address as its last argument. Empty means xdg-open.";
        };
        browserNewWindow = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = ["brave" "--new-window"];
          description = "Command used instead when `wi desk open --new-window` is given. Empty means the same as browser.";
        };
        workWorkspace = lib.mkOption {
          type = lib.types.nullOr (lib.types.strMatching "(special:)?[A-Za-z0-9_-]{1,32}");
          default = null;
          example = "assistant-work";
          description = ''
            The assistant's own workspace: every window it opens lands there without taking focus, as do
            `wi desk open --background` and `wi desk send`; `wi desk steal` brings one to you. A name, a number or a
            hidden `special:` workspace. Unset means the named workspace `assistant-work`.
          '';
        };
        foregroundErrands = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = ''
            Show approved pages in front when a launcher chat starts with a display request ("bring up", "open",
            "show me"). Turn this off to keep them on the assistant's workspace. This never grants web access.
          '';
        };
        monitors = lib.mkOption {
          type = lib.types.attrsOf lib.types.str;
          default = {};
          example = {
            Ultrawide = "AW3423DWF";
            Side = "DP-2";
          };
          description = ''
            Your names for monitors, for `wi desk --monitor` and its tables. Each value is a connector such as
            DP-2 or any part of the monitor's brand, model or description. Without an alias a monitor is
            named by its brand and model, and any part of those also selects it.
          '';
        };
      };
      handoff = {
        send = lib.mkOption {
          type = lib.types.nullOr (lib.types.enum ["auto" "prefill" "send"]);
          default = null;
          description = ''
            Whether `wi open` sends the text or leaves it queued in the session. `auto` (the default) sends only when
            OpenCode's title, summary and compaction agents are each set to the local provider, so no side call can use another model.
            A folder with its own opencode configuration is only ever queued.
          '';
        };
        agent = lib.mkOption {
          type = lib.types.nullOr (lib.types.strMatching "[A-Za-z0-9][A-Za-z0-9_-]{0,39}");
          default = null;
          description = "OpenCode agent for handed-off sessions. Defaults to build.";
        };
        directory = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          description = "Folder for a handed-off session when no project is recognised. Defaults to the home directory. A leading `~/` is expanded.";
        };
      };
      voice = {
        enable = lib.mkEnableOption "`wi voice`: hold a key, speak, release; recorded and transcribed on this machine";
        record = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = lib.literalExpression ''["''${pkgs.pipewire}/bin/pw-record" "--rate" "16000" "--channels" "1" "--format" "s16"]'';
          description = "Recorder command; the audio file path is appended and it is stopped with SIGINT. Empty means pw-record from PATH.";
        };
        transcribe = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = lib.literalExpression ''["''${pkgs.whisper-cpp-vulkan}/bin/whisper-cli" "-m" "{model}" "-f" "{file}" "-nt" "-np" "{device}"]'';
          description = ''
            Transcriber command printing plain text. `{model}` and `{file}` are replaced as whole arguments and
            `{device}` becomes `-ng` (CPU) or `-dev N`. Empty means whisper-cli from PATH with the arguments above.
          '';
        };
        model = lib.mkOption {
          type = lib.types.nullOr (lib.types.either lib.types.path lib.types.str);
          default = null;
          description = "The ggml speech model file, for example ggml-base.en.bin.";
        };
        device = lib.mkOption {
          type = lib.types.nullOr (lib.types.ints.between 0 15);
          default = null;
          description = "Graphics device index for the transcriber. Unset means the CPU. With `driver` set the only device is 0.";
        };
        driver = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "/run/opengl-driver/share/vulkan/icd.d/radeon_icd.x86_64.json";
          description = ''
            The one Vulkan driver file the transcriber may load (set as VK_DRIVER_FILES), so no other graphics card is
            opened. Without it a Vulkan build of whisper.cpp opens every card when it starts, even on the CPU.
          '';
        };
        maxSeconds = lib.mkOption {
          type = lib.types.nullOr (lib.types.ints.between 1 300);
          default = null;
          description = "A recording nobody stops is ended and discarded after this long. Defaults to 30.";
        };
        timeout = lib.mkOption {
          type = lib.types.nullOr (lib.types.ints.between 1 600);
          default = null;
          description = "Seconds the transcriber may take. Defaults to 60.";
        };
        action = lib.mkOption {
          type = lib.types.nullOr (lib.types.enum ["ask" "type" "copy" "print"]);
          default = null;
          description = ''
            What happens to the words when `wi voice start` has no `--then`: `ask` (the default) hands them to the
            launcher's ask, `type` types them into the focused window, `copy` puts them on the clipboard, `print` prints them.
          '';
        };
        type = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = lib.literalExpression ''["''${pkgs.wtype}/bin/wtype" "--"]'';
          description = ''
            Typing command for `--then type`; the words are appended as one argument, so end it with `--`.
            Empty means `wtype --` from PATH. When it fails the words are copied to the clipboard instead.
          '';
        };
        typeSpace = lib.mkOption {
          type = lib.types.nullOr lib.types.bool;
          default = null;
          description = "Whether typed words end with a space, so that consecutive dictations do not run together. Defaults to true.";
        };
        stopOnPause = lib.mkOption {
          type = lib.types.nullOr lib.types.number;
          default = null;
          example = 1.5;
          description = ''
            Seconds of quiet after speech (0.5 to 10) after which the assistant window stops a recording it started;
            the words land in its input, never sent by themselves. Unset means off. Push-to-talk keys are unaffected.
          '';
        };
      };
      agent = {
        enable = lib.mkEnableOption "`wi agent`, which answers questions that need looking around through opencode with a local model";
        baseModel = lib.mkOption {
          type = lib.types.str;
          default = term.ollama.model;
          defaultText = lib.literalExpression "config.programs.workstation-intelligence.terminal.ollama.model";
          description = "Installed Ollama model the agent is derived from. `wi agent` creates a copy with a larger context named like `qwen3.5:9b-32k`.";
        };
        contextLength = lib.mkOption {
          type = lib.types.int;
          default = 32768;
          description = "Context length of the derived model. opencode needs a large one.";
        };
        allow = lib.mkOption {
          type = lib.types.listOf (lib.types.strMatching "[A-Za-z0-9 ._/*:=-]+");
          default = ["docker ps*" "docker stats --no-stream*" "docker images*" "docker inspect*" "docker logs*" "docker port*" "nproc*" "lscpu*" "uname*" "uptime*" "free*" "df*" "du*" "ss *" "ip *" "who*" "sensors*" "nvidia-smi*" "journalctl*" "systemctl status*" "systemctl list-*" "systemctl --failed*" "systemctl is-*" "systemctl show*" "git log*" "git status*" "git diff*" "git branch" "git branch --list*" "git branch -a" "git branch -r" "git branch -v" "git branch -vv" "git branch --show-current" "ls*" "cat /proc/*" "cat /etc/os-release" "ps *" "pgrep *" "pwd" "hostname*" "date*" "findmnt*" "lsblk*" "lsusb*" "lspci*" "timedatectl*" "nixos-rebuild list-generations*" "nix-store --query*" "grep *" "head *" "tail *" "wc *" "sort *" "uniq" "uniq -c" "uniq -d" "uniq -u" "uniq -i" "cut *" "awk *" "wi projects*" "wi desk windows*" "wi desk monitors*" "wi desk workspaces*" "wi desk focus *" "wi desk move *" "wi desk go *" "wi desk open * --background*" "wi desk open --background *" "wi desk opened*" "gh pr list*" "gh pr view*" "gh pr status*" "gh pr checks*" "gh pr diff*" "gh issue list*" "gh issue view*" "gh repo view*" "gh run list*" "gh run view*"];
          description = "Shell command patterns the agent may run. Everything else is denied.";
        };
      };
      # `wi chat` and `wi engine`: the assistant's private opencode server. It uses the local model of `agent` and
      # `ollama`, and needs opencode on PATH. Each option is written to the wi config only when set.
      assistant = {
        models = lib.mkOption {
          type = lib.types.listOf (lib.types.strMatching "[A-Za-z0-9][A-Za-z0-9._/:-]{0,127}");
          default = [];
          example = ["qwen3.5:9b" "example/other-model:9b"];
          description = ''
            Models a conversation can use: names of models installed in the local Ollama (nothing is pulled for you),
            each used through a large-context copy made like the agent's. The first is the default, and the one the
            launcher and voice use; the assistant window's model menu and `wi chat --model` offer the rest. Empty means
            the agent's model alone. The engine reads the list when it starts: after a change run `wi engine stop`.
          '';
        };
        modelLabels = lib.mkOption {
          type = lib.types.attrsOf lib.types.str;
          default = {};
          example = {"qwen3.5:9b" = "Qwen 3.5";};
          description = "What the assistant window calls each model, by its name in `models`. A model without a label shows its name.";
        };
        hosts = lib.mkOption {
          type = lib.types.attrsOf (lib.types.submodule ({name, ...}: {
            options = {
              label = lib.mkOption {
                type = hostLabel;
                default = name;
                description = "Machine name shown alongside its models.";
              };
              backend = lib.mkOption {
                type = lib.types.enum ["ollama" "llama.cpp"];
                default = "ollama";
                description = "The model server reached through the forwarded port.";
              };
              port = lib.mkOption {
                type = lib.types.ints.between 1024 65535;
                description = "Dedicated port on 127.0.0.1 forwarded to this model server.";
              };
              models = lib.mkOption {
                type = lib.types.attrsOf hostLabel;
                description = "Installed Ollama tags or exact llama.cpp model aliases mapped to their menu labels. Cloud tags are excluded.";
              };
              toolModels = lib.mkOption {
                type = lib.types.listOf lib.types.str;
                default = [];
                description = "Which of this host's configured models support tool calls.";
              };
            };
          }));
          default = {};
          example = {
            home = {
              label = "Home server";
              port = 11436;
              models."gemma3:12b" = "Gemma 3 · 12B";
            };
          };
          description = ''
            Optional private hosts for the chat model picker. Set up a separate authenticated
            loopback forward for each service, such as an SSH tunnel. Multiple services can run
            on the same machine. Disable cloud inference on each server.
            New conversations default to the local model.
          '';
        };
        approval = lib.mkOption {
          type = lib.types.nullOr (lib.types.enum ["smart" "ask" "auto"]);
          default = null;
          description = ''
            What the assistant window does with a request to act until its own menu says otherwise. `smart` (the
            default) can make images and arrange existing windows or switch workspaces in the visible chat.
            `ask` shows an approval card for each request.
            `auto` adds local sandbox work and allows those actions in background conversations while the app is running.
            Web access requires a separate decision for each chat. Remote work, typing and pressing browser buttons always need approval.
            "Allow everything" is only ever chosen in the window, for one conversation.
          '';
        };
        focus = lib.mkOption {
          type = lib.types.bool;
          default = false;
          description = ''
            Focus mode: the assistant window opens full screen with the conversation list folded away (Ctrl+K and
            Ctrl+J still reach every conversation, F11 leaves and re-enters full screen), and while it listens a figure
            of light follows your voice beside the conversation. Bind `wi-assistant --toggle --listen` to one key to
            show it and start listening; see docs/ASSISTANT.md.
          '';
        };
        home = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "~/.local/share/wi/engine";
          description = ''
            Folder for the engine's own configuration, conversations and cache, kept apart from your opencode so it
            never sees its providers or logins. Default: `$XDG_DATA_HOME/wi/engine`. A leading `~/` is expanded.
          '';
        };
        instructionsFile = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "~/.config/wi/instructions.md";
          description = "Your own instructions for the assistant, read as plain text (first 4000 characters) after the built-in ones.";
        };
        keepDays = lib.mkOption {
          type = lib.types.nullOr (lib.types.ints.between 1 3650);
          default = null;
          description = "Conversations untouched for this many days are deleted when the engine starts. Default 30.";
        };
        attachBytes = lib.mkOption {
          type = lib.types.nullOr (lib.types.ints.between 1024 33554432);
          default = null;
          description = "Largest picture that may be attached to a message, in bytes. Default 4 MB.";
        };
        open = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = ["wi-assistant" "--session" "{id}"];
          description = ''
            Program and arguments that show a conversation; `{id}` becomes the conversation id as one argument, and is
            left out together with the option before it when only the app is opened. Empty means the example.
          '';
        };
      };
      # `wi work` and the assistant's work tool: a task handed to opencode inside a bubblewrap sandbox.
      work = {
        enable = lib.mkEnableOption "the sandbox program and the analysis Python for `wi work`";
        python = lib.mkOption {
          type = lib.types.package;
          default = pkgs.python3.withPackages (p: [p.numpy p.pandas p.matplotlib]);
          defaultText = lib.literalExpression "pkgs.python3.withPackages (p: [p.numpy p.pandas p.matplotlib])";
          description = "The Python a run finds first on its PATH. Nothing is installed at run time: what a task may import is decided here.";
        };
        models = lib.mkOption {
          type = lib.types.listOf (lib.types.attrsOf (lib.types.oneOf [lib.types.str lib.types.bool (lib.types.listOf lib.types.str)]));
          default = [];
          example = [
            {
              name = "ollama-local/qwen3.5:9b";
              label = "Local";
            }
            {
              name = "example/big-model";
              label = "Example cloud";
              remote = true;
              hosts = ["api.example.org"];
            }
          ];
          description = ''
            Models a task can run on, as `provider/model` with a label; the first is the default. Empty means the local
            model alone. A local model is named as installed in Ollama. Any other provider is remote whatever `remote`
            says: it must be one your own opencode offers (`opencode models`) and every run on it needs your click.
            `hosts` on a remote model lists the only names its run may reach (port 443; `*.example.org` for what is
            under a name). Without it a remote run shares this computer's whole network, and the confirmation says so.
          '';
        };
        outputDir = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "~/Documents/wi-work";
          description = "Where each run gets its own folder for results. Default `~/Documents/wi-work`.";
        };
        timeout = lib.mkOption {
          type = lib.types.nullOr (lib.types.ints.between 10 3600);
          default = null;
          description = "Seconds a run may take before it is stopped. Default 600.";
        };
        roots = lib.mkOption {
          type = lib.types.listOf lib.types.str;
          default = [];
          example = ["~/Documents" "~/Code"];
          description = ''
            Folders whose files and subfolders may be handed to a run. Empty means the home folder. Hidden parts and
            the fixed private places (keys, logins, browser profiles, program state) are refused either way.
          '';
        };
      };
      indexSources = lib.mkOption {
        type = lib.types.listOf (lib.types.enum ["clipboard" "terminal"]);
        default = [];
        description = ''
          External desktop collectors that honor WI's live indexing opt-outs.
          Only declare sources enabled on this host. WI adds its own tmux watcher automatically.
        '';
      };
      tmux = {
        enable = lib.mkEnableOption ''
          local tmux access. Connecting a chat to a session lets it run commands
          in new tmux windows as your user until you disconnect. The index lives in the runtime
          directory and is cleared on pause or service stop
        '';
        allowReads = lib.mkEnableOption "automatic pane listing, reading and search for interactive chats with tool access";
        discoverAgents = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = ''
            Show coding agents started manually in local tmux panes in Activity.
            Discovery uses process metadata independently of pane indexing.
            Disable to show only agents launched through WI.
          '';
        };
        index = lib.mkOption {
          type = lib.types.bool;
          default = true;
          description = "Index recent tmux output for search. Disable to retain on-demand pane reads without background capture.";
        };
        indexService = lib.mkOption {
          type = lib.types.nullOr (lib.types.strMatching "[a-zA-Z0-9_@.:-]+[.]service");
          default = null;
          example = "desktop-memory.service";
          description = ''
            Start and stop the tmux indexer with this systemd user service.
            By default it starts with the user manager. It respects pauseFile in either case.
          '';
        };
      };
      # `wi browser-mcp`: the assistant's browser tools, in your own running browser. See docs/BROWSER.md.
      browser = {
        enable = lib.mkEnableOption ''
          the assistant's browser tools. Each chat needs permission for web access, including listing tabs.
          Typing and pressing buttons ask every time. Unattended errands have no browser tools.
          Enable remote debugging (brave://inspect/#remote-debugging) and approve the connection in the browser.
          Run `wi engine stop` after changing this
        '';
        endpointFile = lib.mkOption {
          type = lib.types.nullOr lib.types.str;
          default = null;
          example = "~/.config/chromium/DevToolsActivePort";
          description = ''
            The `DevToolsActivePort` file the browser writes in its profile folder while remote debugging is allowed
            (or that folder). Default: the Brave Flatpak's, under `~/.var/app/com.brave.Browser`. A leading `~/` is expanded.
          '';
        };
        endpoint = lib.mkOption {
          type = lib.types.nullOr (lib.types.strMatching "(ws|http)://(127[.][0-9.]+|[[]::1[]]):[0-9]+(/.*)?");
          default = null;
          example = "http://127.0.0.1:9333";
          description = ''
            Instead of the file: the address of a browser started with `--remote-debugging-port`. Only an address of
            this computer (127.x or ::1) is ever used. Such a port lets every local program drive that browser unasked.
          '';
        };
        localAddresses = lib.mkEnableOption ''
          opening addresses of this computer and the local network (localhost, 192.168.x, *.local) with the browser
          tools. Off, a web page cannot point the assistant at your router or a local service
        '';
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
        "elephant/menus/catchup-groups.lua" = menu "catchup-groups" "Catch up" "intelligence";
        "elephant/menus/catchup-messages.lua" = menu "catchup-messages" "Catch-up messages" "catchup-groups";
      };
      systemd.user.services.workstation-intelligence = lib.mkIf (cfg.embeddingSocket != null) {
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
    (lib.mkIf cfg.ask.enable {home.packages = [cfg.ask.package];})
    (lib.mkIf cfg.assistant.enable {home.packages = [cfg.assistant.package];})
    (lib.mkIf cfg.assistant.preload {
      assertions = [
        {
          assertion = cfg.assistant.enable;
          message = "programs.workstation-intelligence.assistant.preload needs assistant.enable.";
        }
      ];
      # One window per session bus: the desktop's later `wi-assistant --toggle` is handed to this process, and closing
      # the window (or --quit) exits 0, so it is not started again until the next login.
      systemd.user.services.wi-assistant = {
        Unit = {
          Description = "Start the Workstation Intelligence assistant window hidden";
          # The window needs WAYLAND_DISPLAY, and an engine started from here runs opencode from this unit's PATH and
          # copies its environment into the tool server. After= only orders it: the compositor must export its
          # environment, PATH included, to systemd before the graphical session starts (docs/ASSISTANT.md).
          PartOf = ["graphical-session.target"];
          After = ["graphical-session.target"];
          # A switch leaves the running window, perhaps shown with a draft, alone: the next login or press runs the new
          # package.
          X-RestartIfChanged = false;
        };
        Service = {
          # Where the compositor exported no PATH, the user manager's own lacks the per-user profiles and ~/.local/bin,
          # and the engine would not find opencode. An exported PATH still leads.
          ExecStart = "${pkgs.writeShellScript "wi-assistant-preload" ''
            PATH="$PATH:$HOME/.nix-profile/bin:/etc/profiles/per-user/$USER/bin:$HOME/.local/bin"
            exec ${cfg.assistant.package}/bin/wi-assistant --hidden
          ''}";
          Restart = "on-failure";
          RestartSec = 5;
          # The engine the window starts is shared with the keys and other clients, and SIGTERM closes the
          # window as Close does (its own recording is cancelled through wi.voice): stopping this unit kills no more.
          KillMode = "process";
        };
        Install.WantedBy = ["graphical-session.target"];
      };
    })
    (lib.mkIf ((cfg.assistant.enable || cfg.ask.enable) && cfg.palette != {}) {
      xdg.configFile."wi/theme.json".text = builtins.toJSON cfg.palette;
    })
    (lib.mkIf term.enable {
      assertions = [
        {
          assertion = builtins.length hostPorts <= 8 && lib.allUnique hostPorts && !(builtins.elem term.ollama.port hostPorts);
          message = "WI supports up to eight hosts with distinct forwarded ports, separate from the local Ollama port.";
        }
        {
          assertion = lib.all (id: !(lib.elem id ["local" "unavailable"]) && builtins.match "[a-z][a-z0-9-]{0,23}" id != null) (builtins.attrNames term.assistant.hosts);
          message = "WI host IDs must start with a lowercase letter and use lowercase letters, digits and dashes (up to 24 characters). The names local and unavailable are reserved.";
        }
        {
          assertion = lib.all validHostModels (builtins.attrValues term.assistant.hosts);
          message = "Each WI host requires distinct installed model names. Only those names can be in toolModels.";
        }
        {
          # wi ignores a value out of range, which would turn stop-on-pause off without a word.
          assertion = term.voice.stopOnPause == null || (term.voice.stopOnPause >= 0.5 && term.voice.stopOnPause <= 10);
          message = "terminal.voice.stopOnPause must be between 0.5 and 10 seconds.";
        }
      ];
      home.packages = [term.package];
      xdg.configFile."wi/config.json".text = builtins.toJSON wiConfig;
    })
    (lib.mkIf (term.enable && term.tmux.enable) {
      home.packages = lib.optional (!(config.programs.tmux.enable or false)) tmuxPackage;
      systemd.user.services.wi-tmux-index = lib.mkIf term.tmux.index (let
        owner = term.tmux.indexService;
        wi = lib.getExe term.package;
      in {
        Unit =
          {Description = "Index recent tmux output for local assistant chats";}
          // lib.optionalAttrs (owner != null) {
            BindsTo = [owner];
            After = [owner];
          };
        Service = {
          ExecStart = "${wi} tmux watch";
          ExecStopPost = "${wi} tmux clear";
          Environment = ["PATH=${lib.makeBinPath [tmuxPackage]}"];
          Restart = "on-failure";
          RestartSec = 5;
          UMask = "0077";
          Nice = 10;
        };
        Install.WantedBy =
          if owner == null
          then ["default.target"]
          else [owner];
      });
    })
    # Only the older routes read an answer in the launcher.
    (lib.mkIf (term.enable && launcher.enable && builtins.elem launcher.route ["auto" "menu"]) {
      xdg.configFile."elephant/menus/answer.lua".text =
        builtins.replaceStrings ["@program@"] [(lib.getExe term.package)] (builtins.readFile ../desktop/walker/answer.lua);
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
