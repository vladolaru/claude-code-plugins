# Backlog

The canonical home for deferred work: follow-ups from audits and reviews that
were judged real but deliberately not fixed yet. Session analysis docs under
`.claude/docs/` are gitignored and session-bound — an item recorded only there
is an item lost. If a review or audit defers something, it lands here or it
does not exist.

**Entry contract:** each item states the problem, the evidence (where it was
established), why it was deferred, and the condition under which it becomes
worth doing. Remove items when done (the changelog records the fix) or when
their condition is judged dead — this file lists only open, still-valid work.

---

## Open items

### 1. Unmeasured coverage is indistinguishable from measured-clean in the report

When the unscoped-files population cannot be measured (`files_unscoped: null` —
no changed-file list, or a changed path that defeats normalization), the human
report renders exactly what a clean run renders: no `## Review coverage`
section. The unmeasured/measured distinction is preserved faithfully in state
and JSON, but nothing consumes it, so the zero≠unknown doctrine stops one
surface short of the reader. Two coupled facets:

- Surface an explicit "coverage population not measured" line in the report
  when the state is unmeasured.
- Strict normalization currently voids the WHOLE population to unmeasured on
  one unnormalizable changed path (filenames containing newline/tab are legal
  on Unix). Fail-loud direction is right; the blast radius is one-file-voids-all
  and becomes visible only once the first facet lands.

**Evidence:** 2026-08-21 pokedex field-audit fix batch, WP3 re-review
(commits `21fd3187`/`1f0619d1` made the state honest; rendering deferred).
**Deferred because:** rendering the state touches legacy/edge report shapes;
the batch scoped to measurement honesty.
**Do when:** next time the step-9 report template is edited, or the first time
an unmeasured run is observed in the field.

### 3. Metrics-layer representative test coverage (assessment option F/J)

The analysis/metrics layer carries ~571 degraded-path-named test nodes. The
whole-branch test assessment (2026-08-21, §"option J") classified thinning
this to per-family representative coverage (happy path + one degraded case +
the availability-doctrine pin) as **a scope decision for the human, not a
redundancy finding** — the cut count is unverified and the layer keeps its
thinner net only if it is genuinely feature-frozen.

**Evidence:** `.claude/docs/analysis/2026-08-21-claude-whole-branch-test-assessment.md`
§options table; overengineering-retrospective standing policy 6 ("treat the
metrics layer as feature-complete until a second consumer appears").
**Deferred because:** medium risk, contingent on the freeze holding, and the
verified-redundancy trims (−273 tests) already took the safe cut.
**Do when:** the feature-freeze has held through a release or two AND suite
runtime or maintenance friction in the metrics layer actually bites. Enumerate
and instrument-verify before cutting — estimates overshoot ~2× (twice
confirmed).

### 4. `review-findings.md` still has no named human reader

Every Markdown projection in a run directory should name a human reader or die — that is the principle `review-record.md` was built on, and it retired both agent-facing projections (`reconciliation-context.md`, `critic-context.md`) in the same batch. `review-findings.md` did not go with them: the record now covers the reading it was doing (it renders the same body, plus coverage and run notes), so its remaining role is a cheap mechanical render nobody has been shown to open.

It stays because retiring it is not a rename. The decision critic's probe found six unlisted consumers — pipeline fallbacks, briefing text, and test fixtures that key on the file — and each has to be audited and migrated before the file can go. That is a batch of its own, not a rider on this one.

**Evidence:** run12 audit, Task 12 (decision record B2, Option A) — projection inventory, `M-six-consumers` amendment.
**Deferred because:** the migration is wider than the record work it would ride on, and the record artifact has not yet been observed in the field.
**Do when:** the record has bedded in over a release, AND someone audits the six consumers. If any of them turns out to be a human reading the file, this item is dead — the projection has its reader.

### 5. `critic_verdict == "unavailable"` is a pirategoat-bot contract, not a spelling choice

`pirategoat-bot/src/orchestrator-review.js:399` and `src/resume/orchestrator-review.js:532` both branch on the literal string `"unavailable"` to render the bot's "not cross-validated" message. Task 11 deliberately kept that exact value instead of the brief's proposed `"absent"`, carrying the missing/absent distinction through `degradation_notes` instead of the vocabulary. Nothing enforces this from this repo's side — a future rename of the value (not just the field) would silently break the bot's message with no local test to catch it.

**Evidence:** run12 audit, Task 11 Step 3 deviation ("`critic_verdict` vocabulary preserved on purpose").
**Deferred because:** the value is correct today; this is a coordination trap for later, not a bug now.
**Do when:** the next pirategoat-bot sync, or before any change to `critic_verdict`'s vocabulary in `pipeline-result.json` — grep the bot first.

### 7. F10 — watch the decision critic's rejection bar across runs

Run11's critic removed a finding via an adjustment on a rationale run12's critic judged wrong, and the finding returned in run12. The field-audit report honestly flagged "0 false positives dropped" as weak evidence of a working false-positive gate. No code change is indicated by a single data point; this is a signal to keep watching, not a fix to make.

**Evidence:** `.claude/docs/analysis/2026-08-22-claude-pokedex-field-audit-run12.md` F10 (INFO).
**Deferred because:** one cross-run comparison is not a trend; the critic's adjustment rationale is otherwise sound.
**Do when:** a second run shows the same pattern (a critic reversing a prior run's adjustment on grounds the prior critic would have rejected), or cohort metrics gain a way to compare adjustment rationale across runs.

### 8. Re-entered step 11 cannot tell "report never authored" from "this is the pre-authoring snapshot"

`report_path` in `pipeline-result.json` resolves report → record → findings Markdown, so a normal finalize names the authored report while a crash or interruption between record re-assembly and report authoring leaves a re-entered step 11 naming the record instead. Nothing on the artifact records *which* of those happened — the step-11 handoff gate and pirategoat-bot's own missing-file failure both catch the outcome, but the self-description stays ambiguous to any other reader of `pipeline-result.json`.

**Evidence:** run12 audit, Task 12 report, "Deferred, per the coordinator" section.
**Deferred because:** the ambiguity is cosmetic today — every path that matters already fails loudly on a missing report; nothing yet reads the field for this distinction.
**Do when:** a field run shows a report that was never authored while the run still reads as clean, or the next time `pipeline-result.json` gains a field (a natural place to add `report_authored: bool`).

### 9. `scripts/linear/pipeline.py`'s step-handoff footer has no no-truncation note

Task 1 pinned "run the printed command unfiltered" to the review pipeline's step-handoff footer, because piping it through `head`/`tail`/`grep` was eating load-bearing briefing lines. `scripts/linear/pipeline.py:442`'s own `Run: python3 ... pipeline.py --step ...` footer is the same shape and carries no equivalent note — the same failure class, in the sibling pipeline Task 1 never touched.

**Evidence:** run12 audit, Task 14 review of `scripts/linear/pipeline.py` (`_render_guidance`, the `next_step` branch around line 442), compared against Task 1's fix to `scripts/review/briefings.py`.
**Deferred because:** out of Task 1's scope (review pipeline only); no field evidence yet that the Linear pipeline's briefings get truncated the same way.
**Do when:** a Linear-issue run shows truncated next-step guidance, or the next time `scripts/linear/pipeline.py`'s footer rendering is edited.

### 11. Weak triage keywords dispatch reviewers that find nothing

On run 4 (PR #12095, 9 JS/TS files) four `keyword` dispatches rested on words that were in the author's text but carried no signal: concurrency (`await` from `awaiting_response`, `transaction*` from a route path, `cach*` from a type name), data-flow-privacy (`merchant*` in prose, `charge*` from `charge_id`, `address` from a commit subject), docs-drift (`hook`/`hooks` from `hooks.ts`) and devils-advocate (`cach*`, `fallback*`, `table*`). The orchestrator removed the first two with correct reasons; the other two ran and declared themselves not applicable at 3.3 % of subagent tokens. Plan E removed template and trailer matches; these are real words that are weak in JavaScript codebases.

**Evidence:** `.claude/docs/analysis/2026-09-06-claude-pr-review-run-8fffee52-e2e-audit.md` §3; `dispatch-plan.initial.json` of run `20260906T192325-pr-12095-8fffee52`.
**Deferred because:** four keywords from one run are not a rule; the triage regression fixtures replay three PRs and a keyword change must hold on all of them.
**Do when:** a second run shows the same words dispatching a reviewer that finds nothing, or when `tests/fixtures/triage-runs/` gains a JS/TS-only fixture to replay against.

### 12. history-insights is the costliest reviewer that never produces a finding

Across the four audited runs history-insights took 15.6 / 4.5 / 12.9 / 11.7 % of subagent tokens and produced no finding on any of them (three checks on run 4, a nine-file PR). It is the evidence for improvement-list item 13 (briefing size / scenario budget), which stays deferred.

**Evidence:** audit §5 cohort table; `usage-snapshot.json` of the four runs.
**Deferred because:** its checks are consumed by the reconciliator even when it raises nothing, so cost without findings is not proof of no value; the plan F change (scenario count from the budget, one `--all` walk) has had one run to show its effect.
**Do when:** the next two runs keep it above 10 % with no finding, or a reconciliator ledger shows none of its checks cited.

### 13. Upstream reads outside a resolved host have no citation form

Run 4's reconciliator and decision critic both verified findings against `wpcom`'s `class-dispute-repository.php`, a repository the maintainer's project map names but no resolver of the reviewed clone mounts, so it is not a resolved host. Their `source_cited` values carried no `host@` prefix and `evidence.host_citations` read `{}` although two upstream verifications settled a medium finding.

**Evidence:** audit §4 and §6; the two synthesis transcripts of session `2b765382`.
**Deferred because:** the citation grammar is `<host>@<version|commit|unknown>:<path>:<line>` for resolved hosts only; a form for an unresolved local checkout needs a host source (a "local map" resolver or an explicit `hosts.runtime` entry in the clone's `.pirategoat/config.json`), which is a design decision, not a fix.
**Do when:** a second run cites an unresolved upstream path, or when WooPayments' `.pirategoat/config.json` gains a `hosts.runtime` entry for `wpcom`.

### 14. The reconciliator reads source through Bash although its definition says the Read tool

`agents/review-reconciliator.md` says "use the Read tool to read the source file directly"; under the harness's bypass-permissions guidance ("read files with cat, head, or sed -n") run 4's reconciliator read every source through `sed -n`/`grep -n`, and so did 14 of 16 subagents. The read detector now recognises those idioms, so the measurement is right; the definition and the harness guidance still disagree.

**Evidence:** audit §5 and §7; the subagent transcripts of session `2b765382`.
**Deferred because:** the harness guidance is session-level and outside the plugin; the definition's wording only matters if the Read tool's structured result (`toolUseResult.filePath`) is needed for a measurement Bash cannot give.
**Do when:** a measurement needs the Read tool's structured result, or the harness guidance changes.

### 15. The save gate's verbatim-method rule is satisfied by the builder it gates

The accounting gate requires a merged check to contain each source check's method text by substring, and since the run-4 fixes the ledger builder reads `reconciliation-context.json` and pastes that text in (`record_check` appends `[<stem>:<id>] <method>` lines and unions `verifies`). The gate now verifies output the builder wrote, the check's `method` field is a container for N blobs the renderer prints verbatim, and the builder — the one deliberate `ReviewOutputBuilder` subclass — has become a reader of pipeline artifacts.

**Evidence:** the A-branch simplify pass (`.claude/docs/analysis/2026-09-07-claude-a-branch-simplify-pass.md`, D1); `findings_save._accounting_problems`, `findings_ledger._source_check`, `agents/review-reconciliator.md` rule 5.
**Deferred because:** it changes the ledger contract, the gate, the renderer and the reconciliator prose together, right before a release.
**Do when:** the next reconciliator contract change is planned. Recommendation: `sources` already identifies each merged check by `(stem, id)`; stamp `sources[].method` and `sources[].verifies` from the context in `stamp_pipeline_facts` the way `sources[].severity` is stamped today, render them from there, and drop the substring rule, the union rule, `_source_check` and the `[<stem>:<id>]` convention. Derive `source_reviewers` from `sources` in the same change.

### 16. Step 9 runs the whole usage capture to read one integer

`_reconciliation_verification` shells out to `usage_snapshot.py --stdout`, which correlates every subagent transcript, to read the reconciliator row's `repository_reads`; step 11 runs the same capture again for the durable snapshot. Measured at 0.15–0.3 s per run.

**Evidence:** simplify pass D2; efficiency review measurement.
**Deferred because:** the per-agent body has to be carved out of `enrich_run_transcript` (`measure_agent(run_dir, agent_name)`), which is its own change to the transcript module.
**Do when:** a second step-9-time question about one agent's transcript appears, or the capture grows past a second.

### 17. Range-truth outcomes are classified in the briefing renderer

`context.py` records `base_fetch`/`scope_check` atoms with bare status literals; the outcome the orchestrator acts on (a five-way base-fetch reading, inflated/short scope) is derived in `briefings.py`, mirrored by `telemetry.py`'s private projections and `sanitize.py`'s field-for-field copy, and pinned as ~40 sentences in `test_pipeline.py`.

**Evidence:** simplify pass D3.
**Deferred because:** the outcome enum, public `BASE_FETCH_*`/`SCOPE_CHECK_*` constants and one shared projection for the sanitizer are a plan across four modules; `_resolve_range` and the shared SHA grammar landed in the pass.
**Do when:** the next range fact is added (it would be the fifth spelling), or when the step-3 pins next break on a wording change.

### 18. Three captured review-run fixtures each need a translator on every schema change

`review_run_fixture._normalize_legacy_proposal` already rewrites the pre-1.119.0 critic vocabulary for all three captured runs, and the reviewer documents under `tests/fixtures/review-runs/*/reviewers/**` (31 files, ~3,000 lines) are asserted on by nothing.

**Evidence:** simplify pass D4; altitude and simplification reviews.
**Deferred because:** keeping one historical run plus a synthetic current-schema fixture built from the pipeline's own producers is a re-capture and a helper redesign.
**Do when:** the next manifest or ledger schema bump would need a second translation clause.

### 19. Planner reasons are parsed as prose by the regression suite

`plan_dispatch` carries the decision three ways (`reason`, `signal`, `agent_signals` strings), compares `reason` against a literal beside the `SIGNAL_ALWAYS` enum, and `test_triage_run_regressions.py` re-parses the reason prose (`_KEYWORDS_RE`, `_match_pairs`) to check matched keywords.

**Evidence:** simplify pass D5. (`planner_signals` and both reasons are stripped at the share boundary, so the disclosure holds.)
**Deferred because:** structured `matches: {source: [keyword…]}` on the plan is a planner output change plus a triage-fixture re-capture.
**Do when:** a reason is next reworded and the regression suite breaks on it.

### 20. `HostEntry` keeps commit and date in free-form notes

`review_document.HOST_CITATION_RE` and `cited_hosts` are now the one parser of `<host>@<version|commit|unknown>:<path>:<line>` (simplify pass 2), used by the evidence manifest for findings and checks alike; the reviewer protocol still states the grammar in prose, and nothing validates a citation at reviewer write time. `HostEntry` types `version` but carries `commit`/`commit_date`/`identity_scope` in `notes`, with two names for the refresh time.

**Evidence:** simplify pass D6.
**Deferred because:** a `parse_source_citation` in `review_document.py` adds validation at reviewer write time; typed entry fields need the three captured `review-context.json` fixtures re-captured.
**Do when:** a citation is next mis-parsed, or the fixtures are re-captured for item 18.

### 21. The review-record renderer lives in `orchestration.py`; the read detector has two operand parsers

`assemble_review_record`, `_render_run_notes`, `_render_record_verdict_line`, `_render_verify_items` and their helpers (~220 lines) sit beside the step seams; `review_markdown.py` is the renderer the record's body already shares. `shell_reads.py`'s read detector keeps `_file_operands` and `_pattern_then_files` as two operand walks with per-tool option tables.

**Evidence:** simplify pass D7.
**Deferred because:** each is a module move or a table-driven rewrite with its own test-map and import-graph consequences.
**Do when:** either module next needs a non-trivial change.

### 22. The consent disclosure is a hand-maintained prose inventory of the manifest

`telemetry_share.CONSENT_DISCLOSURE` names every shared section in one sentence, is edited whenever a section is added, and no test checks it against the manifest.

**Evidence:** simplify pass D8.
**Deferred because:** a per-section description table rendered into the disclosure changes the step-12 prompt the user reads; it wants the maintainer's eye.
**Do when:** the next manifest section is added.

### 23. The reconciliator assembles the ledger through a Python API it has to import

`agents/review-reconciliator.md` has the agent write a script that imports `FindingsLedgerBuilder`, calls it, serializes `to_dict()` and hands the file to `findings_save.py`. The builder's value — id allocation, verbatim source-method autofill, the closed vocabularies — is real, but the contract is a class the model must call correctly from memory of a Markdown template, and every field run so far spent between 10 s and 4 min reading `agent/output.py`, `findings_ledger.py` and `verdict_rules.py` to check what the class accepts. The 1.119.0 template now states those facts, which removes the reads without removing the reason for them.

**Evidence:** the 2026-09-07 two-run audit (`.claude/docs/analysis/2026-09-07-claude-two-field-runs-audit.md`, F4) and the six-run reconciliator source-read census in that session.
**Deferred because:** the alternative is a document contract — the reconciliator writes a JSON ledger without ids or source methods and `findings_save.py` allocates ids, autofills methods and validates — which moves builder logic into the save script and re-pins every snippet test; it is a design change, not a release fix.
**Do when:** the reconciliator next needs a new builder call, or a field run shows it reading plugin source again.

### 24. The read detector's certification is interleaved with its walk

`_bash_read_paths` decides in one loop, through five flags, which simple commands a successful call certifies as run and as succeeded, and reads paths and moves the working directory in the same pass. The model is coherent (last foreground list, no `||`, not a non-final pipeline stage, nothing after a possible exit; a backgrounded list is opaque), but the next certification rule — `set -o pipefail`, `set -e`, `!` — lands inside that loop.

**Evidence:** simplify pass 2, altitude 5.
**Deferred because:** a `_certified_commands(lists) -> [(simple, ran, succeeded)]` extraction moves about forty lines with no behaviour change; the eighty-row edge-case table already pins the outcomes.
**Do when:** the next certification rule is added.

### 25. An empty approve is warned about, not refused

`ReviewOutputBuilder` knows at finalize that a verdict is approve with no finding, check or observation, and prints a NOTE; protocol rule 8 tells the reviewer to record a check instead. Refusing at finalize would make the reviewer a missing agent the reconciliator measures, rather than a clean approve the record cannot tell from a real one.

**Evidence:** simplify pass 2, altitude 6.
**Deferred because:** the trade — an unfinished reviewer over an empty approve — is the maintainer's to make.
**Do when:** a field run shows an empty approve counted as coverage.

### 26. The version-shaped gate sits in the one producer that records refs

`wp_env._parse_remote_ref` keeps a `#ref` as a version only when it is version-shaped; `explicit`, `plugin_headers` and the cache fulfilment path copy `version` and `declared_minimum` into the projection unchecked. Today those sources carry declared versions, not branch names.

**Evidence:** simplify pass 2, altitude 3.
**Deferred because:** a predicate applied in `manifest_sections.project_host_entry` would add a static `hosts` import to the review package for a producer that does not exist.
**Do when:** a second resolver records a ref, or `.pirategoat/config.json` hosts gain a free-form version field.

### 27. A repo reviewer's path globs have two readers of one declaration

`plan_dispatch` stamps `include_paths` on the adapter row from `applies_to.paths`; bootstrap ref-mode reads the same globs from the repo config through `find_repo_reviewer_declaration` and passes them as `--include-path`. Both derive from one declaration at different times.

**Evidence:** simplify pass 2, reuse 6.
**Deferred because:** bootstrap ref-mode reads the whole declaration from the config; reading one field from the plan row instead splits the declaration's readers rather than joining them.
**Do when:** bootstrap ref-mode next changes.

### 28. A mounted sibling and an upstream host carry the same kind

The wp-env resolver knows whether an entry came from `core` or from a plugin mapping, but both are `runtime-host`; the reviewer protocol now says a mount proves co-installation, not direction, and leaves the direction to the reviewer with the diff.

**Evidence:** the PR #68212 field-run audit (`.claude/docs/analysis/2026-09-08-claude-pr-68212-field-run-audit.md`, F1); simplify pass 2, altitude 7.
**Deferred because:** a `relation` note rendered only for mounted entries is forty lines across two resolvers, bootstrap and tests, for a line no reviewer has yet acted on.
**Do when:** a run shows a reviewer reading a mounted sibling as upstream.

### 29. Fifteen triage criteria dispatch on no real signal

`KNOWN_UNBACKED_CRITERIA` in `test_criteria_coverage.py` names 15 triage criteria with no keyword or check that actually backs their dispatch — 9 security, 3 history-insights (which additionally receive `SKIPPED_QUICK_MODE`), 2 toolchain, and 1 reference-integrity — each one dispatching today only because it happens to receive `signal="default"` alongside real keywords for other criteria in the same registry entry. The test-corpus trim (Task 12) turned this from an unverified assumption into a named, test-enforced list rather than fixing it, since giving each criterion a real backing signal changes dispatch behavior.

**Evidence:** `.claude/docs/analysis/2026-09-10-claude-tests-corpus-audit.md` Task 12 fix round; `review/test_criteria_coverage.py::KNOWN_UNBACKED_CRITERIA` and `test_known_unbacked_entries_name_real_probes`.
**Deferred because:** widening any of the 15 criteria's dispatch conditions is a triage-behavior change, not a test-trim decision, and needs its own review of false-positive/false-negative risk per criterion.
**Do when:** the next dispatch-planning pass, or when a field run shows one of the 15 criteria's reviewer either never firing when it should or always firing on an unrelated diff.

### 31. Several review_run_metrics guards cannot be isolated by any test input

The analysis/metrics layer carries a handful of pre-existing untested guards that Task 16's per-branch trim could not close: the overlay causal check, the legacy event-path check, and two share-guard alternatives. Some of the schema type checks in this module cannot be triggered by any input a test could construct, because an earlier guard in the same function already rejects that input first.

**Evidence:** `.claude/docs/analysis/2026-09-10-claude-tests-corpus-audit.md` Task 16 report (`task-16-report.md`); `analysis/test_review_run_metrics.py`.
**Deferred because:** the guards are defensive code for conditions the current producers cannot emit; closing the gap needs either a way to construct the shadowed input or a decision that the guard is dead code to delete.
**Do when:** `review_run_metrics.py`'s producers change in a way that could reach one of these guards, or the next audit of the metrics layer (see item 3).

### 32. `publish_verdict`'s TypeError branch has no test

`verdict_rules.publish_verdict()` raises `ValueError` for an unknown ledger verdict via an `except (KeyError, TypeError)` clause, but only the `KeyError` half (an unrecognized string) is exercised anywhere in the suite — the `TypeError` half (an unhashable input, such as a list or dict passed as the verdict) has never had a test, before or after the test-corpus trim.

**Evidence:** `.claude/docs/analysis/2026-09-10-claude-tests-corpus-audit.md` Task 20 report; `scripts/review/verdict_rules.py::publish_verdict`.
**Deferred because:** both callers pass a ledger verdict that already passed `validate_findings_document()`, so the branch is defensive rather than reachable in practice; adding the test costs one row whenever someone next touches this function.
**Do when:** `publish_verdict()` is next edited, or a caller is added that does not validate its input first.

### 33. `_slot_entry`'s confidence/notes parameters have one caller left

`hosts/resolvers/ecosystem_cache.py::_slot_entry` still takes `confidence` and `notes` parameters, but after Task 26 removed `EcosystemCacheResolver`'s ambient `resolve()` body, the one remaining call site always passes `confidence="high"` and an empty `notes`. The parameters are load-bearing for the function's contract today only in the sense that nothing else calls it with a different value.

**Evidence:** `.claude/docs/analysis/2026-09-10-claude-tests-corpus-audit.md` Task 26 report; `scripts/hosts/resolvers/ecosystem_cache.py`.
**Deferred because:** it is a test-corpus trim, not a production refactor; collapsing the parameters to a fixed `"high"` is a one-line simplification that belongs with its own review, not folded into an unrelated test commit.
**Do when:** `ecosystem_cache.py` next gains a second caller of `_slot_entry` (which would need the parameter back) or is otherwise edited — collapse the signature if it still has one caller then.

### 34. Several docker-compose variable-expansion branches have no test

`hosts/resolvers/docker_compose.py::_COMPOSE_VAR_RE`'s bare `$VAR` alternative (as opposed to the `${VAR}` form) and `_expand_source`'s six `:-`/`-`/`:+`/`+`/`:?`/`?` operator branches have no test — a pre-existing gap the test-corpus trim did not introduce and, per its branch-coverage rule, could not close without inventing new test scope.

**Evidence:** `.claude/docs/analysis/2026-09-10-claude-tests-corpus-audit.md` Task 26 report; `scripts/hosts/resolvers/docker_compose.py`.
**Deferred because:** these are real, reachable branches of a resolver relied on for docker-compose host discovery, not dead code — testing them is scope beyond a test-trim task.
**Do when:** `docker_compose.py`'s variable expansion is next changed, or a resolver bug is traced to one of these operators.

### 35. The iterative-review CLI's timeout handler has no test

`scripts/iterative_review/__main__.py:566-610` (the primary-and-fallback timeout branch of `action_review`, including the autonomous-mode round-cap termination path) has no test that reaches it — the audit found only backend-level tests that mention `TIMEOUT_SENTINEL`, none that drive it through the CLI's own dispatch.

**Evidence:** `.claude/docs/analysis/2026-09-10-claude-tests-corpus-audit.md` "Side findings worth fixing on sight"; ledger Task 27 pre-check (no `test_cli.py` test reaches the timeout path).
**Deferred because:** the test-corpus trim's mandate was to cut tests without losing pins, not to add new coverage; a real timeout test needs a fake backend that returns `TIMEOUT_SENTINEL` through `action_review`, which is new test infrastructure.
**Do when:** the next change to `action_review`'s timeout or fallback handling, or the next time a field run shows a timeout producing unexpected CLI output.

### 36. The reconciliator spends its run in one silent extended-thinking turn

Reconciliation is two acts and one of them is invisible: a single extended-thinking turn of 343s (PR #66900) and 298s (PR #12089) that produces no artifact and hides 77-82% of the agent's output tokens, followed by one ledger-script write that takes another 110s. Nothing can be seen, interrupted, or resumed until the whole ledger lands. The proposed lever is writing the ledger concern by concern as the reconciliator decides each one — `FindingsLedgerBuilder` already supports incremental saves — with a concern-count bound so a large PR does not turn into dozens of writes.

**Evidence:** `.claude/docs/analysis/2026-09-11-claude-two-pr-review-runs-audit.md` § F1 and § Decision critic pass (per-turn anatomy for PR #66900 and PR #12089).
**Deferred because:** it is an experiment, not a fix — whether visible incremental work actually shortens the think is unknown — and it changes the reconciliator's definition, its briefing, and the save channel's expectations about partial ledgers. Handoff 06's severity-floor and orchestrator-note changes also push the reconciliator toward reading rather than re-deciding, so measuring both at once would confound them.
**Do when:** two field runs after the floor and note changes have landed show the reconciliator's single-turn time unchanged, or a run stalls inside that turn.

### 38. The read detector takes a process-substitution token as a file path

`sed -n '1,40p;140,200p' <(git show <sha>:client/reports/fees/index.tsx)` in patterns-reviewer's transcript (PR #12089) put `(git` into `observed_reads.all`. `sed` routes through `_pattern_then_files()` and then `_literal_path_tokens()` (`scripts/analysis/shell_reads.py`); `_file_operands()` is only the fallback, so the fix belongs in the literal-token walk: a token opening with `<(` or `>(` is a process substitution, not an operand, and everything up to its closing parenthesis belongs to the inner command. One more instance of the two-operand-walk shape recorded in entry 21.

**Evidence:** `.claude/docs/analysis/2026-09-11-claude-two-pr-review-runs-audit.md` § F11 and the critic-pass correction naming the right function.
**Deferred because:** one bogus path in one run, filtered out of in-scope comparisons because it matches no repository file; the detector's operand walks are already queued for a table-driven rewrite in entry 21.
**Do when:** entry 21 is picked up, or a process-substitution read next shows up in a run's `observed_reads` where it changes an in-scope or out-of-scope count.

### 39. Skipping `docs-drift-reviewer` orphans the changelog fragment every time

Changelog fragments (`scope.py` `CHANGELOG_FRAGMENT_PATTERN`, ~728) belong to the docs domain only, and every WooCommerce and WooPayments PR ships one, so any skip of `docs-drift-reviewer` leaves that leaf reviewed by no one. `dispatch_adjust.py` already detects it (PR #12089 printed "leaves reviewed by no one: `changelog/fix-woopmnt-6265-…`"); the orchestrator proceeded, the report disclosed the gap, and the orchestrator read the fragment itself. The instrument works; the structure guarantees the gap. Two shapes of fix: the leaf-type one (give the fragment pattern a second home in the always-dispatched code domain, one prose file in code-reviewer's scope), and the class one (route every orphaned leaf to an always-dispatched domain, or make an orphan block the skip), which closes it for any leaf type, not only changelog fragments.

**Evidence:** `.claude/docs/analysis/2026-09-11-claude-two-pr-review-runs-audit.md` § F12 and § Decision critic pass ("F12's class fix"); the 2026-09-08 audit's F1 for the detection that now fires.
**Deferred because:** the current behaviour is disclosed and recovered, and the class fix is a dispatch-policy decision (whether an orphan may block a skip) that deserves its own design note rather than a slot in the field-audit fixes.
**Do when:** the next change to `dispatch_adjust.py`'s orphan detection or to `scope.py`'s domain tables, or the first run where a disclosed orphan is not read by anyone.

### 40. A repo reviewer declaring only unknown domains is scoped to `code` but planned as `no_domain_files`

`plan_dispatch.py` filters a repo reviewer's declared `applies_to.domains` through `DOMAIN_CATALOG` and falls back to `["code"]` for its `scope_domains`, while `reviewer_applies_to_diff` tests the raw declared list and `review_config._normalize_applies_to` does not validate domain names. A `.pirategoat/config.json` declaring only a misspelled domain therefore produces a row with `signal: no_domain_files` whose bootstrap scope is the non-empty `code` domain. Since 1.119.6 `dispatch_adjust.py` refuses to force-dispatch that row with "has no files in its domain", which is false for it. The fix is upstream: applicability should use the same catalog-filtered list `scope_domains` uses, or an unknown domain should fail config normalization loudly instead of silently becoming a `code`-scoped reviewer.

**Evidence:** code review of the 1.119.6 `dispatch_adjust` refusals (`plan_dispatch.py` ~1929 and ~1948 against `review_config.py` ~348 and ~548).
**Deferred because:** it needs a misconfigured repo config, and the right fix is a config-validation decision that belongs with `docs/repo-reviewers.md`.
**Do when:** the next change to `review_config._normalize_applies_to` or to how `plan_dispatch` builds repo-reviewer rows.

### 41. `review_transcript.py` and `run_payload.py` decide repository boundaries three ways

`_entry_cwd` routes containment through `containment.contains` (`scripts/containment.py`, by way of `run_payload._repo_relative_cwd`), but the readers still decide boundaries inline with `Path.relative_to`: in session-file discovery (`review_transcript.find_session_file`) and in `run_payload._normalize_repo_path`. Moving both onto `containment.py` would give the readers one convention. `_normalize_repo_path` is the observed-reads core, so this is a refactor with its own test surface, not a ride-along. The drift-guard test in `test_containment_contract.py` catches only `commonpath`, `is_relative_to`, or `commonprefix`, so `relative_to` slips past it today.

**Evidence:** the 1.119.7 termination-accounting fix pass, item 4 (`_entry_cwd`'s docstring correction) at `scripts/analysis/review_transcript.py:2081-2103`, against `find_session_file` (~426) and `_normalize_repo_path` (~1517).
**Deferred because:** `_normalize_repo_path` is the read detector's core function; moving it onto containment is a refactor with its own test surface, not a docs-only fix.
**Do when:** the next time the boundary logic of `review_transcript.py` or `run_payload.py` is touched, or `test_containment_contract.py`'s drift guard is extended to catch `relative_to`.

### 43. The cohort table does not aggregate `reconciliation_verification`

The metrics reader keeps `reconciliation_verification` (1.119.7), but `review_metrics/cohort.py` does not aggregate it, so the cohort table cannot yet count unverified runs even though the per-run data is now available.

**Evidence:** the 1.119.7 `reconciliation_verification` reader fix; `scripts/analysis/review_metrics/cohort.py` (no `reconciliation_verification` aggregation today).
**Deferred because:** the reader fix was scoped to making the field survive sanitization; cohort aggregation is a separate metric with its own column and format decision.
**Do when:** the cohort table's columns are next revised, or someone needs to count unverified reconciliations across a cohort.

### 44. The `api_error` tool-result text signature needs a replacement design before it can retire

Spec item 1.2 says to retire the `("api error", "api_error")` entry in `review_transcript.py`'s `_FAILURE_SIGNATURES` (line 59). It classifies tool-result text — a Read or Agent result reading "API Error: …" without `is_error` — a different signal from the assistant-level `isApiErrorMessage` entry `termination` now records. Removing it without a tool-result-level replacement would turn those calls into unflagged successes.

**Evidence:** reconciled priorities plan § 4, Phase 1, item 1.2 ("Retires the `api_error` text mapping at `review_transcript.py:53`"); `scripts/analysis/review_transcript.py::_FAILURE_SIGNATURES`.
**Deferred because:** retiring the entry needs a tool-result-level replacement signal decided first, or those calls silently stop being counted as failures.
**Do when:** the maintainer decides the replacement signal for tool-result-level API errors.

### 45. `code-reviewer.md`'s 0.75 boundary sits in two overlapping bands

The confidence table's `0.51–0.75` row is labeled **Note** ("DO NOT REPORT"), but the rule right below it reads "**RULE: Only report issues with confidence >= 0.75**" — so a finding scored exactly `0.75` falls inside the do-not-report Note band and also clears the reporting rule. The Phase 1 D rewrite carried this faithfully: the pre-rewrite table read `51-75` / **Note** against `>= 75`, the same overlap on the old 0-100 scale.

**Evidence:** `plugins/pirategoat-tools/agents/code-reviewer.md:101` (`| 0.51–0.75 | **Note** | Valid but low-impact (DO NOT REPORT) |`) against `:104` (`**RULE: Only report issues with confidence >= 0.75**`).
**Deferred because:** resolving it decides which findings code-reviewer reports, a behavior change outside a scale conversion.
**Do when:** the next change to code-reviewer's confidence rules.

### 48. The file list and diffstat scale with the change and count against the one-Read briefing

With the diff out of the briefing, the listing is the part of a branch-scale briefing that grows with the change: on the 2026-09-22 elevator run the file list and diffstat came to about 12.9K characters for 341 files in `patterns`'s briefing, and an elevator briefing with no diff at all is still about 40K characters (the 2026-09-28 decision critique, P1), so the change purpose is the next thing evicted. The list is the review-claimable work queue, so it cannot be cut; a top-N with the rest in `scope-summary.json` (which already holds every path) is the shape of a fix.

**Evidence:** section sizes in `.claude/docs/analysis/2026-09-22-claude-1-120-0-release-gate-field-runs.md`; `.claude/docs/analysis/2026-09-28-claude-diff-delivery-decision-critique.md` claim P1.
**Deferred because:** it changes what the reviewer sees of its queue; measure how often the listing alone forces a purpose eviction before choosing N.
**Do when:** a field run shows a purpose evicted from a briefing whose file list and diffstat are larger than the purpose.

### 49. The step-3 change purpose has no size guidance

The purpose was 8.7K–27.8K chars across the recorded runs and is copied into every reviewer's briefing (or, from 1.121.0, read by every reviewer from its file). The step-3 handoff (`briefings.py::_change_purpose_handoff`) asks for a "brief" summary and bounds nothing. A one-sentence ceiling in that handoff is the lever; the number should come from what reviewers cite (`verifies=`) against what the purpose held.

**Evidence:** REVIEW FOCUS sizes per run in `.claude/docs/analysis/2026-09-23-claude-briefing-eviction-order-design.md`.
**Deferred because:** the orchestrator writes it, so a ceiling is a briefing sentence with its own field run; decide after seeing how often eviction fires.
**Do when:** the 1.121.0 field run's `verifies` citations drop against the baseline in the design record, or a purpose over 30K chars appears.

### 50. The bootstrap stub's read-the-briefing reason is host-blind

The stub the bootstrap prints to every reviewer is host-blind: its read-the-briefing reason ("a shell read of a file past about 30 KB is cut off and comes back as a stub") describes Claude Code's own persisted-output behavior, and the same stub goes unchanged to Codex reviewers, whose shell truncates by rules of its own — the comment above `BRIEFING_READ_LINE_LIMIT` in `bootstrap.py` says so — and who have no other whole-file read to fall back on. This is not new with this branch: the old stub was equally host-blind, naming Claude Code's Read tool directly to every reviewer regardless of host.

**Evidence:** the `BRIEFING_STUB_GUIDANCE` constant and the comment above `BRIEFING_READ_LINE_LIMIT` in `plugins/pirategoat-tools/scripts/review/agent/bootstrap.py`; the final whole-branch review of the 1.121.0 purpose-eviction branch.
**Deferred because:** a host-aware stub is a bootstrap design change — bootstrap would need to know the host it is briefing for — not a wording fix, and the gap predates this branch.
**Do when:** the next change to the stub, or a Codex field run whose reviewers fail to read their briefing whole.

### 51. Reviewers triage the claimable queue silently, and approve over what they skipped

On the elevator run reviewers touched 623 of 1,833 claimable-queue files (34%) by any route. Claims are honest but conservative: 0 claimed files went untouched, and 102 touched files went unclaimed. Nothing delivers the rest another way: there were no whole-range or directory-scoped diffs. The reviewers read the "Spend the budget … read the next one (largest first)" rule and the save receipt's unclaimed count, and overruled both on relevance. Security stopped at 29 of 80 calls after "spot-check[ing] the highest-risk REVIEW-CLAIMABLE files"; concurrency and docs-drift said the same. The queue is the domain's extension match, broader than a concentrated concern, and the rule gives no reason to read a file judged irrelevant. The defect is not the sampling. It is that coverage cannot tell a judged skip from an abandoned one, and verdicts claim more than was read: security's "every SQL statement is parameterized, all filesystem paths are validated" over a 17% read, repeated in the report. Fix as one design: (A) `builder.skip_review_files(paths, reason=...)` beside `claim_files_reviewed()`, so coverage splits into read, skipped with a reason, and unaddressed, with the receipt naming the unaddressed count; (B) give the queue rule its reason ("read what your concern could touch; for the rest say why") and order the queue by domain relevance where a domain has a rule for it (docs-drift: instruction and decision files first); (C) render each reviewer verdict with its coverage in the record and the reconciliation context, so the reconciliator and the critic weigh it.

**Evidence:** `.claude/docs/analysis/2026-09-25-claude-why-reviewers-skip-the-claimable-queue.md`; reach numbers in `2026-09-25-claude-p5-semantic-filter-measurement.md` § Correction.
**Deferred because:** a builder API, an artifact schema bump and a record rendering change; it belongs with the Phase-4 coverage work (approve with unread files).
**Do when:** the Phase-4 coverage work starts, or a field run's report repeats a universal claim a reviewer made over a sampled queue.

### 52. rust-tests-reviewer on Haiku abandoned an all-in-domain queue

On the elevator run rust-tests (`model: haiku`, registry `model_tier: haiku`) read the patch and 3 of its 28 claimable files, all Rust test files, stopped at 12 of 80 calls, and reported "a comprehensive review of the Rust tests … ~3.4k lines". Unlike security or concurrency, it had no relevance triage to make.

**Evidence:** transcript in session `c157cff4` (elevator, run `20260922T092822Z-12fa`); `.claude/docs/analysis/2026-09-25-claude-why-reviewers-skip-the-claimable-queue.md` § cause 3.
**Deferred because:** one run is thin evidence for a tier change.
**Do when:** check rust-tests' other transcripts first. Re-tier to `sonnet` if the pattern repeats, or on the next Rust-heavy field run.

### 53. Note evidence has no structured provenance

1.121.1 made the reconciliator's note evidence name its basis in prose (`read <path:lines>` or `per <reviewer> cN`), after three of five audited runs recorded a relay as "Read <path>". Nothing checks it. The fuller fix is a `basis` on `resolve_note()`, either `read` with paths or `reviewer_check` with refs: the save validates the refs against the context and refuses a basis that is the note itself, and step 9 compares `read` paths with the transcript read detector, recording mismatches as facts. The Verify table would then credit the evidence's source, not the confirmer.

**Evidence:** `.claude/docs/analysis/2026-09-25-claude-low-risk-fix-proposals.md` § P2, and its `22e5` update (honest in `ee06` and `22e5`).
**Deferred because:** a ledger shape change, and the read detector does not credit piped reads, so the mismatch facts would be noisy until it does.
**Do when:** the next two field runs still show a relayed "Read" after 1.121.1, or the read detector learns piped reads.

### 54. Schema files (`.proto` and similar) reach no reviewer

`scope.py` routes by extension allowlist, and `.proto` is in no `_*_LANGS` group and not in `plan_dispatch._SOURCE_EXTENSIONS`, so a changed `.proto` is unscoped and not even warned about. The coverage section does disclose it. A `_SCHEMA_LANGS` group (`proto`, `graphql`, `gql`, `thrift`, `avsc`, `fbs`) routed to code and api-contract is the shape of a fix.

**Evidence:** `src-tauri/proto/scip.proto` unscoped in the elevator run; `.claude/docs/analysis/2026-09-25-claude-low-risk-fix-proposals.md` § P4.
**Deferred because:** one occurrence, a vendored upstream schema, and a routing decision.
**Do when:** a first-party schema file changes in a reviewed PR.

### 55. The lead-file exemption makes the diff allowance non-monotonic in the diff-line cap

`scope.py` diffs the first file in inline-priority order whole and leaves it out of the cap only when it alone exceeds the cap (`is_protected_oversized_diff`, from `49c90638`, the fix for the July 2026 bug where one oversized test file took every reviewer's whole allowance). So the allowance is `lead + cap` when the lead file is over the cap and `cap` when it is under: raising the cap past the lead file's size shrinks the scope. On the elevator branch a 2,063-line lead file gives 4,063 lines at cap 2,000 and 3,000 at cap 3,000 (inline files 93 → 73 across reviewers). Always exempting the lead file (`lead + cap`) is monotonic and never gives less than today at the same cap; always counting it brings back the July bug.

**Evidence:** `.claude/docs/analysis/2026-09-25-claude-p5-semantic-filter-measurement.md` § Response to the second opinion; the six-run harness beside it (`measure.py`, `summarize.py`, `runs.tsv`, `P5_ARMS`).
**Deferred because:** 1.122.0 leaves every cap but history-insights' where it is, so the cliff cannot fire, and no outcome measure yet says whether more inline files change findings (item 56).
**Do when:** before any change to a `--diff-line-cap` value or its default.

### 56. No tool compares reconciled findings across runs of one PR

Every reviewer-input change in 1.119.5–1.122.0 was judged by what reviewers read, not by what they found; the only outcome datum on record is July's six lost findings. Deciding whether a cap change, a claimable-queue rule (item 51) or any delivery change helps needs findings compared by file across runs of one PR, against that PR's own run-to-run spread (PR 68482: `b016` and `35fa`, five raw findings each from mostly different reviewers, ledgers of three and five).

**Evidence:** `.claude/docs/analysis/2026-09-28-claude-diff-delivery-decision-critique.md` § Key insight, claims A2 and P2, § Recommendation 3.
**Deferred because:** the 1.122.0 gate compares three runs of PR 68482 by hand, and a tool should be shaped by that first comparison.
**Do when:** before any `--diff-line-cap` change (item 55), any claimable-queue rule change, or item 51.

### 57. The builder does not check a finding's line against the hunks it came from

A finding whose `line` falls outside every hunk of its file is almost always a patch display number cited as a source line (PR 3756, 2026-03: `line=227` in a 116-line file); the reconciliator then drops it as out of scope. Since 1.122.0 the only defenses are the patch's three-line note and `add_finding()`'s stderr warning past line 5,000. The builder knows the reviewer's `scoped-diff.patch`, so at save it could name each finding whose line misses every `@@` range of its file, the way the save receipt already names unclaimed files.

It recurred on the first 1.122.0 dev run (WooCommerce PR 68544, run `eeae`, 2026-09-29). history-insights read its whole patch, note included, spent 16 calls on git history, then saved `line=273` for a test-file finding: 273 is the line's number in the patch, and its source line is 473 (the hunk `@@ -285,4 +285,217 @@` starts at patch line 84). It never opened the test file. Reviewers on the same model that grounded the number in the source (`grep -n`, phpcs) or worked it out from the hunk header got it right. The reconciliator merged it into the same finding three other reviewers placed at 473–475, so nothing was lost; raised by history-insights alone, it would have fallen outside every hunk. 1.122.0 moved the rule from beside `add_finding` in the output instructions to the top of the patch, so a reviewer that saves findings long after reading the patch no longer meets it at the point of use; a guard at save does not depend on where the reviewer read the rule.

**Evidence:** commit `0e205ace` (the March fix and its incident); `scripts/review/agent/output.py`'s line-5000 warning; the 2026-09-28 line-number discussion in `.claude/docs/analysis/2026-09-28-claude-diff-delivery-simplification.md`; the near miss in `.claude/docs/analysis/2026-09-29-claude-pr-68544-dev-run-eeae-audit.md` § Observation 1.
**Deferred because:** 1.122.0 removes prose rather than adding checks, and its release must stay attributable to the delivery change.
**Do when:** the release after 1.122.0, alongside item 58, which also changes what reviewers see at save; sooner if an audit finds a finding dropped for a line outside its hunks.

### 58. The review budget scales with diff size and asks reviewers to count calls they cannot count

`compute_review_budget()` in `bootstrap.py` gives each reviewer 15 tool calls plus one per 10 changed lines, capped at 80, and the REVIEW BUDGET section adds a "hard ceiling" at 1.5× with "At N calls: STOP exploring. Write output immediately, no exceptions." Diff size is the wrong measure: the calls that find bugs (tracing callers, reading upstream code, running a test) do not grow with diff lines, and the protocol's own relevance check says "domain relevance, not change size". On PR 69062, php-tests got 19 calls for a 43-line test whose Verify items asked for three traces and a mutation run. Four reviewers already bypass the formula through `budget_override`. The "at N calls" lines are also a rule a reviewer cannot evaluate, since models keep no running tally of their calls; `build_output()`'s own comment gives that reason for deleting an earlier sentence from the same section, after a 19-reviewer field run used a median 44% of budget and under-spend did not predict weak output. The budget exists for wall-clock time (the pipeline waits for its slowest agent), which a dispatch timeout in the orchestrator can bound without instructing reviewers.

**Evidence:** `compute_review_budget()` and the REVIEW BUDGET block in `build_output()` with its comment; commit `47862b9c` (the hard ceiling, 2026-03-20); the 2026-09-28 budget discussion recorded in `.claude/docs/analysis/2026-09-28-claude-diff-delivery-simplification.md`.
**Deferred because:** 1.122.0 already changes every reviewer's input and its PR 68482 comparison must stay attributable; the budget also feeds the `Budget util` telemetry column, the claimable-queue "spend the budget" paragraph and the save receipt's target echo, which move with it.
**Do when:** the release after 1.122.0, with 1.122.0's field run as the baseline: drop the target, the ceiling and the "at N calls" lines, keep tool calls as telemetry only, and bound wall-clock time with a dispatch timeout.

### 59. Patch-read coverage credits metadata and unrecognised shell reads as the whole patch

`run_payload._patch_lines_read()` counts the line range of the bounded shell readers `shell_reads._bash_read_line_ranges` recognises (`sed -n` line ranges, `head -n N`, `head -N`, `tail -n +A`, since 1.130.0), but every other successful recognized shell access to `scoped-diff.patch` still covers every line: `wc -l`, which delivers no content, and any range form it does not recognise. A direct synthetic 100-line reproduction credited all 100 lines to `head -n 1`, `sed -n '1p'` and `wc -l` before 1.130.0, and still does for `wc -l`. A Read response that was partial also receives its requested range. In the other direction, a short `cat`/`nl` pipe is certified only when it is its call's only command, so one that shares its call is not counted (59 of 189 short piped reads on three real Codex runs); certifying it needs each command's own output, which neither host records. The metric therefore cannot establish complete content delivery. Keep file access distinct from delivered content: metadata commands credit no content, and unsupported or truncated delivery needs an unknown state. This concerns the delivered patch, independently of item 51's withheld-file queue.

**Evidence:** October 5 shared-telemetry audit, `.claude/docs/analysis/2026-10-05-codex-telemetry-audit/audit-1.122.0.md` section 1; `scripts/analysis/run_payload.py:_patch_lines_read`. Among 196 measurable reviewer rows in complete 1.122.0 subagent snapshots, 19 reported incomplete patch reads; the reproduction establishes the opposite overcounting risk without claiming those commands occurred in the shared runs.
**Deferred because:** the task was an audit; changing measurement semantics needs focused detector fixtures and an explicit unknown-coverage contract.
**Do when:** before using patch-read percentages to validate delivery, gate reviewer output, or tune diff caps.

### 60. Skipping the last reviewer still leaves reviewable changelog fragments without an owner

Three of 18 audited 1.122.0 runs left one changelog fragment unassigned after an override skipped docs-drift, despite the release's fragment-routing and focus-reminder changes. `_record_override_orphans()` already computes the effect, but the override only reports it. Require a replacement owner or an explicit structured exclusion for each orphan when skipping its last owner; reuse the existing calculation. Shared telemetry omits skip prose, so it proves the assignment gap without deciding whether any particular exclusion was justified.

**Evidence:** October 5 shared-telemetry audit, `.claude/docs/analysis/2026-10-05-codex-telemetry-audit/audit-1.122.0.md` section 2; `scripts/review/dispatch_adjust.py:_record_override_orphans` and the 1.122.0 changelog.
**Deferred because:** the task was an audit; the disposition policy and its artifact/briefing changes need a scoped implementation.
**Do when:** the next dispatch-override change; the reminder-only approach already has repeated field evidence of orphaning.

### 61. Reconciliation verification labels source access as concern verification

`orchestration._reconciliation_verification()` marks a run `verified` after any positive observed repository-read count, without linking reads to concerns. A latest-cohort run reports 23 verified concerns with three observed repository paths; two others claim two verified concerns each with no observed read. Several concerns can share a file, and the detector can miss valid commands, so neither ratio proves incorrect review. The signal establishes observed source access, not independent verification of every concern. Clarify its presentation and extend item 53's structured provenance to concern evidence, rather than imposing a reads-per-concern quota.

**Evidence:** October 5 shared-telemetry audit, `.claude/docs/analysis/2026-10-05-codex-telemetry-audit/audit-1.122.0.md` section 3; `scripts/review/orchestration.py:_reconciliation_verification`.
**Deferred because:** the audit does not change the shared pipeline-result contract; a vocabulary or provenance change must account for the bot and existing readers.
**Do when:** item 53's provenance work or the next change to reconciliation-verification presentation.

### 62. The review pipeline assumes a local `ghe` wrapper for GitHub Enterprise

`workspace_setup.py` and `context.py` pick `ghe` when the remote is an Automattic host, `agent/bootstrap.py` tries `gh` then `ghe`, and `history-insights-reviewer` and `/pr-review` name `ghe` in their instructions. `ghe` is one maintainer's local script that runs `gh` with a proxy and `GH_HOST` set; nobody else has it, so for anyone else these paths call a command that does not exist. 1.123.0 made `/switch-to`, `/pr-update` and `/pr-branch-update` setup-neutral: check that `gh` can reach the repository, and when it cannot, use the wrapper, proxy, or environment the user's instructions name for that host, or stop. Apply the same rule here. The scripts cannot read the user's instructions, so they should default to `gh` and take the command from the orchestrator (`workspace_setup.py` already has a flag for it), with one helper replacing the three detectors.

**Evidence:** `scripts/review/workspace_setup.py` (`gh` vs `ghe` detection), `scripts/review/context.py` (the same detection, written to `review-context.json` as `github_cli_command`), `scripts/review/agent/bootstrap.py` (the `gh`/`ghe` loop), `agents/history-insights-reviewer.md` and `commands/pr-review.md` (literal `ghe` calls); the 1.123.0 changelog.
**Deferred because:** `github_cli_command` is part of `review-context.json`, which pirategoat-bot reads, so the change needs the bot's side checked first (`docs/pirategoat-bot.md`); 1.123.0 was scoped to the three standalone commands.
**Do when:** the next change to review-context collection or workspace setup, or before the review pipeline runs on a machine without `ghe` against an Enterprise repository.

### 63. `/pr-branch-update` and `/switch-to` keep deterministic git and `gh` mechanics in prompt prose

Both commands tell the model to classify the start state, resolve remotes, sync, fetch the base, merge, push and restore the starting branch by writing shell commands from `<placeholder>` templates. Those steps follow fixed rules, but as prose they have no executable definition and no behavioral tests: `tests/commands/test_commands.py` checks the files' structure only, and every reviewer of PR #32 noted that the passing tests did not cover the defect they found. Of PR #32's 21 `fix` commits, about 15 corrected this kind of mechanics (rerun after an unpushed merge, sync with `@{upstream}`, the no-PR push target, a detached start, single-branch tracking, the identity host, lookup errors, a fork branch colliding with a local name), and two more quoted values pasted into shell text, one kind at a time (branch names, then file paths and package names, then remote names). Move the mechanics into a script, for example `scripts/pr_branch/`, whose subcommands (`inspect` emitting the PR, start state, remotes and consent facts as JSON; `sync`; `fetch-base`; `merge`; `push`; `restore`) take only a PR number or URL, read the metadata themselves, and run git through argument lists, so no PR-controlled value passes through shell text. Test each subcommand on temporary repositories, as the review pipeline's script tests do. The prompts keep the judgment: resolving conflicts, choosing checks, asking for consent, and writing the report. The same module should become the single GitHub CLI and PR-resolution helper for `/switch-to`, `/pr-update` and `/pr-review`, which also closes 62.

**Evidence:** PR #32's history (`git log main..feat/update-pr-branch`, 2026-10-04 to 2026-10-08); the real-PR test runs and the four-angle simplify review, recorded in the session analysis `2026-10-07-claude-pr-branch-update-real-pr-tests.md`; CodeRabbit's quoting findings on PR #32 (branch names, then remote names), each reproduced with a command-running name in a scratch repository.
**Deferred because:** it is a design change with its own test suite, not another patch; PR #32's prose holds up on the paths tested against real WooCommerce PRs, and merging it first keeps the extraction reviewable on its own.
**Do when:** the next change to `/pr-branch-update` or `/switch-to` beyond wording, the next defect found in their git or `gh` mechanics, or together with 62.

### 64. The merged PR comment of a `/pr-review-and-test` run is long, and can exceed GitHub's limit

The part of the runtime report pasted into `review-comment.md` is about 18 KB of tables on a run with no defect and grows by about 4 KB for each confirmed defect (what was observed, what the second tester observed, the cause, the repro steps). Three live runs produced drafts of 28, 35 and 36 KB. GitHub refuses a comment body over 65,536 characters, which a run confirming about eight defects would reach, and a clean approve already produces a very long comment. Two changes would address it: `save` prints an `ATTENTION:` line when the part to paste leaves no room for the review's half, and `render_sections()` gains a shorter form for the comment (counts and status tables in the open, per-step tables and held attacks left to the local report).

**Evidence:** the three runs of 2026-12-03 (WooPayments #12526 and #12495, WooCommerce #71324), measured in `.claude/docs/analysis/2026-12-03-claude-pr-12526-review-and-test-run-audit.md`, problem 9; `scripts/pr_test/report.py:render_sections`.
**Deferred because:** the maintainer judged it not worth doing now; none of the three drafts was near the limit, and what a reader of the PR should see is a design choice better made after more comments have been posted.
**Do when:** a draft comes within reach of the limit, a posted comment is called too long by its reader, or the next change to what `render_sections()` emits.

### 65. The severity of a defect found only at runtime is one subagent's rating

Stage Attacks rates each defect it reproduces, and that rating enters the verdict through the review's own ladder. A review finding's severity passes a reconciliator and a decision critic; a runtime defect's passes nobody. The confirmer repeats the steps and the reconciler judges cause, and neither looks at the rating. In one live run Stage Attacks rated "15,300 $ USD shown for a $15.30 order" as low while the merged comment led with it and asked for the fix before merge. A medium would not have moved that verdict; with two more mediums in the ledger it would have. The reconciler could state a severity for each confirmed defect the PR caused, with a reason, and the verdict could use the stricter of the two.

**Evidence:** WooPayments #12526 run of 2026-12-03, attack B7; the same analysis document, problem 3; `scripts/pr_test/result.py:summarize`.
**Deferred because:** it showed in one run of three and did not change that run's verdict; it adds a judgement to the reconciler, whose own judgement of cause is already unchecked.
**Do when:** a run's verdict turns on a runtime-only defect's rating, or the reconciler's draft changes shape for another reason.

### 66. What a tester loses when its context compacts mid-run is not known

Stage Attacks plans and runs every attack itself. In three live runs it used 8 to 13 thousand tokens of context per attack, most of it its own output, and peaked at 150, 180 and 209 thousand tokens with 9 to 12 attacks. The window is 400 thousand tokens, and a subagent that reaches it does not stop: its context is compacted and the run goes on. The ceiling of 12 attacks is gone, and the instructions say a change to how money moves "may deserve thirty", so a long plan will compact. Results survive that, because every tester writes its draft first and rewrites it as it goes. What a compaction costs otherwise is unmeasured: the tester may no longer hold the rules it was handed (what it may change, what it must put back), the changes it has made and not yet undone, or the exact values it saw. Two cheap answers exist and neither is designed: keep the running list of changes in the draft as they are made, and reread the references after a compaction.

An earlier form of this entry proposed splitting a plan across several Stage Attacks subagents so that it would fit one window. That rested on a 200 thousand token window and on a run stopping at the limit; both were wrong (maintainer, 2026-12-03).

**Evidence:** `.claude/docs/analysis/2026-12-03-claude-pr-test-instructions-sweep.md`, group 1, item 3 (the three runs of 2026-12-03, measured from the subagents' transcripts); `.claude/docs/analysis/2026-12-03-claude-pr-71657-review-and-test-run-audit.md` (three more runs, none compacted).
**Deferred because:** no subagent has compacted in a live run, so there is nothing to measure and no failure to design against.
**Do when:** a subagent's transcript shows a compaction, or a run leaves something changed that its own tester had made.


### 67. A PR review with no git range carries on through planning and dispatch

When the PR head cannot be checked out at step 2 (for example a merged PR whose head branch was deleted, so `gh pr checkout` fails), step 3 still records a context with `git.git_range: null`, and the pipeline goes on: step 5 finds no range, writes no dispatch plan and leaves `dispatch_plan_summary` empty, and step 6 runs with nothing to dispatch. Nothing tells the orchestrator that the run cannot review anything; it has to notice on its own, abandon the run and start another after fetching the head some other way. A PR-mode run with no range should stop at step 3 with a clear error naming the cause and the way out (for a merged PR, fetch `refs/pull/<n>/head`), instead of producing a run that looks like a review of nothing. With the 1.126.0 early exit, this path matters more: a run with no plan is deliberately treated as an ordinary review and never abstains, so the empty run continues instead of stopping.

**Evidence:** WooPayments #12487 (merged, head branch deleted), run `20261205T203245Z-1ad0` of 2026-12-05 on `ac9f4430`: `review-context.json` has `git_range: null` with `base_fetch.status: fetched`, `pipeline-state.json` has completed steps 1, 2, 3, 5 and 6 with an empty plan and no dispatched reviewer; the orchestrator abandoned it, fetched `refs/pull/12487/head` and reran (`20261205T203417Z-492b`). Step 2's checkout is an orchestrator action in `briefings.py` (the `gh pr checkout` line), so the pipeline never learns that it failed.
**Deferred because:** it predates the 1.126.0 work and has a workaround the orchestrator found unaided; it affects merged or otherwise uncheckoutable PRs, which are rarely reviewed.
**Do when:** the next change to step 2 or step 3, another run reaches step 5 without a range, or reviews of merged PRs become routine (for example retrospective audits).

### 68. Whether the orchestrator still skips the dead-code reviewer now that it always runs is not known

Since 1.127.1 the dead-code reviewer is an always-run reviewer, and its step-5 line carries no reason: it reads the same on a refactor that deletes three files as on a one-line addition, where the line used to say "(3 file(s) deleted or renamed)". An always-run dispatch also counts in the summary's "N low-signal", as every always-run reviewer does, under the "Lean toward skipping" rule. The move rests on how the orchestrator has treated the always class so far (the code and php-tests reviewers were never skipped in over 80 runs each), not on a run of the new state. If it still skips the reviewer, the two candidate fixes are to print what the change removed beside its line, or to leave always-run reviewers out of the low-signal count shown at step 5.

**Evidence:** `/code-review` of PR #45 on 2026-12-06 raised it. In 116 retained runs before the move the orchestrator skipped the reviewer in 39 of the 91 where its domain had files, 24 times worded as "additive, nothing removed". `LOW_SIGNAL_DISPATCH_SIGNALS` holds `SIGNAL_ALWAYS` so that quick mode can skip the simplification reviewer, which is why the count was left alone.
**Deferred because:** neither fix is right without a run that shows the skip still happens. Printing a reason on some changes says its absence is a reason to skip, which is the inference that produced the old skips, and the low-signal set also drives quick mode's exclusions.
**Do when:** a field run on 1.127.1 or later shows the orchestrator skipping the dead-code reviewer on a change with production files, or the step-5 summary's wording is next revised.

### 69. `docs/codex-cli-reference.md` describes Codex 0.116

The repository's Codex CLI reference is dated to Codex 0.116.0 and 0.117.0, about sixty releases behind the CLI the pipeline now runs on. Among what it gets wrong: it presents `-c key=value` as the way to set effort and instructions (deprecated), lists `spawn_agents_on_csv`, `send_input` and `close_agent` as the subagent tools (the current tools are `spawn_agent`, `send_message`, `followup_task`, `interrupt_agent`, `list_agents` and an optional `wait_agent`), calls hooks experimental, shell-only and limited to five events (now stable, with 14 events, on Windows too), describes `[profiles.<name>]` tables (`-p` now layers `$CODEX_HOME/<name>.config.toml`), and documents `codex mcp-server`, which was removed.

**Evidence:** a survey of CLI 0.179.0 (its `--help`, `codex debug models`, its documentation and source) on 2026-12-20 listed 22 stale statements in the file besides its version line.
**Deferred because:** it is a reference for the whole repository and a job of its own; the Codex measurement work only needed the rollout format, which `codex_rollout.py` documents.
**Do when:** before the next change that relies on a Codex CLI fact from the reference, or the next Codex-host feature.

### 70. Instruction text names Claude Code tools and reaches Codex agents unchanged

Several instructions name a Claude Code tool: `reviewer-protocol.md` ("Read the implementation with the Read tool"), `critic.py` ("using the Read tool"), bootstrap's `READ_LINE_NUMBER_WARNING` ("the Read tool numbers the lines") and its "with the Write tool" line, `agent/output.py` ("display line number from the Read tool"), step 10's adjudication briefing ("Probe the claims with `git grep`/`Read`") and `tests-reviewer-protocol.md` (`WebSearch`). The Codex adapter generator rewrites only the command files, and these texts are built at run time, so a Codex reviewer, reconciliator or critic is told to use a tool it does not have. They also break this plugin's own rule that reviewer instructions name outcomes, not tools. Item 50 is the same problem in the bootstrap stub, and item 14 the same wording in the reconciliator's definition.

**Evidence:** a survey of the plugin on the Codex host on 2026-12-20 (1.128.0); all seven sites still read so on 2026-12-21.
**Deferred because:** rewording what every reviewer reads needs field runs on both hosts to show it changes nothing on Claude Code, and the Codex measurement work was scoped to measuring.
**Do when:** the next change to any of these texts, together with item 50, or a Codex run whose agent tries to call a tool it does not have.

### 71. Briefing sizes and reviewer call budgets are calibrated on Claude Code

The briefing-size limits and the `Read <file> offset=N limit=M` chunking in `agent/bootstrap.py` are measured against Claude Code's Read tool, and the tool-call target and ceiling `compute_review_budget()` sets were calibrated on Claude Code calls. Both apply unchanged to Codex reviewers, which read every file through the shell, where a command's output is cut at 65,536 bytes. Codex runs are measured since 1.130.0, so `tool_calls` and the patch-read counts now exist to calibrate against. Item 50 is the bootstrap stub's read-the-briefing reason, which goes to Codex reviewers unchanged; item 58 is the call budget's scaling with diff size, on both hosts.

**Evidence:** the 2026-12-20 survey of the plugin on the Codex host; `codex_rollout.commands()`'s docstring for the cut (2,024 outputs at exactly 65,536 bytes in the two months to 2026-12-20).
**Deferred because:** a calibration needs Codex runs measured on 1.130.0 or later, and none existed when the measurement shipped.
**Do when:** three or more Codex runs measured on 1.130.0 or later exist, or with item 58.

### 72. The session pointer is never written for a Codex subagent

The hook writes `sessions/<session id>/plugin-root` under the session id it reads from `CLAUDE_CODE_SESSION_ID` or the hook event, and `run_paths.current_session_id()` and the agents' setup lines read it by `CLAUDE_CODE_SESSION_ID`. On Claude Code every subagent shares its parent's session id, so one pointer serves them all. On Codex each subagent is a thread with its own id, and no pointer exists for it. Codex reviewers find the plugin through the absolute bootstrap path the step-6 briefing hands them, so nothing has failed; without that path, their fallback would find no pointer and then search `~/.claude`, where it can find the Claude Code install of another version. The canonical commands also pass `${CLAUDE_SESSION_ID}` while the hook and `run_paths` read `CLAUDE_CODE_SESSION_ID`, two spellings of one id.

**Evidence:** on the three Codex runs of 2026-12-20 a pointer existed for each orchestrator thread and none for any subagent thread.
**Deferred because:** no run has failed for it, and a host-aware session id touches the hook, `run_paths`, bootstrap and the agent definitions at once.
**Do when:** a Codex reviewer's bootstrap path is missing from its briefing, or the next change to the pointer or to `current_session_id()`.

### 73. `steps[].duration_since_prev_ms` is not a per-step time

The manifest's step rows carry `duration_since_prev_ms`, which reads like the time a step took, but it is the time since the previous event of any kind, reviewer lifecycle events included. So a step that follows a wait reads as short: on one Codex run of 2026-12-20, step 8 records 5,894 ms while 197 seconds separate the step-7 and step-8 calls. It is so on both hosts.

**Evidence:** `ReviewTelemetry._duration_since_prev()` in `telemetry.py`, which measures from the log's last line whatever its event; the step timings of six runs of 2026-12-18 and 2026-12-20, three per host.
**Deferred because:** no measure in this plugin reads it as a step's duration today.
**Do when:** a report or cohort statistic needs per-step wall time, or the step event is next changed.

### 74. `plugin_commit` is null on Codex runs and on installed releases

The manifest's `run.plugin_commit` is the build identity, the one field that tells two builds of one version apart (a dev-wrapper run from a release run), and `pipeline.py` says it resolves for ordinary installs. It was null on every run from an installed plugin copy, on both hosts, and on a Codex run of an unreleased build, which Codex also runs from a copy in its plugin cache. It resolved on a Claude Code run through the dev wrapper. So on Codex no field tells which build of a version ran; the cause on installed copies was not investigated.

**Evidence:** six runs, three per host, of 2026-12-18 and 2026-12-20, all null; on 2026-12-21 one Claude Code dev-wrapper run recorded its commit and two Codex runs of the same build recorded none (the build was identified by comparing the cached copy's files with the commit).
**Deferred because:** found while surveying the Codex host; outside the measurement work and unrelated to the host.
**Do when:** a cohort comparison needs to tell two builds of one version apart, or the next change to `_detect_plugin_commit()`.

### 75. Codex runs at most 10 subagents at once, and step 6 spawns every reviewer together

Codex states a limit of 10 subagents running at once, and the step-6 briefing on Codex tells the orchestrator to spawn every reviewer in one go. Runs with more reviewers have still finished whole: the host refuses the spawn past the limit ("agent thread limit reached") and the orchestrator asks again under the same task name once a child has finished. It does so on its own; the briefing does not say what to do when a spawn is refused.

**Evidence:** Codex CLI 0.179.0, asked directly on 2026-12-20; the three Codex runs of 2026-12-20 dispatched 18, 5 and 15 reviewers and got 18, 5 and 15 outputs; 3 of 99 spawn requests in that day's rollouts were refused by the host. On 2026-12-21 two runs of 20 and 18 reviewers had 2 and 1 spawns refused, each taken on the second request, and every reviewer returned an output.
**Deferred because:** no reviewer has been lost to it.
**Do when:** a Codex run with more than 10 reviewers loses one, or the step-6 Codex briefing is next changed.

### 76. A model per reviewer can be chosen on Codex, and is not

`spawn_agent` takes a `model`, and `list_agent_models` lists the models and efforts available, so on Codex each reviewer could run on a model chosen for it, as the registry's `model_tier` does on Claude Code. Today every Codex child runs on the orchestrator's model: Claude tiers never map to another host, so a Codex run records no tier, and the spawn passes only `reasoning_effort`.

**Evidence:** Codex CLI 0.179.0, asked directly on 2026-12-20; `pipeline_contract.py`'s spawn instruction. Two measured Codex runs of 2026-12-21 (20 and 18 reviewers, every agent on the session's model): the reviewers took 81% of the uncached input in both, 73% and 66% of the cached input, and 72% and 75% of the output; the orchestrator took 9% to 25% and the two synthesis agents 7% to 12%. The agents Claude Code runs on its `sonnet` tier (15 and 14 reviewers plus the reconciliator) took 51% to 63% of each run, depending on the kind of token.
**Deferred because:** choosing models is a cost and quality decision with its own field runs, and a Codex model table would be a second registry vocabulary.
**Do when:** someone wants to tier them; the share of the cost is now measured.

### 77. No cohort groups by reasoning tokens or effort

Since 1.130.0 every usage map may carry `reasoning_output_tokens`, and each agent row and the orchestrator carry the `effort` their responses ran at, on both hosts. `review_metrics/cohort.py` reads neither: no statistic splits output into reasoning and the rest, none groups agents or runs by effort, and the cohort's sums drop the reasoning count. A subagent's effort cannot be inferred from its orchestrator's, so it would have to come from these rows.

**Evidence:** `review_metrics/usage.py` (the cohort sums carry no reasoning count, "no cohort statistic reads one"); under orchestrators that stayed at `high`, 67 of 1,881 Claude Code subagents and 105 of 479 Codex children ran at another level (2026-12-20).
**Deferred because:** the release recorded the facts; what a cohort should show from them is a question no one has asked yet.
**Do when:** a question about reasoning share or effort across runs comes up, or the cohort table's columns are next revised.

### 78. Two runs started inside one human turn share the opening of their window

On both hosts a run's window opens at the human turn that triggered it, because both manifest bounds are written inside pipeline subprocesses after the turn began. Two runs started inside one turn therefore open at the same turn, and the second run's window holds the first run's orchestrator usage and calls. On Codex a tagged child is still told apart by the run's tag in its task name, but a child spawned under a bare agent name (runs before 1.128.1) counts in every run whose window holds its start.

**Evidence:** not seen in real runs (checked 2026-12-20); the limit is documented in `review_rollout.py`'s module docstring.
**Deferred because:** no command starts two reviews in one turn, and no real case exists to design against.
**Do when:** a command or chain starts two reviews in one turn, or a run is seen whose orchestrator usage includes another run's.

### 79. A streamed Claude Code response whose last record resets `output_tokens` to 0 is counted with output 0

The Claude Code source counts a streamed response once, by its last record, because only the last carries the real usage. A response whose last record reset `output_tokens` to 0 is counted with no output, and its thinking count, now larger than its output, is not a usable count, so it is dropped; the session's reasoning total is then absent rather than short. Taking the largest recorded output of a response's records, or keeping the last record whose output is not 0, is the shape of a fix.

**Evidence:** 1 of 82,503 Claude Code main-session responses on 2026-12-21 had a last record that reset `output_tokens` to 0 under a thinking count (`usage_maps.py`'s module docstring). One more recorded an output of 0 throughout with a thinking count above it; no change to the de-duplication reaches that one.
**Deferred because:** one response in 82,503, and the last-record rule is what stopped a 45 to 84 % overcount, so changing it needs its own check over real transcripts.
**Do when:** an absent reasoning total is seen on a run that matters, or the response de-duplication is next changed.

### 80. A Codex run made before `run.host` was recorded reads as a Claude Code run in the cohort tool

`review_run_metrics.py` reads only the manifest, and a manifest without `run.host` is a Claude Code run, so a Codex run from before 1.130.0 is looked for among the Claude Code transcripts, found nowhere, and counted in the Claude Code cohort. `usage_snapshot.py` falls back to the run's `run-config.json` and measures such a run correctly. The manifest's `run.output_dir` names the run directory whose `run-config.json` records the host, so the cohort tool could tell, at the price of reading each run's directory. That would not help shared telemetry, whose uploads null `output_dir`.

**Evidence:** three runs on this machine, the Codex runs of 2026-12-20 on 1.128.0.
**Deferred because:** three local runs, and reading run directories ties the cohort tool to directories that retention deletes.
**Do when:** those runs are wanted in a Codex cohort, or more Codex runs from before 1.130.0 turn up.

### 82. A conflict row's `run.host` holds the derived host while an ordinary row keeps what its manifest recorded

For a duplicate-run-id conflict, `load._duplicate_conflict()` records `run.host` as the host derived from the conflicting manifests (`contracts._run_host`) when they agree, so for manifests that recorded none it writes `claude`. An ordinary row's `run.host` keeps what its manifest recorded, None included, and carries the derived host in the row's own `host`. So `run.host` means "recorded" on one row and "derived" on another. Recording the derived host only in the row's `host`, as for every other row, would give the key one meaning.

**Evidence:** `load._duplicate_conflict()` and `measure_run()`'s comment on `host` (2026-12-21).
**Deferred because:** no reader reads a conflict row's `run.host` today; the cohort groups by the row's `host`.
**Do when:** a reader starts reading `run.host` from the JSON report, or the conflict row is next changed.

### 83. The model-name gate admits only `claude-` and `gpt-` names

`run_payload._SAFE_MODEL` admits a model name only when it starts with `claude-` or `gpt-`, because model names reach the opt-in shared upload unchanged and this grammar is what keeps a private deployment or gateway alias out of it. The cost: a run on another provider's model, a Claude Code gateway alias included, has no by-model usage and no model on its dispatches, and a hidden `codex-*` model in the Codex model cache would be dropped. This was decided while building the Codex measurement and is recorded here for the maintainer's review.

**Evidence:** all nine models the Codex model picker listed on 2026-12-20 are `gpt-` names; the grammar's comment in `run_payload.py`.
**Deferred because:** widening the gate is a privacy decision, not a formatting one, and is the maintainer's.
**Do when:** the maintainer rules on it, or a run on a model outside both families is measured.

### 84. The shared-upload consent text has no version

`telemetry_share.CONSENT_DISCLOSURE` names what the shared upload carries, and it changes when the upload gains fields, but the consent a user gave is stored without the text or a version of it (`user_settings.py`). Someone who opted in earlier keeps uploading the new fields without being shown the new text. Storing a version or a hash of the disclosure with the consent, and asking again when it changes, is the shape of a fix. Item 22 is the other half: the disclosure is kept in step with the manifest by hand.

**Evidence:** in 1.130.0 the upload gained the host, the two `reason` codes, the effort of each agent and the orchestrator, and the reasoning counts, and the disclosure was extended to name them (2026-12-20).
**Deferred because:** it changes the consent flow on every machine, and it was found late in the Codex measurement work, whose scope was measuring.
**Do when:** the next change to the disclosure, or before the upload gains a field a user might object to.

### 85. A thread with two rollout files is read from one of them

The Codex CLI writes a second rollout for a thread it reverts, named `rollout-<time>-<thread id>_<rollout id>.jsonl`. `codex_rollout.find_thread()` globs `rollout-*<thread id>*.jsonl` across the day directories, which matches both files, and `_thread_in()` returns the first, in sorted path order, whose line 1 names the thread: the earlier day, then the earlier time, and for one time the unsuffixed name (`.` sorts before `_`), so the file from before the revert unless the second file names an earlier time. `find_child_thread()` looks in the child's start day first and then the days either side, and returns the first match the same way. Either way a run measurement reads one file of the thread and misses what the other holds, with no warning. Reading every file of the thread, or the one the CLI treats as current, is the shape of a fix, once it is known which file that is.

**Evidence:** 0 rollout files with a `_<rollout id>` suffix under the sessions root on 2026-12-21; the file form is known from the Codex CLI's source only (0.179.0, read 2026-12-20).
**Deferred because:** no such file exists to test against, and which of the two files holds the thread's current history is not known from real data.
**Do when:** a rollout with that suffix appears under the sessions root, or a run measurement of a reverted thread is wanted.

### 86. On Codex any later successful patch recovers any earlier failed one

A failure is recovered by a later success with the same name, operation and target (`run_payload.analyze_calls`). The Codex source makes each `FileChange` item an `apply_patch` call with no input, so its target is `none` and any later successful patch, on any file, marks an earlier failed patch recovered. On Claude Code an `Edit` targets the file it names, so only a later edit of the same file recovers it. Giving a patch a target from the files its `changes` name is the shape of a fix; one patch can touch several files, so the call record needs a rule for that first.

**Evidence:** patches failed 0 times in 5,005 `FileChange` items at CLI 0.174 and later (2026-12-21), so no recorded recovery is wrong today; found in the 2026-12-21 review of the Codex measurement, beside the MCP case, which was fixed.
**Deferred because:** a file target for a multi-file patch needs a change to the call record, outside that review's findings.
**Do when:** a Codex patch failure appears in a run's failure rows, or the call record next gains a target kind.

### 87. A null model tier is accepted on any host's lifecycle events

Since 1.130.0 a Codex run records no Claude model tier, so `review_metrics/sanitize.py` accepts `model_tier: null` on an `agent_start` event. It accepts it whatever host ran the review, so a Claude Code event with a null tier would pass validation, though only Codex should write one. Passing the run's host into lifecycle validation and the running-manifest overlay, and accepting null only for Codex, is the shape of a fix.

**Evidence:** the Claude Code producer records a string tier on every `agent_start` (`bootstrap.py` passes the registry tier, falling back to `""`, through `manifest_sections.recorded_model_tier`, which returns None only on Codex), so no Claude Code manifest carries a null tier (2026-12-21).
**Deferred because:** the input cannot occur, and the fix is plumbing the host through validation and the overlay for it; raised in the 2026-12-21 review of the Codex measurement.
**Do when:** a second producer of `agent_start` events appears, or lifecycle validation next gains a host-dependent rule.

### 88. A command that only quotes the run allocator ends a run's window

A run's window closes, after the run's end, at the command that allocates the next run (`run_payload._allocates_run`), recognized by a text match of `run_paths.py` followed by `allocate` or `allocate-pr-test`. A command that only quotes that invocation, such as a search for it or a commit message naming it, matches too, so the window ends there and the usage after it in the same human turn is not counted. Telling a quoted mention from an invocation needs the shell's quoting read correctly.

**Evidence:** 5 commands in all local Claude Code transcripts and Codex rollouts on 2026-12-21 (3 searches, 2 commit messages), against 350 real allocations the text match recognizes (346 Claude Code, 4 Codex).
**Deferred because:** three attempts in the 1.130.0 review rounds to read the shell quoting (shell words, command substitutions and scripts handed to a shell, single-quote masking) each lost a real invocation form, and a missed allocation folds the next run into this one with its usage marked complete, which is worse than the cut this limit causes.
**Do when:** a run's window is seen cut by such a command in a real measurement, or a shell parser becomes available to the analysis tools.

### 89. Whether a session's usage was measured is decided in two layers

The Codex source decides it first (`review_rollout._usage_measured`: a usable usage record, or complete entries with no sign of a response) and turns "not measured" into an unavailable run or an unmeasured agent row before the shared assembly sees the session. The assembly (`run_payload.py`) then applies its own rule to what remains, `usage_valid and not usage_observed`, which is the only rule a Claude Code session meets. So the two hosts give different payload shapes for "no usage", and a Codex subagent that ran no response is "measured, its zeros are true" to the source and still gets `agent_transcript_usage_missing` and unmeasured reads from the assembly.

**Evidence:** the `/simplify` pass on PR #49, 2026-12-21; `tests/analysis/test_review_rollout.py` pins both readings of one fixture (a child turn with no response) in two tests.
**Deferred because:** one state carried by `SessionFacts` and mapped once by the assembly would change measured results on both hosts (a Codex subagent that ran nothing would read complete), which needs a ruling and field runs, not a clean-up pass.
**Do when:** the next change to either rule, or a real run shows a row the two rules read differently.

### 90. The run window and the Codex turn boundaries are each worked out more than once

Three mechanisms that state one rule each are implemented in several places. The run window (opens at the human turn before the run's start, closes at the first one after its end or at the next allocation) is cut once per source, in `review_transcript._bounded_jsonl_entries` and `review_rollout._window_bounds`, with two documented differences between them. "Where a Codex turn starts and ends" is answered by four readers in `codex_rollout.py` (`own_turns`, `uncovered_output`, `turn_efforts`, `contexts_in_force`), which can disagree on an end entry that carries another turn's id, and `review_rollout.py` asks them one entry at a time. The exemptions for a thread still being written (`_slice`'s half-written last line, `_usage_short`'s open last turn) exist on Codex only and differ between the orchestrator and a child. A smaller case of the same kind: when a session's last ending is not a safe token, `termination.last_stop_reason` is None on Codex and the last safe one on Claude Code.

**Evidence:** the `/simplify` pass on PR #49, 2026-12-21. The costs are not runtime: every pass over a rollout's entries is under 10 ms on a run of 20 subagents.
**Deferred because:** one window cut in `run_payload.py` and one `turn_spans()` reader would change results in the edge cases where the copies differ today, and the window rules went through three review rounds in 1.130.0.
**Do when:** the next change to a window or turn rule, or a third host.

### 91. The safe-token pattern has three copies

`_SAFE_TOKEN`, the gate on which strings a manifest or an upload may carry, is written in `scripts/analysis/run_payload.py`, in `scripts/analysis/review_metrics/sanitize.py` and, since 1.130.0, in `scripts/review/manifest_sections.py`, which also has `_safe_effort`, the same check under another name. A test holds the copies equal.

**Evidence:** the `/simplify` pass on PR #49, 2026-12-21.
**Deferred because:** one standard-library module under `scripts/review/` read by all three is possible within the import layering, but it becomes an eager load for the review pipeline's telemetry and for the metrics tool, where today no copy of the pattern can fail anything; that trade needs deciding, not slipping into a clean-up.
**Do when:** the pattern next changes, or a fourth reader needs it.

### 92. Four functions of `review_transcript.py` are called only by tests

`correlate_run_agents`, `analyze_subagent` and `analyze_orchestrator_steps`, and `iter_jsonl` which serves them, have no production caller since the Claude Code source became `ClaudeRunSource`; the tests that call them exercise the reader through entry points nothing else uses.

**Evidence:** the `/simplify` pass on PR #49, 2026-12-21 (reference count over the syntax tree, confirmed by grep). The functions predate 1.130.0.
**Deferred because:** removing them means moving their tests onto `ClaudeRunSource`, a rewrite of a large part of `tests/analysis/test_review_transcript.py`.
**Do when:** that test file is next reworked, or one of the four needs changing.

### 93. `aggregate_by_host` returns one of two shapes

`cohort.aggregate_by_host()` returns `(aggregate, None)` for a selection of one host and `(None, {host: cohort})` for several, and `render.format_table()` rebuilds the dict from the first shape to print its heading. Always returning `{host: cohort}`, with `format_json` deriving `aggregate`, would be one shape.

**Evidence:** the `/simplify` pass on PR #49, 2026-12-21.
**Deferred because:** `format_table` and `format_json` take the cohort as an argument in about twenty tests, and the function is exported by the package; the gain is small beside that churn.
**Do when:** the renderer's signature is next changed.

### 94. A shell command is tokenized a third time to look for a builder envelope

`run_payload._operation` runs `parse_builder_envelope`, which tokenizes each line of every shell command with `shlex`, after the read detector has already tokenized the script. On a Codex run every read is a shell command, so this is about 40 ms of a 0.46 s measurement (7%). A cheap text test for the envelope's required names before tokenizing would skip nearly all of it.

**Evidence:** profile of one Codex run of 1,578 shell commands, 2026-12-21. The code predates 1.130.0, which removed the larger duplicate walk beside it.
**Deferred because:** outside the change under review, and small.
**Do when:** measuring a selection of many Codex runs becomes slow enough to notice.

### 95. Orchestrator usage is stored and shared as `partial` on every run, for one missed response

The usage snapshot is captured at step 11's second pass, while the orchestrator's session is still open, and the orchestrator half is labelled `complete` only when the run's window is closed (`usage_snapshot._measurement_view`). So every stored manifest and every shared one reads `orchestrator: partial`, and the label says nothing about how much is missing. What is missing from the run itself is one response, the one that issues the step 12 call. The rest of what a later re-measurement adds comes after the run's recorded end: the closing message that presents the review and, in a chained `/pr-review-and-test`, the hand-off to the test run, because the settled window runs to the next human turn or the next run's allocation. Nothing re-measures or uploads again after the session ends, so the shared figure stays the capture-time one. Capturing at step 12 and ending the orchestrator's window at the run's recorded end is the shape of a fix; it changes what a run's orchestrator usage means for the re-measurement, and it needs the response that issues the step 12 call to be on disk when that call runs, which has not been checked.

**Evidence:** none of 245 stored manifests reads `orchestrator: complete` (213 `partial`, 3 `missing`, 29 with no usage section), 2026-12-21. On four Claude Code runs of 2026-12-18 and 2026-12-21 the capture came 8 to 11 seconds before the run's recorded end and missed one response inside it, 180K to 270K tokens with about 1K of output, 2.4% to 3.1% of the orchestrator's total; re-measured after the session settled, eleven December runs gained 5% to 13% of all orchestrator tokens and 4% to 8% of output. Codex runs were not broken down this way.
**Deferred because:** the label is true and the figure is a lower bound within about 3% of the run's own total, and a fix moves the end of the orchestrator's window, which is a ruling on what the run covers.
**Do when:** shared orchestrator figures are compared across runs or hosts closely enough for 3% to matter, or the usage capture is next changed.
