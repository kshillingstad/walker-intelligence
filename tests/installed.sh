#!/usr/bin/env bash
# Release gate for the installed wi binary. Usage: tests/installed.sh /path/to/wi tests/fixtures
# Run it from an empty directory. It needs jq. Nothing here may touch a display, bus, model or network.
set -euo pipefail
wi=$1 fixtures=$2
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR PYTHONPATH XDG_CONFIG_HOME XDG_STATE_HOME
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export HOME=$work/home NO_COLOR=1
mkdir -p "$HOME" "$work/bin"
count=0
ok() { count=$((count + 1)); }
die() { echo "FAIL: $*" >&2; exit 1; }
status() { set +e; "$@" >"$work/out" 2>"$work/err"; code=$?; set -e; }
expect() { [ "$code" = "$1" ] || die "expected exit $1, got $code: ${*:2}: $(cat "$work/err")"; ok; }
pristine() { [ -z "$(ls -A "$HOME")" ] || die "$1 wrote to HOME: $(ls -A "$HOME")"; ok; }

# Entry points (#2)
status "$wi" --help;            expect 0 help;      grep -q "wi query" "$work/out" || die "help text"
status "$wi" --version;         expect 0 version;   grep -Eq '^wi [0-9]+\.[0-9]+\.[0-9]+$' "$work/out" || die "version"
status "$wi" frobnicate;        expect 2 unknown command
status "$wi" status --bogus;    expect 2 invalid option
status "$wi" status;            expect 0 status;    grep -q "Desktop       not available" "$work/out" || die "status text"
status "$wi" status --json;     expect 0 status json
jq -e '.version == 1 and .operation == "status" and .error == null
       and .result.desktop.state == "not_available" and .result.embedding.state == "not_configured"
       and .result.generation.state == "not_configured" and .result.runtime.follow_ups == false
       and (.result | has("source_index")) and (.result.queries.total > 5)' "$work/out" >/dev/null || die "status fields"; ok
[ ! -s "$work/err" ] || die "status wrote diagnostics: $(cat "$work/err")"; ok
status "$wi" queries --json;    expect 0 queries
jq -e '[.result.queries[] | select(.permission != "read")] == [] and ([.result.queries[] | select(.enabled)] == [])' \
  "$work/out" >/dev/null || die "catalog is not read-only and off by default"; ok
pristine "status and catalog"

# Questions (#53, #54): off by default, then a fixture Docker client
status "$wi" query "show me all the ports in use by docker containers"; expect 3 not enabled
printf '#!/bin/sh\necho "$@" >> %s/docker.calls\ncat %s/docker/ports_mixed.txt\n' "$work" "$fixtures" > "$work/bin/docker"
chmod +x "$work/bin/docker"
export PATH="$work/bin:$PATH" WI_ENABLE='docker.*'
status "$wi" query "show me all the ports in use by docker containers"; expect 0 docker ports
head -1 "$work/out" | grep -q '^Docker · local · 9 published bindings$' || die "docker heading: $(head -1 "$work/out")"; ok
grep -q $'\x1b' "$work/out" && die "colour without a terminal"; ok
status "$wi" query --json "which container publishes port 8080"; expect 0 docker json
jq -e '.operation == "docker.ports" and (.result.rows | length) == 2 and .meta.method == "rules"' "$work/out" >/dev/null || die "docker rows"; ok
printf '%s' 'show me docker ports; touch pwned $(touch pwned) `touch pwned` > pwned *' | "$wi" query - >/dev/null 2>&1 || true
[ ! -e pwned ] && [ ! -e "$HOME/pwned" ] || die "question text was executed"; ok
status "$wi" query "stop all docker containers";  expect 2 state change refused
status "$wi" query "compose a sonnet";            expect 1 no match
status "$wi" query "only show localhost";         expect 1 follow-up without a runtime directory
before=$(wc -l < "$work/docker.calls")
export XDG_RUNTIME_DIR=$work/run WI_SESSION=gate; mkdir -m 700 "$XDG_RUNTIME_DIR"
status "$wi" query "show me all docker ports";    expect 0 snapshot
status "$wi" query "only show localhost";         expect 0 follow-up filter
grep -q "2 of 9 published bindings" "$work/out" || die "filter heading"; ok
status "$wi" query "export that as json";         expect 0 follow-up json
jq -e '(.result.rows | length) == 2' "$work/out" >/dev/null || die "filtered json"; ok
[ "$(wc -l < "$work/docker.calls")" = $((before + 1)) ] || die "follow-ups called docker again"; ok
[ "$(stat -c %a "$XDG_RUNTIME_DIR"/wi/*.json)" = 600 ] || die "snapshot permissions"; ok
unset XDG_RUNTIME_DIR WI_SESSION WI_ENABLE
pristine "queries"

# Piped logs (#3)
printf "error: undefined variable 'theme'\n       at /etc/example/ui.nix:12:5:\nbuilding...\nerror: builder for '/nix/store/00000000000000000000000000000000-x.drv' failed with exit code 1\n" > "$work/build.log"
status "$wi" explain --json "$work/build.log";    expect 0 explain file
jq -e '.operation == "explain" and .result.method == "rules" and .result.outcome == "failure"
       and .result.evidence[0].lines[0] == 1 and (.result.next_step | length) > 0' "$work/out" >/dev/null || die "explain fields: $(cat "$work/out")"; ok
"$wi" explain < "$work/build.log" > "$work/out" 2>"$work/err" || die "explain stdin"; ok
grep -q "undefined variable" "$work/out" || die "explain text"; ok
printf 'deploy failed: error: token=ghp_0123456789abcdefghijklmnopqrstuvwxyzAB rejected\n' | "$wi" explain --json > "$work/out" 2>"$work/err" || true
grep -q "ghp_0123456789" "$work/out" "$work/err" && die "secret echoed"; ok
status "$wi" explain "$work/nope.log";            expect 2 missing file
status "$wi" understand "$work/build.log";        expect 0 understand alias
: | { set +e; "$wi" explain >/dev/null 2>&1; code=$?; set -e; [ "$code" = 1 ] || die "empty input exit $code"; }; ok
head -c 4096 /dev/urandom > "$work/blob"; status "$wi" explain "$work/blob"; expect 2 binary input
status "$wi" explain --deep "$work/build.log";    expect 3 deep without a model
for name in browser_text ambiguous; do
  status "$wi" explain --json "$fixtures/logs/$name.log"; expect 1 "$name is not a failure"
  jq -e '.result.outcome == "uncertain"' "$work/out" >/dev/null || die "$name outcome"; ok
done
# Cancellation: an interrupt while waiting for input ends with 130 and no traceback
mkfifo "$work/slow"; sleep 3 > "$work/slow" &
status timeout --preserve-status -s INT 1 "$wi" explain < "$work/slow"; expect 130 interrupted
grep -q Traceback "$work/err" && die "traceback on interrupt"; ok
pristine "explain"

# Memory (#4) and missing programs (#52) read nothing that does not exist and create nothing
status "$wi" memory stats --json;                 expect 0 memory stats
jq -e '.operation == "memory.stats" and .error == null' "$work/out" >/dev/null || die "memory json"; ok
status "$wi" missing --json --no-network -- wi-no-such-program-xyz; expect 1 nothing to suggest
status "$wi" missing -- 'bad name;id';            expect 2 invalid name
pristine "memory and missing"

# Shell integration is shipped and parses
status "$wi" shell-init zsh;                      expect 0 shell-init
if command -v zsh >/dev/null; then zsh -n "$("$wi" shell-init zsh --path)" || die "wi.zsh syntax"; ok; fi

# The web page (docs/WEB.md) is packaged beside wi and refuses to run while web_enabled is off
for name in index.html app.css app.js vibes.js; do
  [ -s "$(dirname "$wi")/../lib/workstation-intelligence/web/$name" ] || die "web/$name is not packaged"; ok
done
status "$wi" web status;                          [ "$code" != 0 ] || die "wi web runs while disabled"; ok
grep -q Traceback "$work/err" && die "traceback from wi web"; ok
pristine "web"

echo "installed checks passed: $count"
