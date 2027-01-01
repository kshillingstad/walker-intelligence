# The headless terminal CLI. Python standard library only: no GTK, D-Bus or compositor dependency.
{
  lib,
  stdenvNoCC,
  python3,
}:
stdenvNoCC.mkDerivation {
  pname = "wi";
  version = "0.2.0";
  src = lib.fileset.toSource {
    root = ../.;
    # web/ is the optional browser page (docs/WEB.md); `wi web serve` finds it beside the wi package.
    fileset = lib.fileset.unions [../wi ../web ../desktop/zsh ../desktop/walker/answer.lua];
  };
  dontConfigure = true;
  dontBuild = true;
  installPhase = ''
    runHook preInstall
    lib=$out/lib/workstation-intelligence
    mkdir -p "$lib" "$out/bin" "$out/share/wi"
    cp -r wi web desktop "$lib/"
    ${python3.interpreter} -m compileall -q --invalidation-mode unchecked-hash "$lib"
    ln -s "$lib/desktop/zsh/wi.zsh" "$out/share/wi/wi.zsh"
    # Isolated mode ignores PYTHONPATH, the user site directory and the working directory.
    cat > "$out/bin/wi" <<EOF
    #!${python3.interpreter} -IB
    import sys
    sys.path.insert(0, "$lib")
    from wi.cli import main
    sys.exit(main())
    EOF
    chmod +x "$out/bin/wi"
    runHook postInstall
  '';
  meta = {
    description = "Local terminal intelligence: read-only queries, log explanations and shell integration";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "wi";
  };
}
