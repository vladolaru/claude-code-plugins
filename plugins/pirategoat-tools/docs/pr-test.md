# Runtime verification (`/pr-test`)

Read this before changing `/pr-test`, `/pr-review-and-test`, the `verifying-prs-at-runtime` skill, or anything under `scripts/pr_test/`. The skill carries the run-time instructions; this document carries why it is built this way, so you can see which decision a change is about to undo.

## Shape

```
/pr-review-and-test [PR] [battle]            (chain: holds no logic of either)
  ├─ /pr-review ...                        unchanged; runs to PIPELINE COMPLETE
  └─ /pr-test [PR] [battle]                (entry point: parses arguments)
      └─ skills/verifying-prs-at-runtime/SKILL.md      the whole procedure
          ├─ run_paths.py allocate-pr-test             run directory
          ├─ preflight                                 environment-brief.md
          ├─ Stage Testing   subagent → tmp/stage-testing.json
          ├─ Stage Experiments   subagent → tmp/stage-experiments.json   (findings pass; battle test with `battle`)
          ├─ result.py claims → confirmer subagent → tmp/confirmation.json
          ├─ result.py reconcile → reconciler subagent → tmp/reconciliation.json
          ├─ result.py save                            runtime-result.json
          │                                             runtime-report.md, rendered from it
          └─ the orchestrator writes review-comment.md  (only with a review)
```

## Why it runs after the review pipeline and not inside it

- **Shared services are read-only during a review.** The reviewer protocol forbids changing the database or containers while reviewers probe in parallel. A runtime run creates orders and flips settings.
- **Reviewers time out at 20 minutes** (`DEFAULT_AGENT_TIMEOUT`), and step 8 stops anything slower. A browser-driven run is slower.
- **A registry reviewer lands in the manifest and the telemetry by construction.** This work records no telemetry, on purpose.
- **Stage Experiments' best input is the settled ledger,** which exists only after step 10 has applied the critic's adjustments.

`/pr-review-and-test` therefore runs `/pr-review` to completion first, step 12 included. `pipeline.py` calls `telemetry.finalize()` at the last active step, which is step 12 in an interactive run, so the chain must not hold that call back: doing so would put the runtime work inside the review's recorded duration. The chain changes one thing only: it answers step 12's restore question with "not yet" and asks it again at its own end.

## Who decides what

Agents judge facts; a second agent confirms every fact that can raise the verdict; a third says how the run and the review fit together; a script does the arithmetic.

- **Stages claim.** Stage Testing says a step failed. Stage Experiments says an experiment showed a defect, and how severe it is. Neither says whose defect it is. Stage Experiments once could, by recording `pre_existing`; such an experiment was never repeated and nothing later could cite it, so in the first full live run the review's only medium finding was reproduced with a real payment and reported as "not exercised". It also let one subagent excuse the PR alone. Every defect is now `reproduced`, confirmed, and then given a cause by the reconciler.
- **The confirmer repeats.** One fresh subagent gets only what is needed to repeat each claim: the steps and the claimed observation, written by `result.py claims`. It never sees a hypothesis or a method. A claim that does not recur stays in the result with both observations and counts nowhere. This exists because the commonest cause of a false failure is the environment (a stale build, a cached response, leftover state), and one subagent's word would otherwise reach the verdict unchecked.
- **`result.py save` settles.** It refuses a failed step or reproduced experiment with no confirmation, refuses a review that read a different commit from the one tested, counts only confirmed claims, and takes the strictest of three values: the review's published verdict (or `COMMENT` with no review), `REQUEST_CHANGES` for a confirmed failed step the PR's change caused, and the review's own ladder (`verdict_rules.verdict_for_counts()` and `publish_verdict()`) run once over the union of the review's findings and the confirmed defects of this PR, described under "One verdict over the union" below. It holds no threshold of its own, so a ladder change moves both verdicts together. A battle test that was asked for must leave Stage Experiments' draft or a recorded reason it could not run; a missing draft is refused, since the draft's presence was once the only sign the stage had run. Every field of a draft is required, the ones that may be null included: a key left out once read as null and crashed the save where the result was built.

Nothing lowers the review's verdict, and a run with no review never approves.

A review that published `NOT_APPLICABLE` (no changed file was reviewable) is attached and named in the verdict line, but sets no floor: the run settles as if no review were attached.

**A claim has three answers.** `confirmed` is true when the confirmer saw the claimed behavior, false when it repeated the claim and did not, and null when nobody independent could repeat it. A null claim cannot request changes, because nobody confirmed it, and it keeps the run from approving, because nobody ruled it out: the overall verdict is at least `COMMENT`. The report lists null claims apart from the ones that did not recur.

**The claim is one sentence.** A reproduced experiment states its defect in one sentence (`defect`), and that sentence is what the confirmer is asked to confirm: `claims.md` puts it on a `Claim:` line before the steps and the first tester's whole observation after them, as an account to compare with. Until 2026-12-03 the brief handed over the observation as the claim. In a run on WooPayments #12524 the confirmer saw the harm the first tester had claimed (no payment method listed, the same message in the console) and answered `false`, because the page showed a notice where the account described grey placeholders. A confirmed older defect lost its cause, its severity and its place in the follow-up list. The sentence also titles the defect in the report, in the follow-up list and on the `FOLLOW_UP:` line, in place of the experiment's `target`: for an experiment aimed at a claim the target is the author's own sentence, so a follow-up entry read as the opposite of what was found. A failed step's brief also carries the scenarios before its own: instructions put the setup in a scenario of its own and say "repeat steps 3 and 4" in a later one (both are in the recorded runs), and a confirmer handed only the failing scenario could not have reached the failure, which would then have counted as not repeated.

The verdict line both reports open with says what ran as well as what went wrong ("5 of 6 steps passed, 1 failed; none of 4 experiments reproduced a defect of this PR"). An earlier form said only "nothing failed or reproduced", which read as a clean result over a run that had judged nothing.

When Stage Testing or Stage Experiments returns no draft twice, or reports it had no browser, the orchestrator performs that stage's brief itself, and the report says so.

**The orchestrator never stands in for the confirmer.** An earlier version let it, working "from the claims brief alone". But it wrote the briefs and may have performed a stage itself, so it would have confirmed claims it already believed, and a run could request changes on its own word. When no confirmer produces a draft, the orchestrator records every claim as null. The cost is real and accepted: on a host whose subagents cannot drive a browser, a failed browser step can never be confirmed, so it can never request changes there; it shows as an open question instead.

## One result from two halves

A review-and-test run first ended in two results side by side, and four things fell between them:

- **The verdict was settled per half, and the review's ladder counts.** Five mediums request changes. Three from the review and two new ones from the run each said `COMMENT`.
- **Runtime claims were replayed, never judged.** A confirmed failed step requested changes whether the PR, a wrong value in the instructions, the environment or an older bug caused it.
- **Runtime evidence never met a finding.** Nobody said whether a held experiment had tested the finding it was aimed at.
- **Nothing said what was only read.** A PR whose instructions test a trivial path read "6 of 6 passed".

The reconciler closes them. It is a fourth subagent that drives nothing: it reads the diff, the drafts, the confirmation and, with a review attached, the ledger and the change purpose, and it writes judgements from fixed vocabularies, each keyed by an id. `result.py reconcile` lists the ids, as `claims` does for the confirmer, and `save` refuses a judgement that contradicts the facts: a finding is `supported` exactly when a confirmed claim names it, and a `contradicted` finding must cite a passed step or a held experiment.

**One verdict over the union.** The review's own ladder (`derive_review_state()`, so the advisory channel is honored) runs once over every ledger finding, at the stricter of its severity and that of a confirmed defect that is the same issue, plus every confirmed defect that is no finding. A finding the run showed to do harm stops being advisory. One shown at `info`, true and harming nobody, moves nothing: it keeps its channel and its severity, because a repository that marked a rule as non-gating is not overruled by seeing the behaviour it describes do no harm. One case leaves findings out: a review whose critic escalated published `COMMENT` over a stricter ledger, so it set its findings aside, and they enter the union only where the run showed them. Laddered again in full, such a ledger once gave `REQUEST_CHANGES` overall with every step passed and nothing reproduced.

**Cause gates the verdict.** Only a failure the PR's change caused requests changes. What happens to the others depends on the cause:

- **A defect that predates the PR moves nothing.** That was the maintainer's rule from the first design, and it holds whatever the defect's severity. It is not ignored either: the report lists it under its own heading with its repro steps, `save` prints a `FOLLOW_UP:` line for it, and the run's closing message hands it to the user to record where the project tracks its defects. It is never among what is asked of the PR's author.
- **A step that failed because of the instructions or the environment keeps the run from approving.** Two testers saw it fail and it judged nothing about the PR, so the verdict is at least `COMMENT`.

For a few hours on 2026-12-03, between two unreleased commits, an older defect also kept a run from approving. A side review of the first design had pointed out that an approval could stand over a failure two testers saw, on one agent's unchecked label, and every confirmed claim attributed elsewhere was floored at `COMMENT`. When Stage Experiments then stopped filing defects as pre-existing, every older defect became such a claim, and the earlier rule was reversed without anyone deciding it; a second side review caught that. The floor now covers the instructions and the environment only. The cost is known: a reconciler that wrongly calls a defect older excuses the PR altogether, so its rules require it to show from the diff that the cause is untouched, and to say `pr_change` when it cannot.

**The verdict counts defects, not experiments.** The reconciler's `same_as` names the finding a claim is, or the first confirmed experiment that found the same defect. Experiments with one cause and one such key are one defect, at the strictest severity any of them found, and that is what enters the union and the verdict line ("7 of 11 experiments reproduced 4 defects of this PR (2 medium, 2 low)"). Until 2026-12-03 every confirmed experiment with no finding was its own entry. A run on WooCommerce #71657 confirmed five medium experiments that were two defects; both were review findings, so the verdict was right, but five runtime-only mediums on one defect would have reached the ladder's count for requesting changes, and the line said "5 medium" beside COMMENT. The first experiment is named, never a chain, and both share a cause; `save` refuses anything else. A failed step is never grouped: it requests changes by its own rule and is not in the union. With no reconciler every confirmed experiment stays apart, which is the stricter reading.

**How an older defect is known is recorded.** The reconciler drives nothing, so "the same steps would fail on the base branch" is usually a reading of the code. A replay of one live run showed what that is worth: on the wording of the day, two reconcilers called a claim older than the PR where the live reconciler had said the PR caused it, and each said in its reply, not in its draft, that nobody had run the base. So a `pre_existing` claim carries a `basis`: `run` when a tester's observation shows the failure with the PR's change out of the way (Stage Experiments may revert the PR's hunk, repeat the steps and put it back), `read` otherwise. The verdict does not use it. The follow-up section and the `FOLLOW_UP:` line say which it was, so whoever records the defect knows how far to trust the label.

**Nothing the run shows lowers a finding.** A contradicted finding keeps its place and its severity and is flagged with the evidence. One environment behaving correctly is weak proof of absence.

**A claim can be false with nothing broken.** A claim the review rests on (a Verify item of its change purpose) is `contradicted` by any step or experiment that shows otherwise, not only by a defect. These were called "the PR's claims" until a live run contradicted one that was the review's own: some are what the author says about the PR, some the review adds. Each carries where the review took it from, as `came_from`, into the reconciler's brief, the result and the report, so a correction can go to whoever made the claim. The review calls that the item's source; the runtime result does not, because an experiment's `source` already means what the experiment was aimed at. In the first live run the PR said notes written outside the shopper's request were unchanged; an experiment showed they had changed, for the better, and was recorded as held; the status table said "supported" while the comment's prose said the claim was inaccurate.

**Nobody picks a cause in the reconciler's place.** When no reconciler produces a draft, the orchestrator says so in `run.json` and writes no draft; `save` records the plain reading itself (every confirmed claim is the PR's, nothing was exercised) and refuses a reconciliation draft beside that entry. One link in that reading is a fact and no judgement: a confirmed experiment planned from a finding is that finding, shown. Counted apart, three medium findings and their three experiments were six mediums, and a review that had commented asked for changes. Until 2026-12-03 the orchestrator typed that draft out and `save` checked it value by value: a fixed content went through instructions, hand-written JSON and a validator.

## The findings pass

A finding is a precise hypothesis: a condition and a predicted failure. Reproducing it turns a reviewer's suspicion into steps the author can repeat, and failing to reproduce it is the one false-positive signal a review cannot produce by reading. At first a finding was tried by running only when `battle` was asked, and then it competed with exploration inside a ceiling of twelve experiments, so an ordinary review-and-test left the reconciler little to say beyond "not exercised".

**An experiment on a finding answers the finding, not "is anything harmed".** A finding may predict no harm: a route left out of a list, with no way found to misuse it. On a private PR a tester sent such a finding's exact input, saw what it describes, and recorded `held`, because nothing was harmed. No status fit after that: `supported` needs a confirmed claim, `contradicted` says the finding is wrong, and the report said "not exercised" of a finding the run had exercised. The experiment is now `reproduced` whenever the product does what the finding says, rated by the tester (`info` when nobody is harmed), so it is repeated and can be cited. The verdict takes the stricter of the two severities, as for any reproduced finding, and an `info` rating moves nothing (below).

Stage Experiments now has two parts and one draft. The findings pass plans one experiment for every finding rated `critical`, `high` or `medium`, sourced from that finding, and lists a finding running cannot show in `findings_not_attempted` with the reason. It has no ceiling. The battle test is what `battle` adds: further experiments from lower-rated findings, the PR's claims, the edges of Stage Testing and unreached changed code.

**The battle test has no fixed number of experiments.** It had a ceiling of twelve, chosen without evidence. Three live runs supplied some: two stopped at nine, skipping one experiment "for time" and one as the "same branch" as another, which the orchestrator later judged the more important of the two; one reached twelve and dropped two cheap experiments. A fixed number fit neither. Stage Experiments now plans every experiment worth making, in order of likely damage, and a skipped one needs one of three reasons that `save` checks: it cannot be run, it is outside what the PR changes, or another step or experiment already shows it, named by id. A skipped experiment that names another step or experiment must name one that ran: a step that was skipped or an experiment that could not run shows nothing. An experiment not reached stays in the draft as `pending`, which `save` refuses, so an unfinished plan cannot pass for an answer.

`save` reads the ledger and holds Stage Experiments to the pass: its draft is required when the review has such a finding, every such finding is tried in an experiment or listed and never both, and without a battle test every experiment comes from a finding. `run.json` does not say whether the pass ran, because the ledger decides what is owed and the orchestrator is not trusted to remember.

Lows are left to the battle test. They cannot move the verdict unless the run shows them worse than rated, and they are usually most of a ledger.

## Who writes the reports

The reconciler judges; these three write what a person reads:

- **`report.py` renders `runtime-report.md`** from `runtime-result.json`, in the same `save` call. The orchestrator used to author it, and nothing would have noticed a dropped step, a misquoted verdict line or a table broken by a PR author's text. Every value from a draft is folded onto one line, and a table cell has its pipes escaped. If rendering or writing fails, both Markdown files are removed and the result stands, so no report from an earlier save can sit beside a newer result.
- **`save` also writes `tmp/runtime-sections.md`,** the part of the report a PR comment may carry: everything between the environment and the evidence. Its layout names no address and no evidence file, but most of its text is what subagents wrote, and free text can name anything. An earlier version of this page, and of the skill, said the part "names no local path"; that was true of the layout only. So there are three layers, and none is a guarantee. Subagents are told their words may be published. The script replaces what it can recognise for certain (a path under the home directory, the test store's own address, a key of a known shape) and prints an `ATTENTION:` line for what it can only suspect (another path on the machine, a web address, an email address, a credential in a sentence), because those cannot be told from what a step is legitimately about. The orchestrator settles each line, reads the whole draft, and tells the user the draft is unposted and must be read before it goes anywhere public.
- **The orchestrator writes `review-comment.md`,** the one file that needs judgement, by rules that follow the reconciler's judgements in the result: a reproduced finding is one item, matched by `same_as`; two differing severities are both shown; a contradicted finding keeps its place and its severity; a defect that is no finding is a separate item. It says each thing once. The pasted sections hold what both testers observed and the steps, under each experiment's id; the orchestrator's part names a confirmed defect by its ids, its severity and its one sentence, and adds what the sections cannot (what it means, where the code is, what to do). Until 2026-12-03 the rule was "one item with the repro steps attached", so every reproduced finding carried its observation and steps twice: in three live drafts a confirmed defect cost 2.7 to 4 KB in the pasted part and about a third as much again in the written one. The draft is reshaped before it is posted, so this is about one source for each fact, not about length.

Nothing checks the merged comment against the result.

## The working tree is never set aside

The run stops on local edits to tracked files and never stashes. The review pipeline's `workspace_setup.py` was the first choice for the checkout and was dropped: it stashes untracked files too, and a clone's own environment instructions are often untracked, so the stash would have removed them just before preflight read them. The skill checks the PR out with `gh pr checkout` and leaves untracked files where they are.

In the chain the review has already checked the PR out, and the skill is told so. It then tests that commit even if the PR has gained commits since, so the review and the run describe the same code. The review does stash, untracked files included, and the chain holds that stash until its end. So the chain looks before the review starts: when `git status --porcelain` prints anything, it shows the list and asks whether to go on, because a file the environment reads would be gone while the PR runs. Files git ignores are never stashed, which is why live runs on clones that ignore their environment files did not show this.

**The diff is asked for by the tested commit's id.** With a review attached it is the review's own range. Without one, the skill asks the host to compare the base branch with the tested commit. It never asks for the PR's diff by number: that follows the PR's head, so it was wrong whenever an older commit was under test, and also when a push landed between the PR lookup and the diff request. If the call fails, the battle test is skipped with a recorded reason and the reconciler is told there is no diff. It works for fork PRs, checked against two in a public repository.

**Whoever moved the checkout rebuilds after going back.** A build outlives the checkout. `/pr-test` rebuilds when it restores the workspace itself; in the chain it hands the build command and its check to the chain, which restores and then rebuilds. The handoff is a rule from the moment of the build, not a line in the finish step: a STOP after the build (a failed snapshot restore, for one) skips the finish step, and the chain still restores the checkout. An environment the run started is stopped again at the end, by whoever does the last rebuild check against it; after a STOP it is left as it is and the user is told it is running.

## Consent comes first

The run checks out, builds and drives the PR's code in an environment that may hold sign-ins, connections to other local services and test keys. Step 1 of the skill applies `/switch-to`'s **Execution consent** rule by reference, as `/pr-branch-update` does: a same-repository PR and the user's own fork PR proceed, and anyone else's fork PR needs a yes. The question is wider than the one `/switch-to` asks, because here the code is built and run, not only checked out. `/pr-review-and-test` asks before the review starts, so a denial costs nothing.

Typing the command is consent to run a PR the user could already be running; it is not consent to run a stranger's code. An earlier draft of the design treated it as both.

## The environment is identified, not declared

The skill requires no file name and no layout from the reviewed clone. Preflight must prove four facts about one environment: it is local, it serves this clone, it serves the PR head, and it can be driven. The facts may come from the clone's own instructions, its environment configuration, or a read-only look at what is running; the proofs, not the source, decide what counts. "Serves this clone" is what stops a run from testing a sibling clone's environment that happens to be up.

A clone's instructions about its own environment win over anything inferred, which is how a maintainer's own convention keeps working without the plugin naming it. `tests/pr_test/test_skill_contract.py` fails if a skill file starts naming an environment document.

## What a subagent may change

Anything local that it can put back: store settings and data, extensions and themes, throwaway code in the environment, and the clone itself. The first rules forbade any edit to the clone and said nothing about code or settings in the store. Three live runs read that three ways. One refused to add a file to the store and fell back to calling internal methods, which shows what the code does and not that a user can get there. One added throwaway plugins inside the container and got its evidence from real screens. One skipped an experiment because it "needs a store setting change", which the rules had always allowed. The reading decided how strong the evidence was, so the rules now say it, and the maintainer's ruling was to allow more, not less: it is local code, and the battle test should not be limited without need.

The price is stated in the same place. A subagent notes what it found, puts it back, checks that it did (for the clone, `git status --porcelain` and `HEAD`), and records what it changed. Each experiment carries a `route` (the UI, the API, the command line, or a code-level probe) and a `changes` list; the second tester gets both and sets up the same; the report shows both. The orchestrator checks the clone after every subagent and stops if it is not as it was.

What stays out of bounds: remote hosts and other environments, recreating or resetting the environment itself, anything the clone's own cautions forbid, and the checkout's history (no commit, stash, branch switch or reset).

## State: cleanup by default, snapshot by declaration

Every subagent removes what it created through the product's own means and lists what it could not undo. The plugin holds no export or restore logic, for two reasons found when this was designed: setups differ (a CLI inside a Compose container in one clone, wp-env in another), and a database restore is not a full baseline for a connected environment, because the services the environment talks to keep whatever the run created.

A snapshot is used only where the clone's instructions declare the commands to take one, restore it and flush afterwards. The orchestrator then restores it after each subagent. Stage Experiments runs without a snapshot too.

## Run layout

Runtime runs live in a sibling tree of `reviews/`, so nothing that walks review runs sees one, and the review `KINDS` are unchanged:

```text
~/.pirategoat-tools/pr-tests/<safe-repo>/<safe-target>/runs/<run-id>/
├── environment-brief.md     # preflight's proven facts, handed to every subagent
├── runtime-result.json      # schema 2; written only by result.py save
├── runtime-report.md        # rendered from the result by result.py save
├── review-comment.md        # merged PR comment draft; only with an attached review
├── evidence/                # screenshots, request logs, command output
└── tmp/                     # the five drafts, claims.md, reconcile.md, runtime-sections.md, pr-body.md, scratch
```

`run_paths.py` allocates it (`allocate-pr-test`, newest ten kept) and owns the four root filenames in `PR_TEST_ARTIFACTS`. `result.py` owns the draft filenames in `DRAFT_FILES`. A run directory is created `0700`: it holds screenshots and request logs from signed-in sessions and, where the clone declares a snapshot, the environment's secrets. Review runs keep the umask's mode.

## What is deliberately absent

- **Telemetry.** Nothing here imports the telemetry modules or the manifest builders; `tests/pr_test/test_no_telemetry.py` loads the module in a fresh interpreter and fails if one arrives, directly or through an import.
- **The bot.** pirategoat-bot runs the review through its own prompt and never names these commands. Nothing here is part of the cross-repo contract.
- **A path back into the review.** Runtime results do not reach the reconciliator, the critic or the ledger. The merged comment is a new file written beside the review's report, which is never edited. Feeding runtime results into reconciliation is the natural next step once runs show how often they would have changed the review; it is a pipeline change with schema and bot-contract weight, and was left out for that reason.
- **Derived test plans.** A PR with no usable testing instructions ends Stage Testing with an instruction defect. Exploring beyond what the author wrote is Stage Experiments' job.

## What subagents are handed

Measured in three live runs (2026-12-03): a subagent starts at 53 to 61 thousand tokens of the host's own context and reads 2 to 4 thousand tokens of this skill's instructions, against a peak of 87 to 209 thousand. The instructions are not where its context goes; the data it is handed and its own output are. So the references say what to read in the large files and nothing is trimmed from the rules to save tokens.

- **The review's ledger** is 40 to 44 KB and its `findings` list about a quarter of that. Stage Experiments and the reconciler are told to read that list only. One live Stage Experiments read all of it.
- **The stages' drafts** repeat what the reconciler's brief already holds, so the brief comes first and a draft is opened for a missing detail.
- **Drafts are written first.** Every live stage wrote its draft in its last calls. Stage Experiments' plan became the first version of its draft, and in the next three runs it wrote that plan first every time, while Stage Testing and the confirmer, told only to write early, wrote their one draft last in five cases of six. So all three now start from a draft that lists everything as not reached.
- **An unfinished draft is refused.** Written first, a draft exists even when its tester stopped halfway. Had an unreached entry carried an ordinary result it would have been an answer: a step nobody judged can sit under an approval, and a claim nobody could repeat holds the verdict at COMMENT where a confirmed one requests changes. The rule that dispatches a tester again used to fire only when there was no draft. So a step or an experiment starts with the result `pending`, which is no answer, and the second tester adds a claim's entry when it has performed it. `claims`, `reconcile` and `save` refuse a draft with a `pending` entry or a claim with no entry, name what is left, and say to dispatch once more and what to do if that does not finish it. For a few hours the mark was the words "not reached yet" in `observed`, matched as text; a result value cannot be reworded past the check.
- **A screenshot is saved where the browser allows and then moved.** Seven of seven subagents that saved one were first refused the path under `evidence/`.
- **The diff range ends at the tested commit's id.** The review records its range with a branch name on the right in two runs of three, and a branch moves.
- **The merged comment's pasted part is appended by a command** from the file `save` names, and the orchestrator reads that file, not the report as well. All three live orchestrators did this on their own while the skill told them to read the report.

## Known limits

- **A long battle test will compact its tester's context.** A subagent that fills its window does not stop; its context is compacted and it goes on. Every tester writes its draft first and rewrites it as it goes, so no result is lost. What else a compaction costs (the rules it was handed, the changes it has yet to undo) has not been measured (`BACKLOG.md` 66).
- **Two things three live runs showed and that are deferred,** in `BACKLOG.md`: the merged comment's length (64), and the rating of a runtime-only defect getting no second look (65).
- **The comment draft is never cleared for posting.** The script knows shapes, not meaning: a host name with no scheme, a customer's name, an account id or a line quoted from a private discussion passes it unseen. The last check is a person reading the draft.
- **Cause is one subagent's judgement.** The confirmer checks that a defect recurs; the reconciler says what caused it, and nothing re-checks that. A wrong `pr_change` requests changes on a defect the PR did not cause, and the repro steps sit beside it for the person who decides whether to post. A wrong excuse of `instructions` or `environment` is bounded: it cannot approve. A wrong `pre_existing` excuses the PR altogether, which is the known cost of the rule under "Cause gates the verdict"; the reconciler's `basis` and the `FOLLOW_UP:` line are what a person has to catch it with.
- **Coverage needs a review.** The claims the review rests on come from its change purpose. A `/pr-test` run with no review gets a cause for every failure and no statement of what was only read.
- **How far the battle test goes is Stage Experiments' judgement.** `save` checks that every skipped experiment has a reason from the three and that a "shown by" one names something that ran. It cannot check that the plan was complete, or that the named experiment really shows the same thing.
- **An attempt is not a faithful attempt.** `save` checks that each owed finding has an experiment sourced from it, not that the experiment performed the finding's condition. The reconciler judges that when it chooses between `contradicted` and `not_exercised`.

## Tests

`tests/pr_test/` holds eight files: the verdict arithmetic, the save channel, the draft fuzz, the findings pass, the reconciliation, the rendered report, the no-telemetry guard, and the skill contract, which ties the prose subagents read (draft filenames, result vocabulary, the JSON examples' fields) to what `result.py` accepts. A rename on one side fails there instead of at the end of a long run.

No draft crashes `save`. `test_draft_fuzz.py` replaces every value of every draft with each of a handful of wrong ones, and deletes it, and requires a named problem each time, or a result the report renders from. Three crashes had been found one at a time before it existed; it found a fourth.
