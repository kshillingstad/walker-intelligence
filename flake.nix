{
  description = "Local notification digests in Walker and Elephant";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
  outputs = {
    self,
    nixpkgs,
  }: let
    each = nixpkgs.lib.genAttrs ["x86_64-linux" "aarch64-linux"];
  in {
    packages = each (system: {
      default = nixpkgs.legacyPackages.${system}.callPackage ./package.nix {};
    });
    homeManagerModules.default = import ./module.nix;
    checks = each (system: let
      pkgs = nixpkgs.legacyPackages.${system};
    in {
      inherit (self.packages.${system}) default;
      tests = pkgs.runCommand "intelligence-tests" {nativeBuildInputs = [pkgs.python3];} ''
        cd ${./.}
        python3 -B -m unittest -v
        touch "$out"
      '';
    });
  };
}
