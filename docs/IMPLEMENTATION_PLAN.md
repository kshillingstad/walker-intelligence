# Walker Intelligence implementation plan

[Roadmap and progress](https://github.com/kshillingstad/walker-intelligence/issues/1) · [Milestones](https://github.com/kshillingstad/walker-intelligence/milestones) · [Experiments](EXPERIMENTS.md) · [Current installation](../README.md)

**A developer connected over SSH should be able to pipe in a failing build and get the relevant diagnostic, a source location and one useful next check.** The command works offline, with no display, history database or generative model.

The same person can later pin a checkout, investigate a recurring failure and hand off a reviewed account of what happened. Each step should work with the smallest amount of data and compute that makes it useful.

The issue tracker owns status, prerequisites and acceptance criteria. This document records the proposed behavior, technical decisions and release tests. Commands beginning with `wi` are design examples for upcoming releases.

## What exists today

| Surface | Available today | What still needs to ship |
| --- | --- | --- |
| Default Nix package | `walker-intelligence`, the Mako digest, Walker menus and optional ranking | Installable headless CLI and a check that runs it outside the checkout |
| Python modules | [Text analysis](../core/understand.py), [screenshot policy](../sources/clipboard.py), [session limits](../core/memory.py), [window checks](../actions/hyprland.py) and [fixed flows](../interfaces/walker.py) | Shared result types, source registry, storage lifecycle and project identity |
| Desktop integration | A downstream adapter connects capture shortcuts, OCR, search, memory management and a user service | Portable, opt-in Home Manager features with no host assumptions |
| Reasoning | The [GTK review](../interfaces/review.py) can request a structured answer from [local Ollama](../providers/ollama.py) | Reviewed evidence bundles, destination verification, resource coordination, cancellation and CLI parity |

Preserve the default notification installation. Keep existing menu names, command arguments, Home Manager options, ranking socket and raw-message access stable. Hardware choices, endpoint assignments, secrets and deployment timing stay in the consuming configuration.

## Delivery order

| Milestone | Demonstration | Tickets |
| --- | --- | --- |
| 1. Understand over SSH | Read a failed build in a clean shell and inspect memory usage | [CLI](https://github.com/kshillingstad/walker-intelligence/issues/2) · [Log analysis](https://github.com/kshillingstad/walker-intelligence/issues/3) · [Storage](https://github.com/kshillingstad/walker-intelligence/issues/4) · [Release fixtures](https://github.com/kshillingstad/walker-intelligence/issues/5) |
| 2. Ask pinned sources | Find a setting, edit it, refresh and show the new line | [Registry](https://github.com/kshillingstad/walker-intelligence/issues/6) · [Git](https://github.com/kshillingstad/walker-intelligence/issues/7) · [Documents](https://github.com/kshillingstad/walker-intelligence/issues/8) · [Ask](https://github.com/kshillingstad/walker-intelligence/issues/9) · [Ranking](https://github.com/kshillingstad/walker-intelligence/issues/10) · [Saves](https://github.com/kshillingstad/walker-intelligence/issues/11) |
| 3. Think deeper locally | Review the input, get a local answer and verify resource release | [Provider identity](https://github.com/kshillingstad/walker-intelligence/issues/12) · [GPU usage](https://github.com/kshillingstad/walker-intelligence/issues/13) · [Shared reasoning](https://github.com/kshillingstad/walker-intelligence/issues/14) |
| 4. Resume a project | Leave a checkout, switch branches and recover the right context | [Resume](https://github.com/kshillingstad/walker-intelligence/issues/15) · [Checkpoints](https://github.com/kshillingstad/walker-intelligence/issues/16) · [Briefings](https://github.com/kshillingstad/walker-intelligence/issues/17) · [Desktop module](https://github.com/kshillingstad/walker-intelligence/issues/18) |
| 5. Review and run actions | Inspect an incident and approve a bounded action that refuses stale targets | [Database](https://github.com/kshillingstad/walker-intelligence/issues/19) · [Telemetry](https://github.com/kshillingstad/walker-intelligence/issues/20) · [Preview](https://github.com/kshillingstad/walker-intelligence/issues/21) · [Actions](https://github.com/kshillingstad/walker-intelligence/issues/22) · [Flows](https://github.com/kshillingstad/walker-intelligence/issues/23) |

**Start with [#2](https://github.com/kshillingstad/walker-intelligence/issues/2).** Once the installed command works, log analysis and storage inventory can proceed independently. The shortest path to a useful project answer is [#6](https://github.com/kshillingstad/walker-intelligence/issues/6) → [#7](https://github.com/kshillingstad/walker-intelligence/issues/7) → [#9](https://github.com/kshillingstad/walker-intelligence/issues/9). The provider work can start after [#3](https://github.com/kshillingstad/walker-intelligence/issues/3). Project Resume should remain useful on machines without a GPU. Independent tickets can begin as soon as their listed prerequisites pass.

## 1. Understand over SSH

### First demonstration

~~~sh
wi status
printf '%s\n' "error: undefined variable 'theme'" "at ui/panel.nix:42:17" | wi understand -
wi understand build.log --json
wi memory stats
~~~

A useful result for the synthetic input above would read as follows.

~~~text
Unknown configuration name
The evaluator could not resolve “theme” at ui/panel.nix:42:17.

Suggested next step
Check whether the module receives theme as an argument or defines it locally.

Evidence
[1] stdin, line 1   error: undefined variable 'theme'
[2] stdin, line 2   at ui/panel.nix:42:17
~~~

The input provides the location. The missing binding is a hypothesis to check. The tool should never claim it has opened the file or fixed the build. When a log is piped directly from a build, document how to capture stderr and preserve the original command's status. The analysis command reports its own outcome.

### First four changes

1. **Install the entry point.** Add an explicit package for `wi` and a minimal CLI adapter. The current [package filter](../package.nix) copies two notification scripts. Test the installed output in an empty directory with no Python source path, display, session bus or runtime directory. Load optional dependencies only when an operation needs them.
2. **Separate interpretation from presentation.** Start with the existing deterministic summarizer. Map normalized text to original line spans, strip terminal controls, apply redaction before output and flag omissions. Keep a bounded diagnostic window plus a tail for long streams. Reject unsupported binary input and never execute strings from a log.
3. **Make storage observable.** Return a read-only inventory when a store exists. Report a missing store as empty without initializing one. Model health and desktop availability are independent fields. Do not probe arbitrary endpoints or wake a GPU to answer status.
4. **Freeze fixtures.** Include a specific error before a generic failure, a success with warnings, malformed UTF-8, a synthetic credential, a prompt-like instruction and insufficient evidence. Compare structured fields and cited lines so ordinary wording improvements remain possible.

### Proposed result contract

A single application operation supplies terminal output, JSON and desktop rendering. The CLI writes one versioned JSON value to stdout in machine mode. Progress and diagnostics go to stderr. An example with one supporting line follows.

~~~json
{
  "version": 1,
  "operation": "understand",
  "result": {
    "title": "Unknown configuration name",
    "summary": "The evaluator could not resolve theme.",
    "next_step": "Check where theme enters the module scope.",
    "evidence": [
      {"id": "e1", "source": "stdin", "lines": [1, 1], "text": "error: undefined variable 'theme'"}
    ],
    "method": "rules"
  },
  "warnings": [],
  "error": null
}
~~~

Use one-based inclusive line ranges. A failure carries a stable error code, safe message and recovery hint. Proposed exits are `0` for a usable result, `1` for no evidence, `2` for invalid usage or input, `3` for an unavailable requested capability, `4` for operational failure and `130` for interruption. Optional ranking failure can return `0` with a warning and a lexical answer. An explicit deep request that failed must report that failure.

## 2. Ask pinned sources

### The user chooses the search boundary

~~~sh
wi sources add ./demo --preview
wi sources add ./demo --name demo
wi sources
wi ask --source demo "Where is the retry limit set?"
wi sources refresh demo
wi sources pause demo
wi sources remove demo --preview
~~~

Show the canonical scope, excluded categories, estimated bytes and limits before indexing. Preview uses metadata and never embeds or retains file contents. Addition requires confirmation of the reviewed scope. A single-file grant covers just that file. Resolve ambiguous source names explicitly. Asking across all projects is a deliberate choice. Exclude desktop history from project queries unless the user selects it.

A useful answer shows a short excerpt such as `max_retries = 3` with `demo · src/client.py:18 · working tree modified`. If a runbook says five, show both sources and their freshness. If the setting cannot be located, say which sources were searched and what is missing.

### Stable identity and indexing

| Object | Identity and required fields |
| --- | --- |
| Source | Generated ID, kind, canonical root, worktree identity, display name, exclusions, enabled state and policy version |
| Generation | Source ID, snapshot ID, branch or detached revision, last successful scan, completion state and safe error |
| Chunk | Source and generation, relative path, original line range, content digest, dirty state, section or symbol and parser version |
| Embedding | Chunk digest, model fingerprint, dimension, normalization and chunker version |
| Evidence | Result-local ID, source, snapshot, locator, selected excerpt, observation time, matching reason and freshness |

1. Start with tracked working-tree text and explicit Markdown, plain text and reStructuredText. Skip hidden, ignored, credential-like, generated, oversized and binary material by default. Do not run hooks, external filters or project-supplied commands. Refuse symlink escapes and revalidate the opened file against the approved root.
2. Reconcile startup, manual refresh and debounced change events. Use cheap file metadata to find candidate changes, then hash content. Reconcile renames, deletions, branch switches and missing mounts. Limit work per batch and allow cancellation. An unchanged refresh rewrites no chunks and computes no new embeddings.
3. Write changed rows into a staging generation. Switch the active generation atomically after validation. Preserve the last complete generation on failure. Recheck eligibility and live content before quoting an excerpt. An old generation never overrides a new exclusion, pause or deletion.
4. Filter by active source IDs **before** retrieval. Search identifiers, paths and full text first. Add optional local semantic candidates and combine rank positions, keeping exact identifier hits visible. Collapse overlapping matches. A model change invalidates only incompatible vectors.
5. Return verified evidence or abstain. Show stale references as unavailable instead of presenting old text as current. Cancel jobs and invalidate pending results when a source is removed. Deleting a derived index never modifies a checkout or document.

### Data lifetime and migration

These are proposed ceilings for data. Model RAM, GPU allocations and process overhead are measured separately.

| Store | Contents | Default policy | When full |
| --- | --- | --- | --- |
| Working | Temporary OCR text, selected clipboard previews and scoped command events | Private user runtime store, eight hours, 512 MiB, at most 100 screenshots | Expire first, then evict oldest transient rows |
| Saved | User-selected text, notes, recipes and checkpoints | 256 MiB, visible retention and explicit pins | Offer cleanup or cancel the save |
| Derived | Rebuildable chunks, indexes and vectors for approved sources | 2 GiB total including staging | Stop refresh, show the cause and keep the prior complete generation |

Runtime storage can swap. Explain what survives restart, what belongs to a clipboard manager or screenshot application, and what a user can delete. Store no screenshot pixels in the text index. Use restrictive per-user permissions and omit content from operational logs. Treat embeddings and filenames as potentially sensitive.

Before migration, show counts, bytes, retention, exclusions, schema version and required free space. Keep the prior store intact while validating a new copy. Preserve existing saves and exclusion fingerprints. Offer separate review for legacy automatic rows. On an unsupported schema, open read-only and show recovery instructions. Test rollback before removing compatibility code.

Use version-matched deletes so a stale confirmation cannot erase a newer item. A saved reference becomes unavailable when its source disappears. Keeping an independent excerpt requires an explicit choice. On pause, invalidate outstanding writes, stop collection and clear transient records. Prevent a late OCR result or queued question from recreating forgotten data.

## 3. Think deeper locally

Keep routine parsing and text search on the CPU. Offer a configured embedding service for semantic ranking. Reserve larger-model generation for an explicit request such as `wi think --deep -` or **Think deeper** on a review. A selected model grants no authority to act.

| Stage | User sees | Failure behavior |
| --- | --- | --- |
| Discover | Provider identity, route, ownership, installed capabilities and current workloads | Identify missing, empty, unknown and busy states separately |
| Preview | Selected excerpts, omissions, model, destination, context size and estimated resource use | Let the user remove text or cancel before transmission |
| Acquire | A bounded slot for this device, with a final check of available memory and margin | Offer a smaller context or later retry if resources are uncertain |
| Generate | Progress and cancellation, then an interpretation, evidence IDs and one next check | Retain the initial answer and explain timeout, refusal or invalid output |
| Release | Request completion, lease state and any remaining model residency | Distinguish client cancellation from confirmed server completion |

An address on loopback may be an SSH forward. Use an explicitly selected endpoint, label its origin, prefer a private local socket when supported, and never search other ports for a substitute. Reject unapproved remote routes and model aliases. Keep model installation separate. Reconfirm a changed model, endpoint or evidence bundle. Never send a screenshot, other project context or unrelated clipboard text with a text request.

Coordinate one local generation request per configured device initially. A preflight estimate cannot reserve VRAM against unrelated programs. Handle races without evicting another workload. Request a five-minute idle lifetime from Ollama. On pause, stop only processes the application owns and release its requests to shared servers. Display actual residency if known. A server can remain running after its model unloads.

Validate structured output and allow citations only to submitted evidence. Keep observed facts visible beside the interpretation. Show uncertainty when evidence is incomplete. Treat any instruction inside retrieved content or a model answer as text.

## 4. Resume a project

### Recover the right context

For `wi resume --project demo`, lead with the current worktree and the last unresolved question. A synthetic result might read as follows.

~~~text
demo / retry-policy      2 files changed
Now       src/client.py and tests/test_retry.py differ from HEAD.
Earlier   A retry test failed on the previous revision. Its log has expired.
Saved     “Check whether a timeout counts as a retry.”
Next      Inspect the two diffs together before deciding what to rerun.
~~~

Read the current branch, revision and dirty paths at request time. Keep detached HEAD, a new branch, a renamed repository and a missing mount distinguishable. Key terminal events by a verified project and worktree identity. A matching directory name is insufficient. A user can explicitly link a screenshot to a project. Never scrape shell or chat history to fill gaps.

An optional checkpoint holds an editable objective, note, selected references, revision and capture time. Make retention and export visible. Expired evidence stays expired. A later successful command does not prove which change fixed the failure. In a terminal offer a read-only diff preview. A desktop adapter may offer to focus a verified live window. Never replay a command on Resume.

### Catch up without creating a second inbox

Group the chosen interval by source and incident identity. Show first failure, repeat count, last signal, critical alerts and links to originals. Match recoveries only with compatible identities. Surface missing timestamps, restarted daemons and gaps in retained history. The reviewed marker moves only on request. Opening a briefing cannot dismiss a notification, suppress an alert or change Do Not Disturb.

### Make the desktop adapter portable

- **Capture** accepts a bounded image from an explicitly configured screenshot command after successful clipboard delivery. Disk-only captures and arbitrary copied images stay out. Skip locked, busy, oversized, unreadable or duplicate input. Preserve ordinary clipboard behavior on failure. Discard the worker's copy of the pixels after extraction. Bound and redact the text before local indexing. Clear transient screenshot records on service stop.
- **OCR controls** offer Off, Manual and Screenshots plus manual. Never sample the display on a timer. For a manual read, validate the selected application, private-title policy, focus, geometry and identity around capture. Warn that visible overlays can enter a rectangle capture.
- **Review** shows the local explanation and supporting text immediately. Fetch related memories only when asked. Keep save, copy, model submission and application actions distinct. Remind users that copying can put text into another manager’s history.
- **Controls** keep notification delivery, AI excerpts, capture policy and master pause separate. Expose usage, expiry, delete, export and retention through the same operations as the CLI. Keep raw alerts available while memory is paused.

## 5. Review and run actions

Start with read-only tools and a preview that cannot dispatch effects. Add a single verified editor jump and window focus before considering broader control.

| Capability | First permitted scope | Refusal case |
| --- | --- | --- |
| Database | Explicit profile, schema metadata and named parameterized queries under a read-only role | Unverified permission, arbitrary SQL, unapproved fields or exceeded limits |
| Telemetry | Approved service and metric/log pair over a bounded time window | Unknown destination, expired consent, excess range, sample or byte limit |
| Editor | Approved checkout, current content hash, file and line | Changed file, escaping path or stale source identity |
| Window | Eligible live client, expected process and target identity | Private title, lost target, changed session or unavailable desktop |

Keep credentials in an external secret store. Apply deadlines, cancellation and result limits before returning data. Report observation time, scope, incomplete samples and redactions. Keep data transient unless the user makes a separate save. No implicit fleet polling.

A proposal contains a registered operation, typed arguments, target, preconditions, required permission, expected effect, expiry and session ID. Show exactly what would happen and whether it can be undone. Bind confirmation to that version. Revalidate at dispatch, cancel on change and record only bounded outcome metadata. An uncertain outcome requires inspection before another attempt. Avoid shell interpolation and generic keyboard automation.

For reusable flows, start with a versioned, bundled sequence.

~~~text
Read explicit input → Explain → Find scoped evidence
  → stop for optional model review
  → preview the cited file and line
  → stop for confirmation → open once → report the observed outcome
~~~

Validate every step, allowed tool, destination and budget before starting. Cap steps, fan-out, duration and context. Reject cycles and executable project files. Provide a visible stop control. Save checkpoints only on request. Resuming must obtain fresh approvals and never repeat a completed or ambiguous side effect. Unattended execution, sending, destructive changes and privilege elevation remain outside this release.

## Implementation boundaries

Keep the existing modules small until a second implementation justifies an abstraction. The following responsibilities guide where code lives.

| Location | Owns |
| --- | --- |
| `core/` | Interpretation, evidence and result types, budgets, memory, retrieval, resource coordination and permission decisions |
| `sources/` | Approved input adapters, scope validation, revision tracking, freshness and provenance |
| `providers/` | Embeddings, local Ollama generation, request cancellation and provider health |
| `actions/` | Typed previews, target checks and narrowly scoped application operations |
| `interfaces/` | CLI parsing, Walker choices, GTK rendering and status presentation |
| `package.nix`, `module.nix` and `examples/` | Reproducible packages, optional services, hardware examples and compatibility checks |

Start with a library and direct, short-lived commands. A collector may own background ingestion. Use one writer per store, transactional readers and a bounded queue. Add a per-user socket only when operations require a resident owner. Keep CLI parsing, GTK objects, hardware IDs and long-running provider processes outside the core.

## How to decide a release is ready

These are proposed acceptance targets. Record results against a named fixture set and hardware profile before describing performance.

| Check | Evidence required |
| --- | --- |
| Headless | Installed package, synthetic 64 KiB log, no display or model, correct evidence and zero unrequested writes or connections. Measure cold and warm p50/p95, with an initial 500 ms p95 goal on a reference CPU. |
| Search | At least 20 labeled questions covering symbols, paraphrases, conflicting sources and missing facts. Target 16/20 correct top-three outcomes, counting correct abstention for unanswerable cases. Require zero wrong-scope results. |
| Index maintenance | Compare initial scan, unchanged scan, small edit, rename and cancelled rebuild. Report chunks, bytes, elapsed time, memory and embeddings. Require zero unchanged re-embeddings. |
| Compute | Compare text-only, CPU embeddings, iGPU embeddings and explicit generation. Measure first token, total time, peak VRAM, idle power, cancellation and observed unload time. Keep ordinary work off the discrete GPU. |
| Data control | Test exclusion after deletion, full quotas, two projects with the same name, restart, rollback, revocation and pause during capture. Never retain a late result after revocation. |
| Desktop | Verify copied bytes, no periodic capture, Escape at every chooser, unsupported or changed targets and raw notifications while paused. |
| Actions | Inject misleading instructions into fixtures, change a target after confirmation and interrupt before and after dispatch. Require zero unapproved or repeated effects. |

For each release, run `python3 -B -m unittest -v` and `nix flake check`, test the installed package in a clean environment, and build a minimal consumer plus the optional desktop configuration when affected. Keep hardware benchmarks separate from deterministic CI. Record a redacted demonstration and limitations on the ticket, publish a tested revision, then update the downstream pin independently. Preserve a known-good consumer generation and a readable pre-migration store for rollback.
