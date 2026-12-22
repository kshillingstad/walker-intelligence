# Walker Intelligence implementation plan

The launcher should answer three questions quickly. What am I looking at? Where did I leave off? What can I do next? A user should be able to answer the first two without starting a generative model or granting desktop control.

## First delivery

The public Python modules provide the screenshot input policy, session retention, window selection checks and Walker workflows. A downstream Home Manager adapter supplies the screenshot shortcuts, existing search engine, GTK manager and service. The default flake installation remains notification-only. The adapters below are the path to making the whole feature portable.

1. **Remember a screenshot.** Copy a region, annotated image or display through a configured screenshot command. Deliver the PNG to the clipboard first. Offer three modes — screenshots plus manual, manual only, or all OCR off. When enabled, pass a bounded copy to one OCR worker. Do nothing for disk-only captures, arbitrary copied images, text clipboard events or an idle desktop. Never poll the display. Discard pixels after extraction. Skip busy, locked, oversized, duplicate or unreadable input. Limit extracted text, redact likely secrets, embed locally, then expire the record after eight hours, 100 screenshots or service stop. Show usage and deletion in Manage memory. Preserve the screenshot app's own output settings.
2. **Understand a window.** Select a supported client in Walker. Reject private titles, recheck the identity before focusing, wait for focus, and verify the same window and bounds around a single capture. Present a local summary, one suggested step and exact evidence. Offer related local search results, explicit copy or save actions and optional, user-triggered local Ollama refinement. A cancelled picker does nothing. No persistent window history. A visible overlay can be included in a rectangle capture.
3. **Resume.** Show recent screenshots, deliberate captures and command failures alongside eligible open windows. Focus a live target or review a record, find related material, copy text or promote a screenshot to a saved capture. Never rerun a command from history.
4. **Run a flow.** Provide a short picker of named, fixed workflows with the same entry points as the direct actions. Start with Understand, Resume, screenshot review and local search. No shell text from OCR, titles, retrieval or editable flow files.

## Boundaries and ownership

| Location | Responsibility |
| --- | --- |
| core/memory, core/retrieval | Session store, saved items, retention, deduplication, provenance, ranking and deletion |
| core/compute, core/permissions | Model leases, budgets, operation grants and cancellation |
| sources/clipboard, notifications, repositories, documents, databases | Explicit inputs with per-source refresh, exclusions and status |
| providers/llama-cpp, lmstudio, openai-compatible | Capability discovery, health, streaming, unload and opt-in remote routing |
| actions/hyprland, browser, terminal | Typed focus, read, preview and execution operations |
| interfaces/walker, waybar, gtk, cli | Selection, progress, pause, review and diagnostics |
| nix/home-manager, nix/examples | Service wiring, hardware profiles and upgrade tests |

Start with single Python modules. Split into packages as adapters grow. Keep existing flake outputs, notification CLI, menu identifiers and module options compatible. Host paths, keys, devices and model choices belong in configuration.

## Next milestones and acceptance gates

### 1. Unify memory and ship the portable adapter

Move remaining automatic clipboard previews and command events into a private per-user runtime store. Keep pinned indexes and deliberate saves separate. Runtime files can swap. Do not promise forensic erasure. Target a 512 MiB maximum for working data and 256 MiB for saved items, independent of model RAM. Show effective limits, age, bytes and source in GTK. Evict expired and then oldest working rows. Prompt before exceeding a saved quota. Add edit, pin indefinitely, forget by source and export selected text. Keep the existing days policy for ordinary saved captures until pins exist.

Use versioned SQLite migrations and a dry-run inventory. Retain existing saved rows, settings and exclusions. Offer explicit cleanup of legacy automatic rows. On failure open the old store read-only and report recovery steps. Pause stops ingestion, unloads owned models and discards transient state. Never erase source documents. Expose the adapter through disabled-by-default Home Manager options. Test upgrade, downgrade, pause mid-OCR, logout, missed clipboard events, full quotas and offline operation.

### 2. Pin knowledge

Add Sources → Add repository, folder, document or read-only database profile. Preview scope and estimated size before indexing. Store source ID, canonical path, revision, content digest, offsets, last success and error. Default to tracked text, respect ignore rules, reject escaping symlinks, credentials, hidden paths, binary and generated files. Reconcile changed hashes after debounced events and at startup. Cap derived indexes at 2 GiB. Pause, refresh or remove a source with its derived rows independently. Retrieve by exact identifier and embedding similarity, merge by source and show file, line and revision. Test branch changes, deletion, stale links and an unchanged tree producing zero re-embeddings.

### 3. Escalate compute on demand

The initial GTK adapter can request a structured text summary from an existing local Ollama instance. Model selection and submission are explicit. GPU resource checks, cancellation and provider management remain future work.

Keep deterministic actions on CPU and similarity on the configured iGPU. Add Think deeper to a reviewed context. Show selected snippets, model, estimated VRAM and destination before launch. Acquire a single local dGPU lease, check available VRAM and refuse contention without killing other workloads. Launch an owned local provider on a private socket, stream progress and allow cancellation. Release after five idle minutes or immediately on pause. A failed load leaves the extractive view usable. Benchmark cold and warm latency, VRAM, idle power and recovery. Remote providers require separate explicit opt-in. Model loading grants no action rights.

### 4. Ask, briefings and project Resume

Use evidence IDs on every answer. Build a project card from scoped Git branch, dirty paths, failures, linked screenshots and live windows. Offer open editor, focus terminal or inspect diff. Store a checkpoint only on request. Catch up groups alerts since a chosen time with links to underlying messages. Test missing repositories, changed branches, empty evidence and model-free fallback. Never infer a successful fix solely from an exit code.

### 5. Read-only tools

Start with schema discovery and named parameterized queries using database-enforced read-only roles, statement deadlines and row limits. Keep credentials in an external secret store. Add opt-in telemetry and fleet profiles with explicit targets, bounded time windows and no background fleet polling. Show query scope and freshness, redact results and keep them ephemeral by default. Test timeouts, permission denial and attempted writes.

### 6. Scoped computer control and reusable flows

Represent a flow as versioned ID, inputs, typed steps, allowed tools, budget and stop conditions. Separate observe, suggest, confirm and narrowly delegated operations. Treat retrieved text as untrusted data. Prefer application interfaces over synthetic input. Preview effects and revalidate target identity immediately before each action. Require confirmation for writes, sending, destructive actions and privilege changes. Provide a visible stop action, metadata-only audit log and checkpoint recovery that never silently repeats a side effect. Test stale focus, injected instructions, revoked grants and interruption between steps.

## Release checks

Run Python unit tests and flake checks, then build the consuming Home Manager generation. Exercise all screenshot paths with synthetic text. Verify copied bytes with OCR off, busy and unavailable. Confirm zero timed screen reads and no screenshot bytes in the index. Test private and changing windows, Escape at each chooser, filtered deletion, expiry, restart and no dGPU startup. Measure idle writes separately from existing clipboard and document indexing. Publish the tested revision, pin it in the consumer and keep the prior generation available for rollback.
