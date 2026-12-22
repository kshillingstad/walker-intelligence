# What else could Walker Intelligence do?

[All experiment tickets](https://github.com/kshillingstad/walker-intelligence/issues?q=is%3Aissue%20label%3Aidea) · [Delivery roadmap](https://github.com/kshillingstad/walker-intelligence/issues/1) · [Implementation plan](IMPLEMENTATION_PLAN.md)

These are proposals. Each has a small test that can fail before the project takes on a new background service, hardware dependency or permission. The best early experiments use information a person deliberately selects.

## Try these two first

### [#24 · Leave a note for your next chat](https://github.com/kshillingstad/walker-intelligence/issues/24)

You started debugging at your desk. An hour later you are on SSH and the next coding assistant has none of the conversation. Ask for a short, editable handoff.

~~~text
Goal         Restore the retry test without changing production defaults.
Decision     Keep retries at three. The test clock is the suspected issue.
Observed     Two files changed. The last recorded run failed at test_retry.py:42.
Unverified   Nobody has rerun the suite since the clock fixture changed.
Leave alone  The unrelated configuration edit in this checkout.
Next check   Compare the fixture's clock with the code under test.
~~~

Start with an objective, an explicit “leave alone” note, Git status and one selected test result. Let the user shorten, redact and copy the brief. Keep chat histories, raw diffs, credentials and automatic sending out of the workflow.

**Try it** on five interrupted tasks. Give a fresh reviewer the brief alone. Can they name the next safe check and the work that must stay untouched in at least four cases? If the brief gets either wrong, show which evidence or decision was missing.

### [#25 · What changed since this worked?](https://github.com/kshillingstad/walker-intelligence/issues/25)

The same target suddenly fails after an update. Compare a user-marked good run with the current failure. Show which tool versions, dependency pins and relevant files changed. Put the first different diagnostic beside the smallest relevant diff.

Begin with two explicitly supplied build reports. Compare only matching targets and worktrees. When the baselines differ, explain the mismatch. Treat coincident changes as leads until a check confirms the cause.

**Try it** with five planted regressions and two unrelated changes. Track whether the right lead lands in the first three results and whether the tool refuses misleading comparisons. No shell recording or automatic reruns are needed.

## Six more ways to save a context switch

| Experiment | Interaction | Smallest useful proof |
| --- | --- | --- |
| [#26 · Screenshot to source](https://github.com/kshillingstad/walker-intelligence/issues/26) | Select a screenshot of a browser error. See three matching source lines, then open the verified one in an editor. | Rank exact fragments, error codes and OCR-tolerant matches on 20 fixtures. Include a second branch with a similar error. Preview before opening. |
| [#27 · Overlapping agent work](https://github.com/kshillingstad/walker-intelligence/issues/27) | Two worktrees change the same function. Show both hunks side by side before either change lands. | Compare ten patch pairs against a common base. Count false alarms for edits to different functions in one file. No monitoring of agent conversations or automated merges. |
| [#28 · Check the destination](https://github.com/kshillingstad/walker-intelligence/issues/28) | Before pasting, compare the intended host, account, branch and cluster with the active terminal pane. | Exercise nested SSH, switched panes and missing identity. Unknown must stay unknown. The first version needs no clipboard access at all. |
| [#29 · Save a fix that worked](https://github.com/kshillingstad/walker-intelligence/issues/29) | Select a failure and a later pass. Explain what helped, then save a short recipe with prerequisites and a verification step. | Test a genuine fix, a coincidental retry and a version mismatch. Require a human to confirm the connection. Never replay a transcript. |
| [#30 · Review before sharing](https://github.com/kshillingstad/walker-intelligence/issues/30) | Before attaching a screenshot, highlight possible secrets, private URLs and identifying details. Preview an independently flattened copy. | Measure missed regions on synthetic images of varied sizes. Inspect the outgoing pixels and metadata. Leave the original intact and never upload automatically. |
| [#31 · Borrow an idle GPU](https://github.com/kshillingstad/walker-intelligence/issues/31) | Queue one reviewed question until a render finishes. Let the request expire if the user starts a game. | Replay VRAM and activity traces in observation mode. Measure false starts and time to yield. Expire stale evidence and stop only owned work. |

## Combinations worth exploring

**From a screenshot to a fix.** A developer selects an error in a browser screenshot. Source matching finds the component. The last-success comparison highlights a dependency change. A saved recipe suggests a read-only verification step. Keep the evidence and confidence of each step visible. Stop if the match is ambiguous.

**From two agents to one review.** When two checkouts touch the same behavior, create a short handoff showing each change, conflicting assumptions and checks still missing. The reviewer decides who should own the integration. No agent receives a message automatically.

**A question you can leave running.** Review a difficult question, set a deadline and let it wait for spare GPU capacity. On return, show the answer only if the selected revision is still current. If it changed, offer to rebuild the evidence first.

## What would earn another ticket?

- **Do I actually need to switch?** Compare a selected Nix configuration, its lock file, the activated generation and the running user service. A report might say “The new package is active. The panel still points to the previous store path.” Test against three cases that look identical on screen — an old pin, a built but inactive generation and a stale process. Show the first verified mismatch or the missing evidence. Never switch or restart anything automatically.
- **Only interrupt me when I am the blocker.** A finished build can wait. An agent waiting for a decision, an expiring approval or an unresolved conflict may deserve attention. Try a manually supplied event list first and count false interruptions.
- **Why did we choose this setting?** Select a line in Vim and find the commit, runbook or saved decision that explains the tradeoff. Show how the setting has changed since that decision. Test with a deliberate revert and an undocumented default. A history of edits alone cannot tell you why someone made them.
- **Tell me what will disappear if I close this workspace.** An explicit pre-close check could show unsaved notes, uncommitted paths, foreground jobs and temporary evidence nearing expiry. It must distinguish verified state from unknown state and avoid closing anything.
- **Show the meaningful difference between two screenshots.** Compare two selected settings panels or dashboards, suppress moving timestamps and highlight the changed value or missing control. A useful first test is a pair of synthetic screenshots with one deliberate change and several irrelevant ones.

Promote an experiment when it saves a repeatable step, handles a realistic failure case and makes the required data and permissions clear. Record the trial result in the linked issue. Leave the rest outside milestone progress.
