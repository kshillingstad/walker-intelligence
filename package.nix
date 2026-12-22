{
  lib,
  writeShellApplication,
  python3,
  glib,
  wl-clipboard,
}: let
  python = python3.withPackages (ps: [ps.pygobject3]);
  src = builtins.path {
    path = ./.;
    name = "intelligence-src";
    filter = path: _: builtins.elem (baseNameOf path) ["intelligence.py" "rank.py"];
  };
in
  writeShellApplication {
    name = "walker-intelligence";
    runtimeInputs = [wl-clipboard];
    text = ''
      export GI_TYPELIB_PATH=${glib}/lib/girepository-1.0
      exec ${python}/bin/python3 ${src}/intelligence.py "$@"
    '';
    meta = {
      description = "Group Mako alerts and preview their summaries in Walker";
      license = lib.licenses.mit;
      platforms = lib.platforms.linux;
    };
  }
