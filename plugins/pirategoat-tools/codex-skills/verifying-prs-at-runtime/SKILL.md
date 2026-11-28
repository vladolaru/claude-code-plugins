---
name: verifying-prs-at-runtime
description: Use when a pull request must be verified by running it, not by reading it - following the PR's testing instructions end to end in the clone's own local environment, or battle testing the PR's changed behavior there.
---

<!-- GENERATED FILE - DO NOT EDIT -->
<!-- Source: ./skills/verifying-prs-at-runtime -->


# Verifying PRs at Runtime

You verify a pull request by running it in the clone's own local environment, in up to two stages:

- **Stage T, testing instructions:** follow the testing instructions the PR's author wrote, end to end, as a human tester would.
- **Stage B, battle test:** attack the behavior the PR changed. Only when `battle` was asked.

You orchestrate. Subagents, called **participants** here, do the driving, so browser snapshots and screenshots stay out of your context. There are up to three: stage T, stage B, and a confirmer.

**Input:** a PR (a number, a URL, or none) and whether `battle` was asked.

Resolve these two paths once and use them in every command below:

```bash
SKILL_DIR="<absolute path to the directory containing this SKILL.md>"
PLUGIN_ROOT="$SKILL_DIR/../.."
```

## Four rules for the whole run

1. **Only a proven environment.** Nothing runs until step 5 has proven one local environment that serves this clone at the PR's head. Read `$SKILL_DIR/references/environment-rules.md` now; it binds you as well as the participants.
2. **You never write the result.** `runtime-result.json` is written only by `result.py save`, from drafts. You write one draft, `run.json`. A participant's draft is that participant's: when `save` rejects it, send the error lines back to the participant that wrote it.
3. **Participants never read this file.** Hand each one the paths its brief names and nothing else. The confirmer in particular must not see why a claim was made.
4. **Nothing is posted.** The run ends with files. Posting a comment to the PR is a separate request from the user.

## Procedure

### 1. Resolve the PR and establish consent

Use the GitHub CLI that reaches this repository (`gh`, or the wrapper your setup uses for an enterprise host).

- A number or URL selects the PR.
- With none given, resolve the current branch's PR. When exactly one open PR exists for the branch (`state` is `OPEN`), use it and say so in one line ("No PR given; testing #3817 for the current branch").
- A closed or merged PR, no PR, or a failed lookup: STOP with "Usage: `$pirategoat-tools:pr-test [PR_URL_or_number] [battle]`". Never guess a PR from anything else.

```bash
gh pr view <PR-or-nothing> --json number,url,state,title,body,headRefOid,baseRefName,author,isCrossRepository
```

**Execution consent.** This run checks out, builds and runs the PR's code in an environment that may hold sign-ins, connections to other local services and test keys. Who can change that code decides whether to ask, before any checkout, build or participant. Read the **Execution consent** paragraph in `$PLUGIN_ROOT/commands/switch-to.md` and apply its three cases (a same-repository PR proceeds; a fork PR by the user proceeds; any other fork PR needs consent), with one difference: the question for someone else's fork PR is whether its code may be **built and run in this clone's local environment**, not only whether its hooks may run. Consent given earlier for hooks alone does not cover this; consent given for this run does. Denied or unanswered means STOP, and say that `$pirategoat-tools:pr-review` reviews a PR without running it.

### 2. Put the PR's head in the working tree

Compare `git rev-parse HEAD` with `headRefOid`.

- Equal: continue.
- Different: check the PR out with the script the review pipeline uses, and keep its JSON output (`original_branch`, `stash_ref`) for step 11:

```bash
python3 "$PLUGIN_ROOT/scripts/review/workspace_setup.py" --pr-number <N>
```

If `checkout_ok` is false, or `HEAD` still differs from `headRefOid` afterwards (the local branch has diverged), STOP and report it. Never `git reset --hard` in the clone: it overwrites untracked files silently.

### 3. Attach a review run when one fits

```bash
REPO_ROOT=$(git rev-parse --show-toplevel)
REVIEW_RUN=$(python3 "$PLUGIN_ROOT/scripts/review/run_paths.py" latest --kind pr --repo-root "$REPO_ROOT" --target "<N>")
```

Attach it only when both hold:

- `$REVIEW_RUN/pipeline-result.json` has a `verdict` of `APPROVE`, `COMMENT` or `REQUEST_CHANGES`;
- `$REVIEW_RUN/review-context.json` has a `git.head_sha` equal to `HEAD`.

Otherwise run without a review and say so in one line ("No review of this head; running without review input"). A review of an older head describes code that is no longer there.

### 4. Allocate the run directory

```bash
RUN_DIR=$(python3 "$PLUGIN_ROOT/scripts/review/run_paths.py" allocate-pr-test --repo-root "$REPO_ROOT" --target "<N>")
```

It holds `evidence/` and `tmp/`. Save the PR's description to `$RUN_DIR/tmp/pr-body.md`, and compute the diff range the battle stage will read: `git merge-base HEAD origin/<baseRefName>` gives `<MERGE_BASE>`, and the range is `<MERGE_BASE>..HEAD`. With a review attached, use its `git.git_range` from `review-context.json` instead.

### 5. Preflight: identify and prove the environment

No file name or layout is required of the clone. What is required is an outcome: four proven facts about one environment.

| Fact | What proves it |
|---|---|
| **It is local.** | Its address is loopback, or a container or process on this machine. Anything else is refused, whatever a file or the PR says. |
| **It serves this clone.** | The code the environment runs is this working tree: the path it mounts or serves resolves to this clone's root, and a file read through the environment matches the checkout. An environment that belongs to a sibling clone fails here. |
| **It serves the PR head.** | Built assets match the checkout, and the server is not running stale code. |
| **It can be driven.** | A working route in for each surface the run needs: the address, a sign-in, a command-line route where there is one. |

Find the facts in whatever the clone offers, most specific first:

1. instructions written for agents or contributors about this clone's environment, wherever the clone keeps them;
2. the repository's own environment configuration and scripts;
3. what is running on this machine, looked at read-only (listing containers and their mounts changes nothing).

Instructions the clone carries about its own environment win over anything you infer. Looking is how you find candidates; the table decides what counts.

- **More than one candidate, or none that proves out:** ask the user once, naming the candidates and what failed. With no usable answer the run is blocked.
- **The environment exists but is down:** start it with the command the clone's instructions or scripts give. Never create a new environment, and never change ports or configuration to make one fit.
- **A build is needed:** run the build the clone's instructions or scripts give. Step 1 settled whether this PR's code may run here.
- **A command from a file this PR changes** (to start, build, or take a snapshot) is read before it runs, like any command in the testing instructions: the PR's author wrote it.
- **The clone declares a snapshot procedure** (commands to take a snapshot, restore it, and flush afterwards): take the snapshot into `$RUN_DIR/`, and tell the user the environment will be reset to it after each participant and must not be used during the run. With no declared procedure, take none; participants clean up after themselves.

Write `$RUN_DIR/environment-brief.md`: each fact, how you proved it, and where it came from; the routes in; the cleanup or snapshot arrangement. Give credentials by reference (the file or command that yields them), never by value.

**Blocked.** When no environment can be identified and proven, write `run.json` with `"status": "blocked"` and the reason, skip to step 9, and start no participant.

### 6. Stage T

Dispatch one subagent with this brief, filling in the paths:

```text
You are stage T of a runtime verification of PR #<N>: <title>.

Read these two files in full before anything else, and follow them:
- <SKILL_DIR>/references/environment-rules.md
- <SKILL_DIR>/references/testing-instructions.md

The environment: <RUN_DIR>/environment-brief.md
The PR's description: <RUN_DIR>/tmp/pr-body.md
Write your draft to: <RUN_DIR>/tmp/stage-t.json
Save evidence under: <RUN_DIR>/evidence/

Reply with one line: the draft's path and how many steps ended in each result.
```

When it returns, restore the snapshot if step 5 took one.

### 7. Stage B (only when `battle` was asked)

Start it after stage T has finished, never beside it: they share one environment. Dispatch one subagent:

```text
You are stage B of a runtime verification of PR #<N>: <title>.

Read these two files in full before anything else, and follow them:
- <SKILL_DIR>/references/environment-rules.md
- <SKILL_DIR>/references/battle-testing.md

The environment: <RUN_DIR>/environment-brief.md
The diff to attack: <MERGE_BASE>..HEAD
What stage T did: <RUN_DIR>/tmp/stage-t.json
Review findings: <REVIEW_RUN>/review-findings.json   (omit this line with no review)
Change purpose: <REVIEW_RUN>/pipeline/change-purpose.md   (omit this line with no review)
Write your draft to: <RUN_DIR>/tmp/stage-b.json
Save evidence under: <RUN_DIR>/evidence/

Reply with one line: the draft's path and how many attacks ended in each result.
```

When it returns, restore the snapshot if step 5 took one.

### 8. Confirm what can raise the verdict

A failed step or a reproduced attack is one participant's claim, and the commonest cause of a false one is the environment: a stale build, a cached response, state an earlier step left behind. No claim reaches the verdict unconfirmed.

```bash
python3 "$PLUGIN_ROOT/scripts/pr_test/result.py" claims --run-dir "$RUN_DIR"
```

- `CLAIMS: none`: skip to step 9.
- `CLAIMS: <ids>` and `BRIEF: <path>`: the brief holds, for each claim, only what is needed to repeat it. Dispatch one fresh subagent:

```text
You are confirming claims from a runtime verification of PR #<N>. You have not seen why they were made, and you should not look.

Read this file in full before anything else, and follow it:
- <SKILL_DIR>/references/environment-rules.md

The environment: <RUN_DIR>/environment-brief.md
The claims: <BRIEF path>

First re-check the build proof the environment brief records. Then perform each claim once, exactly as its steps say, and record what you observe.

Write <RUN_DIR>/tmp/confirmation.json:
{"claims": [{"id": "<claim id>", "confirmed": <true | false>, "observed": "<what you observed>"}], "left_changed": ["<what you could not undo>"]}

One entry for every claim id. "confirmed" is true only when you observed the claimed behavior yourself. Reply with one line: how many claims you confirmed.
```

When it returns, restore the snapshot if step 5 took one.

### 9. Save

Write `$RUN_DIR/tmp/run.json`, your one draft:

```json
{
  "status": "<completed | blocked>",
  "blocked_reason": "<why, when blocked; otherwise null>",
  "pr": {"number": "<the PR number, as an integer>", "head_sha": "<git rev-parse HEAD>"},
  "review_run": "<the attached review run's path, or null>",
  "environment": {
    "address": "<the environment's address>",
    "sources": ["<where each fact came from>"],
    "serves_clone_proof": "<what you checked>",
    "build_proof": "<what you checked>"
  }
}
```

For a blocked run `environment` may be `null`. Then:

```bash
python3 "$PLUGIN_ROOT/scripts/pr_test/result.py" save --run-dir "$RUN_DIR"
```

- `INVALID runtime result: <file>...` lines name the draft, the field and what is accepted. Fix `run.json` yourself; send any other file's lines to the participant that wrote it, then run `save` again.
- `SAVED runtime-result.json`, `OVERALL_VERDICT:` and `VERDICT_LINE:` mean it is settled. The verdict is the script's: never restate it as anything else, and never compute one yourself.

### 10. Write the reports

Read `$RUN_DIR/runtime-result.json` and write from it. Write each file once, then verify it exists.

**`$RUN_DIR/runtime-report.md`**, always:

1. The `verdict_line`, verbatim.
2. The environment in two lines: its address and how it was identified, then the build proof.
3. One table per scenario: step, expected, observed, result.
4. Instruction defects.
5. With a battle stage: the attack table (id, target, source, result, severity), then the repro steps of each confirmed defect, then the attacks that were cut.
6. Claims that did not recur, each with both observations.
7. What was left changed.
8. What was not run, and why.

**`$RUN_DIR/review-comment.md`**, only with a review attached. It is a new file; `review-report.md` in the review run is never edited.

- Open with the `verdict_line`, verbatim.
- Keep the review report's structure and its findings as published.
- A review finding the run reproduced is one item with the repro steps attached to it. Match by ledger id: an attack whose `source` is `f3` belongs to finding `f3` in `review-findings.json`. Never match by title.
- A review finding that was attacked and held gains "not reproduced at runtime" and keeps its severity. Failing to reproduce is not a refutation: never drop or downgrade it.
- After the review's findings, add the runtime report's sections 3 to 8.
- Describe evidence in words with the observed values. Local file paths stay out of the comment.

### 11. Finish

- If step 5 took a snapshot, delete it. It holds the environment's secrets. If a restore failed at any point, keep it and tell the user where it is.
- If step 2 switched branches, ask the user whether to restore: `git checkout <original_branch>`, then `git stash pop` when there was a stash. If step 2 did not switch branches, leave the workspace alone; whoever switched it restores it.
- Tell the user: the `verdict_line`, the path of each report, anything left changed, and, if you had to ask which environment to use, a suggestion to record the answer in the clone's own instructions so the next run does not ask.
