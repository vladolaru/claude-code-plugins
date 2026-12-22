---
name: verifying-prs-at-runtime
description: Use when a pull request must be verified by running it, not by reading it - following the PR's testing instructions end to end in the clone's own local environment, or battle testing the PR's changed behavior there.
---

<!-- GENERATED FILE - DO NOT EDIT -->
<!-- Source: ./skills/verifying-prs-at-runtime -->


# Verifying PRs at Runtime

You verify a pull request by running it in the clone's own local environment, in up to two stages, the second in two parts:

- **Stage Testing, testing instructions:** follow the testing instructions the PR's author wrote, end to end, as a human tester would.
- **Stage Experiments, the findings pass:** try to reproduce every review finding rated medium or higher. Whenever a review of the tested commit is attached.
- **Stage Experiments, the battle test:** try the behavior the PR changed in ways the findings do not cover. Only when `battle` was asked.

You orchestrate. Subagents do the driving, so browser snapshots and screenshots stay out of your context. There are up to four: Stage Testing, Stage Experiments, a confirmer, and a reconciler.

**Input:** a PR (a number, a URL, or none), whether `battle` was asked, and optionally a statement from the caller that the PR's head is already checked out.

Resolve these two paths once and use them in every command below:

```bash
SKILL_DIR="<absolute path to the directory containing this SKILL.md>"
PLUGIN_ROOT="$SKILL_DIR/../.."
```

Shell variables do not survive between commands here. Where a command below prints a path, note it, and write the path out literally wherever this file shows `<RUN_DIR>` or `<REVIEW_RUN>`.

## Four rules for the whole run

1. **Only a proven environment.** Nothing runs until step 5 has proven one local environment that serves this clone at the tested commit. Read `$SKILL_DIR/references/environment-rules.md` now; it binds you as well as the subagents.
2. **You never write the result or its report.** `runtime-result.json` and `runtime-report.md` are written only by `result.py save`, from drafts. You write one draft, `run.json`. A subagent's draft is that subagent's: when `save` rejects it, send the error lines back to the subagent that wrote it.
3. **Subagents never read this file.** Hand each one the paths its brief names and nothing else. The confirmer in particular must not see why a claim was made.
4. **Nothing is posted.** The run ends with files. Posting a comment to the PR is a separate request from the user.

## When a subagent cannot do its work

- **It returns without its draft, or with one it did not finish:** dispatch it once more with the same brief. A stage continues from the draft it left, if there is one. Every tester writes its draft before it starts and keeps it current. A stage's draft is unfinished while a step or an experiment still has the result `pending`, and the confirmer's while a claim has no entry. `claims`, `reconcile` and `save` refuse such a draft and name what is left.
- **Stage Testing or Stage Experiments still has no finished draft, or reports that it had no browser for steps that need one:** perform its brief yourself, or what is left of it. Read the files the brief names, do the work, and write its draft as it would have. Add the stage to `stood_in_for` in `run.json`, so the report says so.
- **The confirmer is never you.** A confirmation counts because whoever makes it has not seen the run. You wrote the briefs and may have stood in for a stage, so your repeating a claim confirms nothing. If the confirmer still has no draft after the second dispatch, write `tmp/confirmation.json` yourself with every claim's `confirmed` set to `null` and its `observed` saying why no independent tester could repeat it. If its draft is still unfinished after the second dispatch, keep what it answered and add an entry for each claim it did not reach, with `confirmed` at `null` and an `observed` that says why no independent tester repeated it. That records that the pass did not happen; it does not perform it. `save` counts those claims as not repeated: they request no change, and the run does not approve over them.
- **The reconciler's judgements are not yours either.** A cause that excuses the PR is a judgement only a subagent with no stake in the run makes. If the reconciler still has no draft `save` accepts after the second dispatch, add `reconciler` to `stood_in_for` in `run.json`, write no draft, and remove one it left. `save` then records the plain reading itself: every confirmed claim is caused by the PR, a finding is shown only where a confirmed experiment was planned from it, and nothing else was exercised. It refuses a reconciliation draft beside that entry.

## Procedure

### 1. Resolve the PR and establish consent

Use the GitHub CLI that reaches this repository (`gh`, or the wrapper your setup uses for an enterprise host).

- A number or URL selects the PR. A URL must name this clone's repository: compare it with `gh repo view --json nameWithOwner`, and STOP if they differ. The same number in another repository is a different PR.
- With none given, resolve the current branch's PR. When exactly one open PR exists for the branch (`state` is `OPEN`), use it and say so in one line ("No PR given; testing #3817 for the current branch").
- A closed or merged PR, no PR, or a failed lookup: STOP with "Usage: `$pirategoat-tools:pr-test [PR_URL_or_number] [battle]`". Never guess a PR from anything else.

```bash
gh pr view <PR-or-nothing> --json number,url,state,title,body,headRefOid,headRefName,baseRefName,author,isCrossRepository
```

**Execution consent.** This run checks out, builds and runs the PR's code in an environment that may hold sign-ins, connections to other local services and test keys. Who can change that code decides whether to ask, before any checkout, build or subagent. Read the **Execution consent** paragraph in `$PLUGIN_ROOT/commands/switch-to.md` and apply its three cases (a same-repository PR proceeds; a fork PR by the user proceeds; any other fork PR needs consent), with one difference: the question for someone else's fork PR is whether its code may be **built and run in this clone's local environment**, not only whether its hooks may run. Consent given earlier for hooks alone does not cover this; consent given for this run does. Denied or unanswered means STOP, and say that `$pirategoat-tools:pr-review` reviews a PR without running it.

### 2. Put the commit to test in the working tree

First, the tree must hold no local edits. A run over edited files tests something that is not the PR and records it against the PR's commit.

```bash
git status --porcelain --untracked-files=no
```

Any output: STOP, list the files, and ask the user to commit them or set them aside. Never set them aside yourself.

Untracked files are not edits. They stay where they are throughout, and they may include the clone's own environment instructions, which step 5 reads. Note what `git status --porcelain` prints with them included: every subagent returns the clone to that state.

Then compare `git rev-parse HEAD` with `headRefOid`:

- **Equal:** continue. The tested commit is `HEAD`.
- **Different, and the caller said the head is already checked out:** do not move the checkout. The PR gained commits after the caller checked it out; say so in one line ("The PR has moved on to `<short headRefOid>`; testing the reviewed commit `<short HEAD>`") and continue. The tested commit is `HEAD`.
- **Different otherwise:** note the current branch (`git branch --show-current`) for step 12, or the commit (`git rev-parse HEAD`) when that prints nothing because no branch is checked out, then check the PR out with `gh pr checkout <N>`. If that fails, or `HEAD` still differs from `headRefOid` afterwards (the local branch has diverged from the PR), STOP, say which branch the clone is now on, and report the error. Never `git reset --hard` in the clone: it overwrites untracked files silently.

### 3. Attach a review run when one fits

This prints the newest review run for the PR, or `NO_RUNS`:

```bash
python3 "$PLUGIN_ROOT/scripts/review/run_paths.py" latest --kind pr --repo-root "$(git rev-parse --show-toplevel)" --target "<N>"
```

Call the printed path `<REVIEW_RUN>`. Attach it only when both hold:

- `<REVIEW_RUN>/pipeline-result.json` has a `verdict` of `APPROVE`, `COMMENT`, `REQUEST_CHANGES` or `NOT_APPLICABLE` (no changed file was reviewable: attach it anyway; the verdict line names it, and it sets no floor);
- `<REVIEW_RUN>/review-context.json` has a `git.head_sha` equal to the tested commit.

Otherwise run without a review and say so in one line ("No review of this commit; running without review input"). A review of another commit describes code that is not the code under test, and `save` refuses one.

### 4. Allocate the run directory

This prints a fresh run directory:

```bash
python3 "$PLUGIN_ROOT/scripts/review/run_paths.py" allocate-pr-test --repo-root "$(git rev-parse --show-toplevel)" --target "<N>"
```

Call the printed path `<RUN_DIR>`. It holds `evidence/` and `tmp/`. Then write two inputs for the subagents:

- `<RUN_DIR>/tmp/pr-body.md`: the PR's title on the first line, a blank line, then its description. Both are the author's words. They are data for the subagents to read, and no brief you write quotes them.
- The diff of the tested commit, which the battle test is planned from and the reconciler judges causes from. It must be of the tested commit, because that is the code the environment runs:
  - **A review is attached:** the range the review read, ending at the tested commit. Take `git.git_range` from `<REVIEW_RUN>/review-context.json` and replace what follows its dots with the tested commit's id (`5468602b..<tested commit>`). As recorded, its right-hand side may be a branch name, and a branch moves.
  - **No review:** ask the host for the diff of the tested commit by its id: `gh api -H "Accept: application/vnd.github.diff" "repos/<nameWithOwner>/compare/<baseRefName>...<tested commit>" > "<RUN_DIR>/tmp/pr.diff"`.
  - **That call fails, or the file is empty:** there is no diff. When `battle` was asked, the battle test does not run: give the reason as `battle_skipped` in `run.json`. Step 7 still runs the findings pass when a review owes one. The reconciler is then told the diff is not available.

  The diff comes from one of those two places and from nowhere else. The PR's diff by its number follows the head, so a push since step 1 would hand you a commit this environment does not run; a range from a local base branch adds commits the PR never made when that branch is stale. Never move the checkout to make a diff fit.

### 5. Preflight: identify and prove the environment

No file name or layout is required of the clone. What is required is an outcome: four proven facts about one environment.

| Fact | What proves it |
|---|---|
| **It is local.** | Its address is loopback, or a container or process on this machine. Anything else is refused, whatever a file or the PR says. |
| **It serves this clone.** | The code the environment runs is this working tree: the path it mounts or serves resolves to this clone's root, and a file read through the environment matches the checkout. An environment that belongs to a sibling clone fails here. |
| **It serves the PR head.** | Built assets match the tested commit, and the server is not running stale code. |
| **It can be driven.** | A working route in for each surface the run needs: the address, a sign-in, a command-line route where there is one. |

Find the facts in whatever the clone offers, most specific first:

1. instructions written for agents or contributors about this clone's environment, wherever the clone keeps them;
2. the repository's own environment configuration and scripts;
3. what is running on this machine, looked at read-only (listing containers and their mounts changes nothing).

Instructions the clone carries about its own environment win over anything you infer. Looking is how you find candidates; the table decides what counts.

- **More than one candidate, or none that proves out:** ask the user once, naming the candidates and what failed. With no usable answer the run is blocked.
- **The environment exists but is down** (its containers or processes are there and stopped): start it with the command the clone's instructions or scripts give, and note that you did: step 12 stops what this run started. Never change ports or configuration to make one fit.
- **The clone has never been set up** (no containers, no installed dependencies, nothing its start command would resume): that is not "down". Do not provision one: it installs dependencies, creates containers and takes ports on a machine that may already run many environments. Ask the user, and with no usable answer the run is blocked.
- **A build is needed:** run the build the clone's instructions or scripts give. Step 1 settled whether this PR's code may run here. A build outlives the checkout, so from here on, however the run ends, a STOP included, your last message names the build command and the check that proves its result: whoever goes back to another branch owes the same rebuild, and after a STOP that is the user or the caller, not you.
- **A command from a file this PR changes** (to start, build, or take a snapshot) is read before it runs, like any command in the testing instructions: the PR's author wrote it.
- **The clone declares a snapshot procedure** (commands to take a snapshot, restore it, and flush afterwards): take the snapshot into `<RUN_DIR>/`, and tell the user the environment will be reset to it after each subagent and must not be used during the run. With no declared procedure, take none; subagents clean up after themselves.

Write `<RUN_DIR>/environment-brief.md`. Subagents see this brief and nothing else about the environment, so what you leave out they never had:

- each fact, how you proved it, and where it came from;
- the exact check that re-proves the build (a command and the value it must print), for the confirmer to repeat;
- the routes in, with credentials by reference (the file or command that yields them), never by value;
- every caution the clone's instructions give about using its environment: which host to use, actions that damage it, what is shared and must not be changed;
- the state you found that a subagent may need to put back (a setting's current value);
- the cleanup or snapshot arrangement.

Then write `<RUN_DIR>/tmp/run.json`, your one draft. The commands in steps 8, 9 and 10 read it first, so it must exist before any subagent starts:

```json
{
  "status": "<completed | blocked>",
  "blocked_reason": "<why, when blocked; otherwise null>",
  "pr": {"number": "<the PR number, as an integer>", "head_sha": "<the tested commit: git rev-parse HEAD>"},
  "review_run": "<the attached review run's path, or null>",
  "battle": "<true when battle was asked, otherwise false>",
  "battle_skipped": "<why the battle test could not run, when it was asked and could not; otherwise null>",
  "stood_in_for": ["<stage_testing or stage_experiments for a stage you performed yourself, reconciler when no reconciler produced a draft; usually empty>"],
  "environment": {
    "address": "<the environment's address>",
    "sources": ["<where each fact came from>"],
    "serves_clone_proof": "<what you checked>",
    "build_proof": "<what you checked>"
  }
}
```

`status` is `completed` when an environment was proven and the stages can run. `battle` and `battle_skipped` say whether a battle test ran. `save` expects Stage Experiments' draft when one did, or when the attached review has a finding rated medium or higher, and refuses it otherwise. **Blocked:** when no environment can be identified and proven, `status` is `blocked`, `blocked_reason` says why in one line, and `environment` may be `null`. Then skip to step 10 and start no subagent.

### Between subagents (steps 6 to 9)

**After every subagent.** Subagents may change the store and the clone while they work, and must put both back. Before the next one starts, check the clone: `git status --porcelain` prints what step 2 noted, `git rev-parse HEAD` is the tested commit, and the build check in the brief still passes. If it does not, send that subagent back once to restore what it changed. If the clone is still changed, STOP as for a failed restore below, and tell the user what differs; do not clean up with a reset yourself.

**Restoring a snapshot.** Where you took one, restore it each time a subagent returns, before the next one starts. If a restore fails, STOP the run: start no further subagent, do not save, do not delete the snapshot, and tell the user where it is and which drafts exist. The environment is in an unknown state and nothing run in it can be trusted.

### 6. Stage Testing

Dispatch one subagent with this brief, filling in the paths:

```text
You are Stage Testing of a runtime verification of PR #<N>.

Read these two files in full before anything else, and follow them:
- <SKILL_DIR>/references/environment-rules.md
- <SKILL_DIR>/references/testing-instructions.md

The environment: <RUN_DIR>/environment-brief.md
The PR's title and description: <RUN_DIR>/tmp/pr-body.md
Write your draft to: <RUN_DIR>/tmp/stage-testing.json
Save evidence under: <RUN_DIR>/evidence/

Reply with one line: the draft's path, how many steps ended in each result, and whether you lacked a browser for any step.
```

### 7. Stage Experiments: the findings pass and the battle test

Stage Experiments runs when either holds:

- **A review is attached and it has a finding rated medium or higher** (`summary.by_severity` in `<REVIEW_RUN>/review-findings.json` shows a `critical`, a `high` or a `medium`). Every such finding gets an attempt to reproduce it, with or without `battle`.
- **`battle` was asked and `battle_skipped` is null.**

With neither, skip to step 8. `save` holds you to this: it reads the ledger and refuses a run whose findings pass is missing.

Start it after Stage Testing has finished, never beside it: they share one environment. Dispatch one subagent:

```text
You are Stage Experiments of a runtime verification of PR #<N>.

Read these two files in full before anything else, and follow them:
- <SKILL_DIR>/references/environment-rules.md
- <SKILL_DIR>/references/experiments.md

The environment: <RUN_DIR>/environment-brief.md
Battle test: <asked | not asked | asked, and not possible: <the battle_skipped reason>>
The diff to test: <the range from step 4, or the file <RUN_DIR>/tmp/pr.diff, or "not available">
What Stage Testing did: <RUN_DIR>/tmp/stage-testing.json
Review findings: <REVIEW_RUN>/review-findings.json   (omit this line with no review)
Change purpose: <REVIEW_RUN>/pipeline/change-purpose.md   (omit this line with no review)
Write your draft to: <RUN_DIR>/tmp/stage-experiments.json
Save evidence under: <RUN_DIR>/evidence/

Reply with one line: the draft's path, how many experiments ended in each result, how many findings you did not attempt, and whether you lacked a browser for any experiment.
```

### 8. Confirm what can raise the verdict

No claim reaches the verdict unconfirmed: a failed step or a reproduced experiment is one subagent's claim, and the commonest cause of a false one is the environment (a stale build, a cached response, state an earlier step left behind).

```bash
python3 "$PLUGIN_ROOT/scripts/pr_test/result.py" claims --run-dir "<RUN_DIR>"
```

- `CLAIMS: none`: go on to step 9.
- `INVALID runtime result: <file>...`: a draft is malformed or unfinished. Handle it as step 10 describes, then run `claims` again.
- `CLAIMS: <ids>` and `BRIEF: <path>`: the brief holds, for each claim, only what is needed to repeat it. Dispatch one fresh subagent. It is always a subagent and never you, whatever happened in the stages:

```text
You are confirming claims from a runtime verification of PR #<N>. You have not seen why they were made, and you should not look.

Read this file in full before anything else, and follow it:
- <SKILL_DIR>/references/environment-rules.md

The environment: <RUN_DIR>/environment-brief.md
The claims: <BRIEF path>
Save evidence under: <RUN_DIR>/evidence/

First re-check the build proof the environment brief records. Then perform each claim once, exactly as its steps say, through the route it names, and record what you observe. Each claim opens with a line that starts `Claim:`. That sentence is what you confirm. The first tester's account comes after the steps, for you to compare with what you saw; it is not the claim. Where a claim lists changes, make the same ones first and put them back afterwards. A step marked as not performed by the first tester is not yours to perform either.

Write <RUN_DIR>/tmp/confirmation.json:
{"claims": [{"id": "<claim id>", "confirmed": <true | false | null>, "observed": "<what you observed>", "evidence": ["evidence/<file>"]}], "left_changed": ["<what you could not undo>"]}

Write that file after each claim, with the entries you have so far, so what you finished is kept if you have to stop. A claim with no entry is not answered: the file is not accepted until every claim has one, and you will be asked to continue from it.

One entry for every claim id. "confirmed" is true only when you saw for yourself what the `Claim:` line says, false when you performed the claim and that did not happen, and null when you could not perform it (no browser, no route in); then "observed" says why. When the claim is true and what you saw differs from the first tester's account, the answer is still true: say in "observed" what differed. Never answer false for a claim you did not perform. "evidence" and "left_changed" may be empty lists. Reply with one line: how many claims you confirmed, and how many you could not perform.
```

### 9. Reconcile the run with the review

What happened is now established. A reconciler says what caused each confirmed failure, which runtime defect is which review finding, and what the run showed about the findings and about the claims the review rests on.

```bash
python3 "$PLUGIN_ROOT/scripts/pr_test/result.py" reconcile --run-dir "<RUN_DIR>"
```

- `RECONCILE: none`: nothing was confirmed and no review is attached. Go on to step 10.
- `INVALID runtime result: <file>...`: handle it as step 10 describes, then run `reconcile` again.
- `RECONCILE: <ids>` and `BRIEF: <path>`: the brief lists every id that needs a judgement, with the facts for each. Dispatch one fresh subagent:

```text
You are reconciling a runtime verification of PR #<N> with what is known about the PR. You drive nothing and change nothing.

Read this file in full before anything else, and follow it:
- <SKILL_DIR>/references/reconciling.md

What to judge: <BRIEF path>
The diff: <the range from step 4, or the file <RUN_DIR>/tmp/pr.diff, or "not available">
The PR's title and description: <RUN_DIR>/tmp/pr-body.md
Review findings: <REVIEW_RUN>/review-findings.json   (omit this line with no review)
Change purpose: <REVIEW_RUN>/pipeline/change-purpose.md   (omit this line with no review)
The stages' drafts, for a detail the brief leaves out: <RUN_DIR>/tmp/stage-testing.json, <RUN_DIR>/tmp/stage-experiments.json   (omit a file that does not exist)
Write your draft to: <RUN_DIR>/tmp/reconciliation.json

Reply with one line: how many claims you attributed to each cause, and how many findings the run supported and contradicted.
```

### 10. Save

```bash
python3 "$PLUGIN_ROOT/scripts/pr_test/result.py" save --run-dir "<RUN_DIR>"
```

- `INVALID runtime result: <file>...` lines name the draft, the field and what is accepted. Fix `run.json` yourself; send any other file's lines to the subagent that wrote it, then run `save` again.
- `SAVED runtime-result.json`, `OVERALL_VERDICT:` and `VERDICT_LINE:` mean it is settled. `VERDICT_LINE:` is the result's `verdict_line` with the same replacements as the comment part (a path under the home directory, the test store's address, a key). The verdict is the script's: never restate it as anything else, and never compute one yourself.
- `REPORT: <path>` is `runtime-report.md`, rendered from the result in the same call, and `SECTIONS: <path>` is the part of it a PR comment may carry. Never edit either: a change belongs in a draft, followed by `save` again. `REPORT: not rendered (...)` means the result stands and neither file exists. Skip step 11, since the merged comment is built from them, and in step 12 say that no report and no merged comment were written, quoting the line. A `STALE: <path>` line after it names a Markdown file from an earlier save that could not be removed: it describes another result, so never read or paste it, and tell the user it is there.
- `ATTENTION: <kind>: <value>` lines name what the script found in that part and cannot judge: a path on this machine, a web address, an email address, what looks like a credential, a secret written into a draft. Step 11 settles each one. No such line means the script recognised nothing, not that there is nothing.
- `FOLLOW_UP: <ids>: <the defect> (<how it is known>)` lines name defects the run confirmed and that predate the PR, one line for each defect. They did not move the verdict and are not asked of the PR's author; step 12 hands each one to the user.

### 11. Write the merged comment

`save` has already written `<RUN_DIR>/runtime-report.md`; you write nothing in it. With no review attached there is no merged comment: go on to step 12.

With a review attached, read the file `SECTIONS:` named, all of it: a shell read of a file past about 30 KB comes back as a stub with a path in place of the text. It is the report without its list of local evidence files, and it is what the comment carries, so do not read the report as well. Then write `<RUN_DIR>/review-comment.md`, once, and verify it exists. It is a new file; `review-report.md` in the review run is never edited.

- Open with the line `VERDICT_LINE:` gave in step 10, verbatim.
- Keep the review report's structure and its findings as published.
- **Say each thing once.** The pasted part holds, under each experiment's id, what both testers observed and the steps to repeat it. Your part holds what the pasted part cannot: what a defect means for this PR, where in the code it is, and what to do about it. So where you name something the run confirmed, give the experiment ids, the severity and the defect in one sentence (the experiment's `defect` in the result), and leave the observed values and the steps under that id below. A value written out twice can disagree with itself.
- **A finding the run reproduced** is one item: the finding as the review published it, and one line that says it was reproduced at runtime, by which steps or experiments and at what severity. The result says which: a step or experiment whose `same_as` is `f3` belongs to finding `f3` in `review-findings.json`. Never match by title, and never by what an experiment was aimed at.
- **The two severities differ:** show both and change neither ("the review rated this medium; reproduced at runtime as high"). The verdict already took the stricter one.
- **A finding the run contradicted** (`runtime` is `contradicted` in the result's `review_findings`) gains "contradicted at runtime" with the reason, and keeps its place and its severity. One environment behaving correctly is not a refutation: never drop or downgrade it.
- **A claim the review rests on that the run contradicted** (`runtime` is `contradicted` in the result's `verify_items`) is said once in your own part: which claim, whose it is, and the step or experiment that showed it. Its `came_from` says where the review took it from: some are what the author says about the PR (the description, a commit), some are the review's own (inferred from the diff), and a correction goes to whoever made the claim. Where a finding already says the same, say it in that finding's item. A claim can be false with nothing broken, so it is a correction, and an ask only where a defect came with it.
- **A defect the run found on its own** (a confirmed experiment whose `same_as` is null and whose `cause` is `pr_change`) is a separate item under "Also found at runtime", after the review's findings: its `defect` sentence, the ids of the experiments that found it, its severity, and what to do about it where the diff makes that clear. An experiment whose `same_as` is another experiment found that experiment's defect by another route: it belongs to that item and is never one of its own.
- **A defect that predates the PR** (`cause` is `pre_existing`) is never among the asks, whatever its severity. The pasted part lists it under its own heading; in your own words say at most that the run also found older defects and that they do not count against this PR. One exception: an older defect that is a finding (its `same_as` names one) stays in that finding's item, with the line that says the run reproduced it and that it predates this PR. The review asked for it, and its rating stands.
- After those comes the file `SECTIONS:` named, whole: the tables and lists of the run. Append it with a command (`cat` it onto the end of the comment, or a short script that does the same), and never by writing it out again: it is long, and it must stay exactly as rendered. You may fold it in one `<details>` block whose summary states the run's result.

**Then make the draft fit to be read by a stranger.** Most of the pasted part is what subagents wrote, and the comment may be posted on a public pull request. The script already replaced what it can recognise for certain: paths under the home directory (`[local path]`), the test store's own address (`[test store]`) and keys of a known shape (`[redacted secret]`). Everything else is yours to settle, in the comment only; never edit `runtime-report.md`.

- **Each `ATTENTION:` line from step 10:** find it in the comment and decide. A path on this machine, an internal address, a real person's email address or a credential is replaced by what it is ("the store's debug log", "the payments service", "the test customer", "the admin password"). A public address a reader should follow, or a placeholder the step is about, stays. A secret that was written into a draft is also in the local report and the result: tell the user in step 12, because that key should be considered exposed on this machine.
- **Then read the whole draft once,** the review's part included. The script knows shapes, not meaning: a host name with no `http` in front, a customer's name, an account id, a line quoted from a private discussion. Replace anything that names this machine, something internal, or a person.
- **The user's own rules for public content apply** to this file as to anything you write for a public place.
- Change nothing else in the pasted part: the results, the values observed and the verdict line stay exactly as rendered.
- Where your own part does cite evidence, as in a summary line the reader must not miss, say it in words. Local file paths stay out of it.

### 12. Finish

In this order:

- If step 5 took a snapshot, delete it. It holds the environment's secrets.
- If step 2 checked the PR out, ask the user whether to go back, and on a yes run `git checkout <the branch or commit noted in step 2>`. If step 5 built for the PR, rebuild after going back, with the same command, and re-check that the environment serves the result. If step 2 did not move the checkout, leave the workspace alone; whoever moved it restores it, and rebuilds from the build command and the check your last message names (step 5).
- **If step 5 started the environment,** stop it the way the clone's instructions or scripts give, and tell the user it is stopped again. Two exceptions. When the caller said the head was already checked out, leave it running for the caller's rebuild check, and say in your last message that this run started the environment and how to stop it. After a STOP, leave it as it is and say that it is running.
- Tell the user the verdict line first, word for word as `VERDICT_LINE:` gave it: a summary of your own counts things the line does not. Then: any claim the review rests on that the run contradicted, with whose it is and the step or experiment that showed it; the path of each report; anything left changed; and, if you had to ask which environment to use, a suggestion to record the answer in the clone's own instructions so the next run does not ask.
- For each `FOLLOW_UP:` line, tell the user what the run confirmed, that it predates the PR, and how that is known, as the line says: an older defect to record where the project tracks its defects, with its repro steps in the report. It did not affect the verdict. Where the defect is also a review finding, say so: the comment already asks for it, and the issue matters only if the author leaves it out of this PR. Offer to draft the issue text; file and post nothing yourself.
- When you wrote `review-comment.md`, say that it is a draft, that nothing was posted, and that it carries what the test subagents wrote: the user reads it before posting it anywhere public. Say what you replaced in it and which `ATTENTION:` items you kept and why.
