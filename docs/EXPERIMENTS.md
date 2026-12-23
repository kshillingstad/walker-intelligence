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

[Track the three walkthroughs in #51](https://github.com/kshillingstad/walker-intelligence/issues/51). Compare assisted and manual steps, including the cases where the assistant should stop.

**From a screenshot to a fix.** A developer selects an error in a browser screenshot. Source matching finds the component. The last-success comparison highlights a dependency change. A saved recipe suggests a read-only verification step. Keep the evidence and confidence of each step visible. Stop if the match is ambiguous.

**From two agents to one review.** When two checkouts touch the same behavior, create a short handoff showing each change, conflicting assumptions and checks still missing. The reviewer decides who should own the integration. No agent receives a message automatically.

**A question you can leave running.** Review a difficult question, set a deadline and let it wait for spare GPU capacity. On return, show the answer only if the selected revision is still current. If it changed, offer to rebuild the evidence first.

## Five checks before switching tasks

- [Do I actually need to switch?](https://github.com/kshillingstad/walker-intelligence/issues/32) Compare a selected Nix configuration, its lock file, the activated generation and the running user service. A report might say “The new package is active. The panel still points to the previous store path.” Test against three cases that look identical on screen — an old pin, a built but inactive generation and a stale process. Show the first verified mismatch or the missing evidence. Never switch or restart anything automatically.
- [Only interrupt me when I am the blocker.](https://github.com/kshillingstad/walker-intelligence/issues/33) A finished build can wait. An agent waiting for a decision, an expiring approval or an unresolved conflict may deserve attention. Try a manually supplied event list first and count false interruptions.
- [Why did we choose this setting?](https://github.com/kshillingstad/walker-intelligence/issues/34) Select a line in Vim and find the commit, runbook or saved decision that explains the tradeoff. Show how the setting has changed since that decision. Test with a deliberate revert and an undocumented default. A history of edits alone cannot tell you why someone made them.
- [Tell me what will disappear if I close this workspace.](https://github.com/kshillingstad/walker-intelligence/issues/35) An explicit pre-close check could show unsaved notes, uncommitted paths, foreground jobs and temporary evidence nearing expiry. It must distinguish verified state from unknown state and avoid closing anything.
- [Show the meaningful difference between two screenshots.](https://github.com/kshillingstad/walker-intelligence/issues/36) Compare two selected settings panels or dashboards, suppress moving timestamps and highlight the changed value or missing control. A useful first test is a pair of synthetic screenshots with one deliberate change and several irrelevant ones.

## Keep the task in front of you

Try this sequence with a synthetic build log. Start with an editor selection, then run the same scenario over SSH with selected input. Measure how often the user must reselect evidence, repeat a question or move to a different app.

1. [Select a traceback](https://github.com/kshillingstad/walker-intelligence/issues/40) and [ask from the launcher](https://github.com/kshillingstad/walker-intelligence/issues/37). If speaking is easier, [dictate a draft](https://github.com/kshillingstad/walker-intelligence/issues/46) and correct it before submission.
2. [Inspect the attached evidence](https://github.com/kshillingstad/walker-intelligence/issues/38). Ask “Why did this fail?” Then [narrow the question](https://github.com/kshillingstad/walker-intelligence/issues/39) to the second failure. The selected lines should stay visible.
3. [Offer a few relevant next actions](https://github.com/kshillingstad/walker-intelligence/issues/42). For example, [compare two selected guides against the checked-out version](https://github.com/kshillingstad/walker-intelligence/issues/47) or [inspect a command before accepting it](https://github.com/kshillingstad/walker-intelligence/issues/48).
4. [Draft an issue](https://github.com/kshillingstad/walker-intelligence/issues/41) or [extract a checklist](https://github.com/kshillingstad/walker-intelligence/issues/44). [Edit intermediate results](https://github.com/kshillingstad/walker-intelligence/issues/43) before the next step. Leave a [reminder for the next project visit](https://github.com/kshillingstad/walker-intelligence/issues/45) if the work needs to wait.
5. Inspect [what was used and retained](https://github.com/kshillingstad/walker-intelligence/issues/49). Keep a [shortcut for the steps](https://github.com/kshillingstad/walker-intelligence/issues/50) without keeping this log or the original approvals. Escape should return to the source.

The interaction references include [Siri AI’s onscreen follow-ups (beta)](https://support.apple.com/guide/mac-help/siri-ai-mac-screen-iphmk4p88mkuky/mac), [Spotlight actions](https://support.apple.com/guide/mac-help/mchl4953dfeb/mac) and [reviewing model output in Shortcuts](https://support.apple.com/guide/shortcuts-mac/use-apple-intelligence-in-shortcuts-mchl91750563/mac). For these experiments, evidence stays local and temporary by default. A follow-up can narrow a selection but must ask before adding new sources.

## Stay in the terminal

Try a [question prefix in Zsh](https://github.com/kshillingstad/walker-intelligence/issues/53). With the [local Docker port report](https://github.com/kshillingstad/walker-intelligence/issues/54) enabled, a question could produce this result in the same pane.

~~~text
$ ?? show me all the ports in use by Docker containers
Docker · local · 2 published bindings
HOST BINDING     CONTAINER   TARGET
127.0.0.1:5432   db          5432/tcp
0.0.0.0:8080     web           80/tcp

$ ?? only loopback
Docker · filtered snapshot · 1 published binding
127.0.0.1:5432   db          5432/tcp
~~~

The editor passes the question as plain text before Zsh can expand it. A recognized, enabled query runs a fixed read-only command. Show the command on request. Keep exposed-only ports separate and explain when host networking limits the report. Filtering the last result should need neither another Docker call nor a model.

For a [missing executable](https://github.com/kshillingstad/walker-intelligence/issues/52), offer the likely spelling correction or look up the exact binary in the local Nix package index. If the user chooses the package, put the revised command back on the prompt.

~~~text
$ shellcheck deploy.sh
shellcheck · nixpkgs#shellcheck · already in store
$ nix shell nixpkgs#shellcheck --command shellcheck deploy.sh
~~~

The last line is editable and waits for Enter. Indicate when Nix would need to fetch or build a package. Leave complex shell expressions alone. Any model-generated command also stays a draft.

## Deciding what ships

Promote an experiment when it saves a repeatable step, handles a realistic failure case and makes the required data and permissions clear. Record the trial result in the linked issue. Leave the rest outside milestone progress.
