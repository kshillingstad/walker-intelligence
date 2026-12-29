{
  lib,
  writeShellApplication,
  python3,
  glib,
  wl-clipboard,
}: let
  python = python3.withPackages (ps: [ps.pygobject3]);
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.fileFilter (file: file.hasExt "py") ../ambient;
  };
in
  writeShellApplication {
    name = "workstation-intelligence";
    runtimeInputs = [wl-clipboard];
    text = ''
      export GI_TYPELIB_PATH=${glib}/lib/girepository-1.0
      # -P keeps the working directory off the module path; the source root is added instead.
      exec ${python}/bin/python3 -P -c 'import runpy, sys; sys.path.insert(0, "${src}"); runpy.run_module("ambient", run_name="__main__", alter_sys=True)' "$@"
    '';
    meta = {
      description = "Group Mako alerts and preview their summaries in Walker";
      license = lib.licenses.mit;
      platforms = lib.platforms.linux;
    };
  }
