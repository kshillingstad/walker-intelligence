# The assistant window: conversations with the local assistant. GTK4 through PyGObject, like the Ask panel, so kept
# apart from the stdlib-only wi package. opencode, for the engine, comes from the user's PATH.
{
  lib,
  stdenvNoCC,
  runtimeShell,
  python3,
  glib,
  gtk4,
  vte-gtk4,
  pango,
  gdk-pixbuf,
  webp-pixbuf-loader,
  graphene,
  harfbuzz,
  gobject-introspection,
  grim,
  slurp,
}: let
  python = python3.withPackages (ps: [ps.pygobject3]);
  typelibs = lib.makeSearchPathOutput "out" "lib/girepository-1.0" [glib gtk4 vte-gtk4 pango gdk-pixbuf graphene harfbuzz gobject-introspection];
in
  stdenvNoCC.mkDerivation {
    pname = "wi-assistant";
    version = "0.1.0";
    passthru.testEnv = {inherit python typelibs;};
    src = lib.fileset.toSource {
      root = ../.;
      fileset = lib.fileset.unions [
        ../wi
        ../panel/theme.py
        ../panel/assistant.css
        ../panel/assistant.py
        ../panel/assistant_view.py
        ../panel/assistant_model.py
        ../panel/assistant_demo.py
        ../panel/assistant_selftest.py
        ../panel/orb.py
        ../panel/orb_shape.py
        ../panel/pictures.py
        ../panel/image_retry.py
        ../panel/image_details.py
        ../panel/image_chat.py
        ../panel/privacy_controls.py
        ../panel/model_settings.py
        ../panel/model_download.py
        ../panel/terminal_agents.py
        ../panel/agent_terminal_view.py
      ];
    };
    dontConfigure = true;
    dontBuild = true;
    installPhase = ''
      runHook preInstall
      lib=$out/lib/workstation-intelligence
      mkdir -p "$lib" "$out/bin" "$out/share/applications"
      cp -r wi panel "$lib/"
      # A standalone GTK process can lack the desktop's optional WebP loader. Keep
      # the standard image formats and add WebP for attachments in saved chats.
      cat ${gdk-pixbuf}/lib/gdk-pixbuf-2.0/*/loaders.cache \
          ${webp-pixbuf-loader}/lib/gdk-pixbuf-2.0/*/webp-loaders.cache > "$lib/loaders.cache"
      # The user's own grim and slurp win; these are for the "Screenshot region" entry where neither is installed.
      cat > "$out/bin/wi-assistant" <<EOF
      #!${runtimeShell}
      export GI_TYPELIB_PATH=${typelibs}
      export GDK_PIXBUF_MODULE_FILE="$lib/loaders.cache"
      export GSK_RENDERER=\''${GSK_RENDERER:-gl}
      export PYTHONPATH="$lib"
      export PATH="\$PATH:${lib.makeBinPath [grim slurp]}"
      exec ${python.interpreter} -BP -c 'import sys; from panel.assistant import main; sys.exit(main())' "\$@"
      EOF
      chmod +x "$out/bin/wi-assistant"
      cat > "$out/share/applications/wi-assistant.desktop" <<EOF
      [Desktop Entry]
      Type=Application
      Name=Assistant
      Comment=Conversations with the local assistant
      Exec=$out/bin/wi-assistant
      Icon=user-available-symbolic
      StartupWMClass=wi-assistant
      Categories=Utility;
      EOF
      runHook postInstall
    '';
    # The wrapper finds its installed package even when the current directory has a panel module.
    doInstallCheck = true;
    installCheckPhase = ''
      cd "$(mktemp -d)"
      export HOME="$PWD"
      touch panel.py
      [ "$($out/bin/wi-assistant --version)" = "wi-assistant 0.1.0" ]
      # The engine accepts WebP even on a host with no system-wide pixbuf plugins.
      GI_TYPELIB_PATH=${typelibs} GDK_PIXBUF_MODULE_FILE="$out/lib/workstation-intelligence/loaders.cache" \
        ${python.interpreter} -IB - <<'PY'
      import gi
      gi.require_version("Gdk", "4.0")
      gi.require_version("Vte", "3.91")
      from gi.repository import Gdk, GLib, Vte
      assert Vte.Terminal.spawn_async
      pixel = bytes.fromhex("524946461a000000574542505650384c0d0000002f00000010071011118888fe0700")
      assert Gdk.Texture.new_from_bytes(GLib.Bytes.new(pixel)).get_width() == 1
      PY
    '';
    meta = {
      description = "Desktop window for conversations with the local wi assistant";
      license = lib.licenses.mit;
      platforms = lib.platforms.linux;
      mainProgram = "wi-assistant";
    };
  }
