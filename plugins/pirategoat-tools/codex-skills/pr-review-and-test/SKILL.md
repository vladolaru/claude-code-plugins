---
name: pr-review-and-test
description: "Review a PR and then verify it by running it - /pr-review followed by /pr-test, with \"battle\" adding adversarial testing of the changes"
---

<!-- GENERATED FILE - DO NOT EDIT -->
<!-- Source: ./commands/pr-review-and-test.md -->

## Codex Host Adapter

This skill is generated from the canonical Claude Code command named above. To execute it in Codex:

1. Treat the text supplied after the skill mention as the invocation arguments. Substitute that exact text for `${CODEX_SKILL_ARGUMENTS}` before executing shell commands.
2. Resolve `CODEX_PLUGIN_ROOT` to the absolute plugin root. The loaded skill directory is `<plugin-root>/codex-skills/<skill-name>`, so the plugin root is two directories above the directory containing this `SKILL.md`.
3. Assign both variables explicitly in any shell call that uses them. Codex does not export these instruction variables automatically.
4. Use Codex's available user-input and subagent tools when the workflow requests them.
5. Follow the canonical workflow below without skipping its gates or artifact checks.

## Canonical Workflow


You run two commands in order for one pull request: the review, then the runtime verification. Each is complete on its own; this command only chains them and holds no logic of either.

## Arguments

**Parse:** `${CODEX_SKILL_ARGUMENTS}`

- `battle` anywhere in the arguments is this command's mode word: it asks `$pirategoat-tools:pr-test` for the battle test. Take it out. Without it the run still tries to reproduce every review finding rated medium or higher; `battle` adds exploration beyond the findings.
- Everything else belongs to `$pirategoat-tools:pr-review` and passes to it unchanged: the PR URL or number, or nothing, and its own words such as `quick` or `refresh deps`.

Usage: `$pirategoat-tools:pr-review-and-test [PR_URL_or_number] [battle] [quick] [refresh deps]`

## 1. Consent

This command ends by building and running the PR's code in the local environment, so settle that before the review, not after it. Resolve the PR and establish execution consent exactly as step 1 of the `verifying-prs-at-runtime` skill describes. The consent given here covers the `$pirategoat-tools:pr-test` run in step 3.

Denied or unanswered: stop, and say that `$pirategoat-tools:pr-review` alone reviews the PR without running it.

Then look at what the review would set aside. Before it checks the PR out, the review stashes everything `git status --porcelain` prints, untracked files included, and this command holds that stash until step 4, so the PR would run in a clone without those files. Run `git status --porcelain` now. When it prints nothing, go on. When it prints something, show the user the list and ask once: go on, which suits work in progress, or stop, which is right when the local environment reads one of those files (an override file, the clone's own environment instructions). A file git ignores, through `.gitignore` or `.git/info/exclude`, is never stashed.

## 2. Review

Run `$pirategoat-tools:pr-review` with the arguments that remain, exactly as that command describes, until its script signals PIPELINE COMPLETE, step 12 included.

One thing differs at the review's step 12. It asks whether to restore the workspace, and by running this command the user has already answered: **not yet**. Do not ask. Keep the PR branch checked out, say so in one line, and note the original branch and the stash reference step 12 printed.

Everything else in step 12 happens as written, including its telemetry-sharing question when it has one. Run the step 12 call when the review reaches it; do not postpone the call until after the runtime verification, because that call is where the review closes its own record.

If the review does not reach PIPELINE COMPLETE, stop and report what happened. Do not start `$pirategoat-tools:pr-test` after an incomplete review.

## 3. Verify

Run `$pirategoat-tools:pr-test` with the PR number the review used, and `battle` if it was asked. Tell the skill that the PR's head is already checked out: it then tests the commit the review read and does not move the checkout, even if the PR has gained commits since. The review that just finished is the one it attaches.

Whatever happens in this step, including a stop, finish with step 4. The review left the workspace on the PR branch on this command's say-so, so this command owes the question.

## 4. Restore

When the review's step 12 printed an original branch, ask the user once whether to restore the workspace, and on a yes run what it listed: `git checkout <original branch>`, then `git stash pop` if it named a stash. When it reported no workspace changes, there is nothing to ask.

A build outlives the checkout. When `$pirategoat-tools:pr-test` built the PR, its last message names the build command and the check that proves the result. After restoring, run that build again and repeat the check; left alone, the environment would serve the PR's assets on the branch the user returned to. On a no, or when `$pirategoat-tools:pr-test` built nothing, build nothing.

When `$pirategoat-tools:pr-test` says this run started the environment, stop it the way that message names, after the rebuild and its check, and tell the user it is stopped again.

End by giving the user the review's verdict, the runtime verdict line word for word, and the paths of the review report, the runtime report and the merged comment draft.
