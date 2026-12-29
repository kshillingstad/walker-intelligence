# Import this alongside the WI Home Manager module in a Hyprland session.
{
  config,
  lib,
  pkgs,
  ...
}: let
  wi = config.programs.workstation-intelligence;
  bar = pkgs.callPackage ../../nix/bar.nix {};
  workspace =
    if wi.terminal.desk.workWorkspace == null
    then "assistant-work"
    else wi.terminal.desk.workWorkspace;
  chat = lib.getExe wi.assistant.package;

  open = pkgs.writeShellScriptBin "assistant-open" ''
    if [[ $# == 0 ]]; then exec ${chat}; fi
    [[ $# == 1 && $1 =~ ^ses[A-Za-z0-9._-]{1,80}$ ]] || exit 2
    exec ${chat} --session "$1"
  '';
  toggle = pkgs.writeShellScriptBin "assistant-toggle" ''
    exec ${chat} --toggle
  '';
  work = pkgs.writeShellScriptBin "assistant-work" ''
    set -eu
    desk=${lib.escapeShellArg workspace}
    if [[ $(hyprctl -j activeworkspace | ${lib.getExe pkgs.jq} -r .name) == "$desk" ]]; then
      exec hyprctl dispatch workspace previous
    fi
    exec hyprctl dispatch workspace "name:$desk"
  '';

  python = pkgs.python3.withPackages (ps: [ps.pygobject3]);
  typelibs = lib.makeSearchPathOutput "out" "lib/girepository-1.0" (with pkgs; [
    glib
    gtk4
    pango
    gdk-pixbuf
    graphene
    harfbuzz
    gobject-introspection
    gtk4-layer-shell
  ]);
  activity = pkgs.writeShellScript "wi-activity" ''
    export LD_PRELOAD=${pkgs.gtk4-layer-shell}/lib/libgtk4-layer-shell.so
    export GI_TYPELIB_PATH=${typelibs}
    export PYTHONPATH=${bar}/lib/workstation-intelligence
    exec ${python.interpreter} -BP ${./activity.py}
  '';
  start = pkgs.writeShellScript "start-wi-bar" ''
    export PATH=${lib.makeBinPath [open toggle work wi.terminal.package]}:$PATH
    export WI_BAR_EDGE=right WI_WORKSPACE=${lib.escapeShellArg workspace} WI_ACTIVITY=${activity}
    exec ${lib.getExe bar}
  '';
in {
  programs.workstation-intelligence = {
    assistant.enable = true;
    terminal.enable = true;
  };
  home.packages = [bar open toggle work];
  systemd.user.services.wi-bar = {
    Unit = {
      Description = "Workstation Intelligence task rail";
      PartOf = ["graphical-session.target"];
      After = ["graphical-session-pre.target"];
    };
    Service = {
      ExecStart = toString start;
      Restart = "on-failure";
      RestartSec = 3;
    };
    Install.WantedBy = ["graphical-session.target"];
  };
}
