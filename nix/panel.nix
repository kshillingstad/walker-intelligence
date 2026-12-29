# The desktop Ask panel. GTK4 through PyGObject, so kept apart from the stdlib-only wi package.
{
  lib,
  stdenvNoCC,
  runtimeShell,
  python3,
  glib,
  gtk4,
  pango,
  gdk-pixbuf,
  graphene,
  harfbuzz,
  gobject-introspection,
}: let
  python = python3.withPackages (ps: [ps.pygobject3]);
  typelibs = lib.makeSearchPathOutput "out" "lib/girepository-1.0" [glib gtk4 pango gdk-pixbuf graphene harfbuzz gobject-introspection];
in
  stdenvNoCC.mkDerivation {
    pname = "wi-ask";
    version = "0.1.0";
    src = lib.fileset.toSource {
      root = ../.;
      fileset = lib.fileset.unions [../wi ../panel];
    };
    dontConfigure = true;
    dontBuild = true;
    installPhase = ''
      runHook preInstall
      lib=$out/lib/workstation-intelligence
      mkdir -p "$lib" "$out/bin" "$out/share/applications"
      cp -r wi panel "$lib/"
      cat > "$out/bin/wi-ask" <<EOF
      #!${runtimeShell}
      export GI_TYPELIB_PATH=${typelibs}
      export GSK_RENDERER=gl
      export PYTHONPATH="$lib"
      exec ${python.interpreter} -BP -c 'import sys; from panel.ask import main; sys.exit(main())' "\$@"
      EOF
      chmod +x "$out/bin/wi-ask"
      cat > "$out/share/applications/wi-ask.desktop" <<EOF
      [Desktop Entry]
      Type=Application
      Name=Ask
      Comment=Ask about this computer in plain words
      Exec=$out/bin/wi-ask
      Icon=dialog-question-symbolic
      StartupWMClass=org.workstation.Intelligence.Ask
      Categories=Utility;
      NoDisplay=false
      EOF
      runHook postInstall
    '';
    meta = {
      description = "Desktop panel for asking about this computer in plain words";
      license = lib.licenses.mit;
      platforms = lib.platforms.linux;
      mainProgram = "wi-ask";
    };
  }
