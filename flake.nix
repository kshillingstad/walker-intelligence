{
  description = "Local notification digests in Walker and Elephant, and the wi terminal assistant";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
  outputs = {
    self,
    nixpkgs,
  }: let
    each = nixpkgs.lib.genAttrs ["x86_64-linux" "aarch64-linux"];
  in {
    packages = each (system: {
      default = nixpkgs.legacyPackages.${system}.callPackage ./package.nix {};
      wi = nixpkgs.legacyPackages.${system}.callPackage ./wi.nix {};
    });
    homeManagerModules.default = import ./module.nix;
    checks = each (system: let
      pkgs = nixpkgs.legacyPackages.${system};
      inherit (nixpkgs) lib;
      wi = self.packages.${system}.wi;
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
          programs.zsh.initContent = lib.mkOption {
            type = lib.types.lines;
            default = "";
          };
        };
      };
      evaluate = settings:
        (lib.evalModules {
          modules = [./module.nix stub {_module.args.pkgs = pkgs;} {programs.walker-intelligence = settings;}];
        }).config;
      notifications = evaluate {enable = true;};
      terminal = evaluate {
        terminal = {
          enable = true;
          enabledQueries = ["docker.*"];
          zsh.enable = true;
          zsh.missingCommand = true;
        };
      };
    in {
      inherit (self.packages.${system}) default wi;
      tests =
        pkgs.runCommand "intelligence-tests" {
          nativeBuildInputs = [pkgs.python3 pkgs.zsh pkgs.git];
        } ''
          cp -r ${./.} src && chmod -R u+w src && cd src
          export HOME=$TMPDIR/home && mkdir -p "$HOME"
          python3 -B -m unittest -v
          touch "$out"
        '';
      # The installed binary, outside the checkout, with no display, session bus or runtime directory.
      installed =
        pkgs.runCommand "wi-installed" {
          nativeBuildInputs = [pkgs.jq pkgs.zsh];
        } ''
          cd "$(mktemp -d)"
          env -i PATH="$PATH" HOME="$TMPDIR/home" bash ${./tests/installed.sh} ${wi}/bin/wi ${./fixtures}
          touch "$out"
        '';
      # The notification-only module is unchanged, and the terminal options stand alone.
      module =
        assert notifications.xdg.configFile ? "elephant/menus/intelligence.lua";
        assert !(notifications.xdg.configFile ? "wi/config.json");
        assert builtins.length notifications.home.packages == 1;
        assert notifications.programs.zsh.initContent == "";
        assert !(terminal.xdg.configFile ? "elephant/menus/intelligence.lua");
        assert builtins.fromJSON terminal.xdg.configFile."wi/config.json".text == {enabled = ["docker.*"];};
        assert terminal.home.packages == [wi] || builtins.length terminal.home.packages == 1;
        assert lib.hasInfix "WI_MISSING_COMMAND=1" terminal.programs.zsh.initContent;
        assert lib.hasInfix "WI_LEADER='??'" terminal.programs.zsh.initContent;
          pkgs.runCommand "module-check" {} ''touch "$out"'';
    });
  };
}
