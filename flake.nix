{
  description = "A local Linux desktop assistant with GTK chat, a task bar and a command line";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
  outputs = {
    self,
    nixpkgs,
  }: let
    each = nixpkgs.lib.genAttrs ["x86_64-linux" "aarch64-linux"];
  in {
    packages = each (system:
      {
        default = nixpkgs.legacyPackages.${system}.callPackage ./nix/ambient.nix {};
        wi = nixpkgs.legacyPackages.${system}.callPackage ./nix/wi.nix {};
        wi-ask = nixpkgs.legacyPackages.${system}.callPackage ./nix/panel.nix {};
        wi-assistant = nixpkgs.legacyPackages.${system}.callPackage ./nix/assistant.nix {};
        wi-bar = nixpkgs.legacyPackages.${system}.callPackage ./nix/bar.nix {};
      }
      // nixpkgs.lib.optionalAttrs (system == "x86_64-linux") {
        # Only this optional runner needs the two redistributable CUDA libraries.
        wi-image-cuda = let
          cudaPkgs = import nixpkgs {
            inherit system;
            config.allowUnfreePredicate = nixpkgs.legacyPackages.${system}._cuda.lib.allowUnfreeCudaPredicate;
          };
        in
          cudaPkgs.callPackage ./nix/wi-image-cuda.nix {};
      });
    homeManagerModules.default = import ./nix/module.nix;
    checks = each (system: let
      pkgs = nixpkgs.legacyPackages.${system};
      inherit (nixpkgs) lib;
      wi = self.packages.${system}.wi;
      assistant = self.packages.${system}.wi-assistant;
      # Enough of Home Manager's option tree to evaluate the module without depending on it.
      stub = {
        options = {
          home.packages = lib.mkOption {
            type = lib.types.listOf lib.types.package;
            default = [];
          };
          xdg.configFile = lib.mkOption {
            type = lib.types.attrsOf lib.types.anything;
            default = {};
          };
          systemd.user.services = lib.mkOption {
            type = lib.types.attrsOf lib.types.anything;
            default = {};
          };
          assertions = lib.mkOption {
            type = lib.types.listOf lib.types.anything;
            default = [];
          };
          programs.zsh.initContent = lib.mkOption {
            type = lib.types.lines;
            default = "";
          };
        };
      };
      evaluateWith = args: settings:
        (lib.evalModules {
          modules = [./nix/module.nix stub {_module.args = args // {inherit pkgs;};} {programs.workstation-intelligence = settings;}];
        }).config;
      evaluate = evaluateWith {};
      rail =
        (lib.evalModules {
          modules = [./nix/module.nix ./examples/waybar stub {_module.args.pkgs = pkgs;}];
        }).config;
      # The desktop can share a palette without requiring a separate theme setting for each program.
      palette = {
        base00 = "#202020";
        base0D = "#9AbCdE";
      };
      desktop = evaluateWith {
        c =
          palette
          // {
            base03 = "invalid";
            base04 = 12;
            unrelated = throw "Do not evaluate unrelated module arguments";
          };
      };
      theme = evaluated: builtins.fromJSON (evaluated.xdg.configFile."wi/theme.json".text or "null");
      # The namespace before the rename: setting it must fail, and say where the options went.
      renamed =
        (lib.evalModules {
          modules = [./nix/module.nix stub {_module.args.pkgs = pkgs;} {programs.walker-intelligence.enable = true;}];
        }).config;
      failed = builtins.filter (each: !each.assertion) renamed.assertions;
      notifications = evaluate {enable = true;};
      asked = evaluate {
        enable = true;
        ask.enable = true;
      };
      launching = evaluate {
        enable = true;
        ask.launcher.enable = true;
        terminal.enable = true;
      };
      menus = evaluate {
        enable = true;
        ask.launcher = {
          enable = true;
          route = "menu";
        };
        terminal.enable = true;
      };
      studio = evaluate {
        enable = true;
        ask.enable = true;
        terminal = {
          enable = true;
          pauseFile = "~/.state/paused";
          image.startCommand = ["docker" "start" "comfyui"];
          agent.enable = true;
          ollama.model = "base:9b";
        };
      };
      chatting = evaluate {
        assistant.enable = true;
        terminal.enable = true;
        terminal.assistant.approval = "auto";
        terminal.modelCache = {
          registry = "192.168.1.20:9188";
          ollamaHost = "model-server";
          hfHost = "model-server";
          hfRoot = "/srv/models/huggingface/hub";
        };
        terminal.image.presetOptions.fast.label = "Fast draft";
        terminal.enabledQueries = ["docker.*" "!docker.memory"];
      };
      chatConfig = builtins.fromJSON (builtins.unsafeDiscardStringContext chatting.xdg.configFile."wi/config.json".text);
      working = evaluate {
        terminal.enable = true;
        terminal.work.enable = true;
        terminal.work.models = [
          {
            name = "example/big-model";
            label = "Example";
            remote = true;
          }
        ];
      };
      onDemandTmux = evaluate {
        terminal.enable = true;
        terminal.tmux = {
          enable = true;
          index = false;
          allowReads = true;
        };
      };
      onDemandConfig = builtins.fromJSON (builtins.unsafeDiscardStringContext onDemandTmux.xdg.configFile."wi/config.json".text);
      browsing = evaluate {
        terminal = {
          enable = true;
          browser.enable = true;
          browser.endpoint = "http://127.0.0.1:9333";
          browser.localAddresses = true;
          tmux.enable = true;
          tmux.discoverAgents = false;
          tmux.indexService = "desktop-memory.service";
        };
      };
      terminal = evaluate {
        terminal = {
          enable = true;
          enabledQueries = ["docker.*"];
          zsh.enable = true;
          zsh.missingCommand = true;
        };
      };
      serving = evaluate {
        terminal.enable = true;
        terminal.voice.stopOnPause = 1.5;
        web = {
          enable = true;
          port = 7761;
          open = ["brave" "--app={url}" "--start-fullscreen"];
        };
      };
      servingConfig = builtins.fromJSON (builtins.unsafeDiscardStringContext serving.xdg.configFile."wi/config.json".text);
      servingDefaults = builtins.fromJSON (builtins.unsafeDiscardStringContext (evaluate {
          terminal.enable = true;
          web.enable = true;
        }).xdg.configFile."wi/config.json".text);
      # Settings that must fail an assertion rather than be ignored by wi.
      refused = settings: builtins.any (each: !each.assertion) (evaluate settings).assertions;
    in {
      inherit (self.packages.${system}) default wi wi-ask wi-assistant wi-bar;
      # Build the example with real desktop helpers and both WI packages.
      waybar-example = pkgs.runCommand "wi-example-start-bar" {} ''
        cp ${rail.systemd.user.services.wi-bar.Service.ExecStart} "$out"
        test -x "$out"
        grep -q 'WI_BAR_EDGE=right' "$out"
      '';
      tests =
        pkgs.runCommand "intelligence-tests" {
          nativeBuildInputs = [pkgs.python3 pkgs.zsh pkgs.git pkgs.tmux];
        } ''
          cp -r ${./.} src && chmod -R u+w src && cd src
          export HOME=$TMPDIR/home && mkdir -p "$HOME"
          # The page's asset tests read web/; a checkout that left it out must fail here, not skip.
          test -f web/index.html
          python3 -B -m unittest discover -s tests -t . -v
          touch "$out"
        '';
      # Exercise the installed GTK window with a fake engine on a private display. Xvfb writes the
      # display number only when it's ready, so even a slow builder doesn't need a fixed sleep.
      assistant-ui =
        pkgs.runCommand "wi-assistant-ui" {
          nativeBuildInputs = [pkgs.xvfb assistant];
          FONTCONFIG_FILE = pkgs.makeFontsConf {fontDirectories = [pkgs.dejavu_fonts];};
        } ''
          export HOME="$TMPDIR/home" XDG_RUNTIME_DIR="$TMPDIR/runtime"
          mkdir -m 700 "$HOME" "$XDG_RUNTIME_DIR"
          mkfifo display
          Xvfb -displayfd 1 -screen 0 1280x900x24 -nolisten tcp >display &
          server=$!
          trap 'kill "$server"' EXIT
          read -r -t 10 number <display
          export DISPLAY=":$number" GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none
          export WI_ASSISTANT_SELFTEST=1 WI_ASSISTANT_SHOT="$TMPDIR/window.png"
          timeout 120 wi-assistant
          test -s "$WI_ASSISTANT_SHOT"
          GI_TYPELIB_PATH=${assistant.testEnv.typelibs} PYTHONPATH=${assistant}/lib/workstation-intelligence \
            ${assistant.testEnv.python.interpreter} -BP -m unittest discover -s ${./tests} -p test_privacy_controls.py
          GI_TYPELIB_PATH=${assistant.testEnv.typelibs} PYTHONPATH=${assistant}/lib/workstation-intelligence \
            ${assistant.testEnv.python.interpreter} -BP -m unittest discover -s ${./tests} -p test_model_settings.py
          GI_TYPELIB_PATH=${assistant.testEnv.typelibs} PYTHONPATH=${self.packages.${system}.wi-ask}/lib/workstation-intelligence \
            ${assistant.testEnv.python.interpreter} -BP -m unittest discover -s ${./tests} -p test_wi_ask_panel.py
          touch "$out"
        '';
      # The installed binary, outside the checkout, with no display, session bus or runtime directory.
      installed =
        pkgs.runCommand "wi-installed" {
          nativeBuildInputs = [pkgs.jq pkgs.zsh];
        } ''
          cd "$(mktemp -d)"
          env -i PATH="$PATH" HOME="$TMPDIR/home" bash ${./tests/installed.sh} ${wi}/bin/wi ${./tests/fixtures}
          touch "$out"
        '';
      # The notification-only module is unchanged, and the terminal options stand alone.
      module = assert notifications.assertions == [] || builtins.all (each: each.assertion) notifications.assertions;
      assert builtins.length failed == 1 && lib.hasInfix "programs.workstation-intelligence" (builtins.head failed).message;
      assert !(builtins.tryEval renamed.programs.walker-intelligence).success;
      assert notifications.xdg.configFile ? "elephant/menus/intelligence.lua";
      assert !(notifications.xdg.configFile ? "wi/config.json");
      assert builtins.length notifications.home.packages == 1;
      assert notifications.programs.zsh.initContent == "";
      assert !(terminal.xdg.configFile ? "elephant/menus/intelligence.lua");
      assert !lib.hasInfix "Ask a question" notifications.xdg.configFile."elephant/menus/intelligence.lua".text;
      assert lib.hasInfix "Ask a question" asked.xdg.configFile."elephant/menus/intelligence.lua".text;
      assert !lib.hasInfix "Ask a question" asked.xdg.configFile."elephant/menus/alert-groups.lua".text;
      assert builtins.fromJSON terminal.xdg.configFile."wi/config.json".text == {enabled = ["docker.*"];};
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? agent_enabled);
      assert !lib.hasInfix "Open ComfyUI" asked.xdg.configFile."elephant/menus/intelligence.lua".text;
      assert lib.hasInfix "Stop ComfyUI" studio.xdg.configFile."elephant/menus/intelligence.lua".text;
      assert lib.hasInfix "pausefile = \"~/.state/paused\"" studio.xdg.configFile."elephant/menus/intelligence.lua".text;
      assert (builtins.fromJSON studio.xdg.configFile."wi/config.json".text).agent_base_model == "base:9b";
      assert !(terminal.xdg.configFile ? "elephant/menus/answer.lua");
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? launcher_open);
      # By default an ask goes to the assistant: the answer menu is only installed for the routes that open it.
      assert !(launching.xdg.configFile ? "elephant/menus/answer.lua");
      assert !(builtins.fromJSON launching.xdg.configFile."wi/config.json".text ? launcher_route);
      assert (builtins.fromJSON menus.xdg.configFile."wi/config.json".text).launcher_route == "menu";
      assert lib.hasInfix "launcher rows" menus.xdg.configFile."elephant/menus/answer.lua".text;
      assert !lib.hasInfix "@program@" menus.xdg.configFile."elephant/menus/answer.lua".text;
      assert (builtins.fromJSON launching.xdg.configFile."wi/config.json".text).launcher_open == ["walker" "-m" "menus:answer"];
      assert lib.hasSuffix "launcher ask" launching.programs.workstation-intelligence.ask.launcher.command;
      assert terminal.home.packages == [wi] || builtins.length terminal.home.packages == 1;
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? chat_open);
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? assistant_approval);
      assert builtins.length chatting.home.packages == 2;
      assert chatConfig.assistant_approval == "auto";
      assert chatConfig.model_cache == {
        registry = "192.168.1.20:9188";
        ollama_host = "model-server";
        hf_host = "model-server";
        hf_root = "/srv/models/huggingface/hub";
      };
      assert chatConfig.image_runner_options.fast == {label = "Fast draft";};
      assert chatConfig.enabled == ["docker.*" "!docker.memory"];
      assert theme chatting == null;
      assert theme (desktop {terminal.enable = true;}) == null;
      assert theme (desktop {assistant.enable = true;}) == palette;
      assert theme (desktop {ask.enable = true;}) == palette;
      assert theme (evaluateWith {c.base00 = "#aaaaaa";} {assistant.enable = true;}) == {base00 = "#aaaaaa";};
      assert theme (desktop {
        assistant.enable = true;
        palette.base0C = "#123456";
      })
      == {base0C = "#123456";};
      assert theme (desktop {
        assistant.enable = true;
        palette = {};
      })
      == null;
      assert theme (evaluateWith {c = "unrelated";} {ask.enable = true;}) == null;
      assert !(builtins.tryEval (theme (desktop {
        assistant.enable = true;
        palette.base00 = "invalid";
      }))).success;
      # The browser tools are off unless asked for, and their address is one of this computer.
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? browser_enabled);
      assert (builtins.fromJSON browsing.xdg.configFile."wi/config.json".text).browser_enabled;
      assert (builtins.fromJSON browsing.xdg.configFile."wi/config.json".text).browser_endpoint == "http://127.0.0.1:9333";
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? browser_local_addresses);
      assert (builtins.fromJSON browsing.xdg.configFile."wi/config.json".text).browser_local_addresses;
      assert !(terminal.systemd.user.services ? wi-tmux-index);
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? tmux_enabled);
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? tmux_discover_agents);
      assert (builtins.fromJSON browsing.xdg.configFile."wi/config.json".text).tmux_enabled;
      assert !(builtins.fromJSON browsing.xdg.configFile."wi/config.json".text).tmux_discover_agents;
      assert browsing.systemd.user.services.wi-tmux-index.Unit.BindsTo == ["desktop-memory.service"];
      assert !(onDemandTmux.systemd.user.services ? wi-tmux-index);
      assert onDemandConfig.tmux_enabled && !onDemandConfig.tmux_index_enabled && onDemandConfig.tmux_allow_reads;
      assert onDemandConfig.tmux_discover_agents;
      # The text names a store path, which fromJSON refuses to read with its context.
      assert chatConfig.chat_open
      == ["${chatting.programs.workstation-intelligence.assistant.package}/bin/wi-assistant" "--session" "{id}"];
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? work_python);
      assert lib.hasSuffix "/bin/python" (builtins.fromJSON (builtins.unsafeDiscardStringContext working.xdg.configFile."wi/config.json".text)).work_python;
      assert lib.hasSuffix "/bin/bwrap" (builtins.fromJSON (builtins.unsafeDiscardStringContext working.xdg.configFile."wi/config.json".text)).work_bwrap;
      assert lib.hasInfix "WI_MISSING_COMMAND=1" terminal.programs.zsh.initContent;
      # The web page is off unless asked for, and then runs as a user service on the configured port.
      assert !(terminal.systemd.user.services ? wi-web);
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? web_enabled);
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? web_port);
      assert !(builtins.fromJSON terminal.xdg.configFile."wi/config.json".text ? voice_stop_on_pause);
      assert servingConfig.web_enabled && servingConfig.web_port == 7761;
      assert servingConfig.web_open == ["brave" "--app={url}" "--start-fullscreen"];
      assert servingConfig.voice_stop_on_pause == 1.5;
      assert servingDefaults.web_enabled && servingDefaults.web_port == 7760 && !(servingDefaults ? web_open);
      assert lib.hasSuffix "/bin/wi web serve" serving.systemd.user.services.wi-web.Service.ExecStart;
      assert serving.systemd.user.services.wi-web.Service.UMask == "0077";
      assert serving.systemd.user.services.wi-web.Install.WantedBy == ["graphical-session.target"];
      assert serving.systemd.user.services.wi-web.Unit.After == ["graphical-session.target"];
      assert serving.systemd.user.services.wi-web.Unit.PartOf == ["graphical-session.target"];
      # The engine and recorders it starts are shared: only the server itself is stopped with the unit.
      assert serving.systemd.user.services.wi-web.Service.KillMode == "process";
      assert serving.systemd.user.services.wi-web.Service.RestartPreventExitStatus == 3;
      assert !(builtins.any (each: !each.assertion) serving.assertions);
      assert refused {web.enable = true;};
      assert refused {
        terminal.enable = true;
        web.enable = true;
        web.port = 80;
      };
      assert refused {
        terminal.enable = true;
        terminal.voice.stopOnPause = 20;
      };
      assert refused {
        terminal.enable = true;
        terminal.voice.stopOnPause = 0.1;
      };
      assert lib.hasInfix "WI_LEADER='??'" terminal.programs.zsh.initContent;
        pkgs.runCommand "module-check" {} ''touch "$out"'';
    });
  };
}
