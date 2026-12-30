# The desktop owns the bar's service and command bindings. Keep GTK out of the wi CLI.
{
  lib,
  stdenvNoCC,
  runtimeShell,
  python3,
  glib,
  gtk4,
  gtk4-layer-shell,
  pango,
  gdk-pixbuf,
  graphene,
  harfbuzz,
  gobject-introspection,
  xvfb,
  makeFontsConf,
  dejavu_fonts,
}: let
  python = python3.withPackages (ps: [ps.pygobject3]);
  typelibs = lib.makeSearchPathOutput "out" "lib/girepository-1.0" [
    glib
    gtk4
    pango
    gdk-pixbuf
    graphene
    harfbuzz
    gobject-introspection
    gtk4-layer-shell
  ];
in
  stdenvNoCC.mkDerivation {
    pname = "wi-bar";
    version = "0.1.0";
    src = lib.fileset.toSource {
      root = ../.;
      fileset = lib.fileset.unions [
        ../wi
        ../panel/theme.py
        ../panel/bar.py
        ../panel/bar.css
        ../panel/bar_model.py
      ];
    };
    dontConfigure = true;
    dontBuild = true;
    installPhase = ''
      runHook preInstall
      lib=$out/lib/workstation-intelligence
      mkdir -p "$lib" "$out/bin"
      cp -r wi panel "$lib/"
      # Layer shell needs to bind the Wayland registry before GTK does.
      cat > "$out/bin/wi-bar" <<EOF
      #!${runtimeShell}
      export LD_PRELOAD=${gtk4-layer-shell}/lib/libgtk4-layer-shell.so
      export GI_TYPELIB_PATH=${typelibs}
      export GSK_RENDERER=\''${GSK_RENDERER:-gl}
      export PYTHONPATH="$lib"
      exec ${python.interpreter} -BP -m panel.bar "\$@"
      EOF
      chmod +x "$out/bin/wi-bar"
      runHook postInstall
    '';
    doInstallCheck = true;
    installCheckPhase = ''
      cd "$(mktemp -d)"
      export HOME="$PWD" XDG_RUNTIME_DIR="$PWD"
      export FONTCONFIG_FILE=${makeFontsConf {fontDirectories = [dejavu_fonts];}}
      [ "$("$out/bin/wi-bar" --version)" = "wi-bar 0.1.0" ]
      mkfifo display
      ${xvfb}/bin/Xvfb -displayfd 1 -screen 0 1280x720x24 -nolisten tcp >display &
      server=$!
      trap 'kill "$server"' EXIT
      read -r -t 10 number <display
      export DISPLAY=":$number" GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none
      export GI_TYPELIB_PATH=${typelibs} PYTHONPATH="$out/lib/workstation-intelligence"
      G_DEBUG=fatal-criticals timeout 20 ${python.interpreter} -BP ${../tests/tools/bar_ui.py}
    '';
    meta = {
      description = "Floating task bar for Workstation Intelligence on Wayland";
      license = lib.licenses.mit;
      platforms = lib.platforms.linux;
      mainProgram = "wi-bar";
    };
  }
