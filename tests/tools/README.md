# Developer tools

Run these commands from the checkout root. The regular test suite uses fixtures
and temporary directories. It never runs the live assistant flows.

```sh
python3 -B -m unittest discover -s tests -t .
python3 -B -m unittest tests.test_assistant_flows
```

## WI bar

`nix build .#wi-bar` checks the installed controls on a private Xvfb display
with sample tasks, simulated clicks, process updates and several display
widths. The test does not access a live compositor. To save its sample
renders, run `PYTHONPATH=. python3 -B tests/tools/bar_ui.py /tmp` with GTK 4,
GTK4 Layer Shell and PyGObject available on a test display.

## Live assistant conversations

`assistant_flows.py` creates **real conversations** on an already running local
engine. Close the assistant window before a run so another client cannot answer
permissions first. Use a test profile with browser and tmux tools disabled.
The runner checks both settings because page reads, navigation and terminal
reads can run without asking. System queries and other enabled read tools can still
access real local data.

List cases offline, then run one on a machine set up for the assistant.

```sh
python3 -B tests/tools/assistant_flows.py . --list
wi engine start
python3 -B tests/tools/assistant_flows.py . only=GPU
python3 -B tests/tools/assistant_flows.py . 'only=containers and ports' --verbose
```

The first argument selects the checkout. `only=TEXT` matches a case-sensitive
substring of the title. With no selection the script runs the suite except
the clipboard case, which requires `only=memory`. Use `--model NAME` to select
a configured local model. The default output shows the prompts, tool names and
status, and timings. `--verbose` includes excerpts of arguments, results and
answers that may contain private data. The full conversations remain in the app.

The runner denies permission requests by default. Image prompts therefore
exercise refusal unless you opt into generation. This command allows up to
one `wi_image` call per turn in an image case, using the local runner backend.

```sh
python3 -B tests/tools/assistant_flows.py . 'only=image then edit' --allow-images
```

A turn that times out, fails to reach the engine or ends in an assistant error
stops the run with a nonzero exit status. A successful exit means the selected
flows completed. Review answer quality separately.

### Removing test conversations

```sh
python3 -B tests/tools/assistant_flows.py . cleanup
```

This deletes completed test conversations recorded in
`~/.cache/wi-test-conversations` on the running engine. It skips active or
renamed chats, keeps failed IDs for retry, and never searches history by
title. It leaves original generated pictures in your configured image folder.
The live runner never starts or stops the engine itself.

## CLI timings

```sh
python3 -B tests/tools/bench.py "$(command -v wi)" 40
```

Use the installed executable or supply its absolute path. The optional run count
defaults to 40 and must be at least 2. Every measurement starts a new process
with a temporary home and a Docker fixture. The JSON reports first-run latency,
warm median and p95 latency, peak RSS and exit status. The 8 MiB log test uses
fewer repetitions.

## Intent matching

```sh
python3 -B tests/tools/intent_eval.py
python3 -B tests/tools/intent_eval.py /path/to/embedding.sock
```

The first command scores the rules against
[`paraphrases.json`](../fixtures/intent/paraphrases.json) without a model.
An optional local embedding socket adds a comparison across thresholds and
margins. Check false positives as well as the count of correct matches.
