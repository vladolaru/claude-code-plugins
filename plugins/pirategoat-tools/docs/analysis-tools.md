# Analysis and observability tools

Read this when you need to understand reviewer-agent behavior from raw session logs, measure review runs, or change anything under `scripts/analysis/`. Each script's `--help` and module docstring is the authoritative interface description; this document is the map and the measurement contract.

Paths below are relative to `plugins/pirategoat-tools/`; prefix them when your shell is at the repository root.

| Script | Answers | Test after changing it |
|---|---|---|
| `scripts/analysis/review_run_metrics.py` | Per-run and cohort review metrics from durable manifests, with optional enrichment from the run's session files | `tests/analysis/test_review_run_metrics.py`, `tests/review/test_review_run_fixtures.py` |
| `scripts/analysis/review_transcript.py` | The Claude Code session source: a run's facts from its transcripts | `tests/analysis/test_review_transcript.py`, `tests/analysis/test_session_metrics.py` |
| `scripts/analysis/review_rollout.py` | The Codex session source: a run's facts from its rollouts | `tests/analysis/test_review_rollout.py`, `tests/analysis/test_usage_snapshot.py`, `tests/analysis/test_review_run_metrics.py` |
| `scripts/analysis/run_payload.py` | The host-neutral payload assembly, call analysis and session-source interface | `tests/analysis/test_run_payload.py`, `tests/analysis/test_review_transcript.py`, `tests/analysis/test_review_rollout.py`, `tests/analysis/test_review_run_metrics.py` |
| `scripts/analysis/shell_reads.py` | Which files a shell command certainly read, and which lines; host-neutral | `tests/analysis/test_review_transcript.py`, `tests/analysis/test_review_rollout.py` |
| `scripts/analysis/usage_maps.py` | What a usage map is and how maps add; standard library only | `tests/analysis/test_run_payload.py`, `tests/analysis/test_review_transcript.py`, `tests/analysis/test_review_rollout.py`, `tests/analysis/test_usage_snapshot.py`, `tests/analysis/test_review_run_metrics.py` |
| `scripts/analysis/usage_snapshot.py` | One run's token usage, captured into its run directory | `tests/analysis/test_usage_snapshot.py`, `tests/review/test_orchestration_hygiene.py`, `tests/review/test_telemetry.py` |
| `scripts/analysis/session_analyzer.py` | Tool-call sequences and file-read patterns of subagent dispatches (retains prose; local use only) | `tests/analysis/test_session_analyzer.py` |
| `scripts/analysis/session_metrics.py` | Runtime, model, cache tokens and verdict per session transcript | `tests/analysis/test_session_metrics.py` |
| `scripts/analysis/codex_rollout.py` | Shared reader for Codex rollout files; the only module that knows that schema | `tests/analysis/test_codex_rollout.py`, `tests/analysis/test_review_rollout.py`, `tests/analysis/test_review_run_metrics.py` |
| `scripts/analysis/codex_session_analyzer.py`, `codex_session_metrics.py` | The Codex equivalents of the two session tools; metric names match so figures share a table | `tests/analysis/test_codex_session_scripts.py` |

## `review_run_metrics.py`

The supported review-pipeline run and cohort interface. It prefers durable `*.manifest.json` telemetry sidecars, falls back to privacy-reduced legacy JSONL records, and can enrich an exact run from its session files (Claude Code transcripts or Codex rollouts, see [Session sources](#session-sources)) without weakening the pipeline-native measurements when transcripts are unavailable. The CLI is a thin entry point; the implementation is the `scripts/analysis/review_metrics/` package, whose imports flow one way only:

```text
contracts -> sanitize -> usage -> load -> {measure, cohort} -> render -> cli
```

`contracts.py` loads external contracts (telemetry, dispatch_status, and `usage_maps.py` for the usage vocabulary and the one usage sum), each host's session source (`_session_source`), and shared constants; it loads the contracts and `usage_maps.py` eagerly, so one that cannot load fails the tool, and the sources lazily, so a source that cannot load (or `codex_rollout.py`, which only the Codex source imports) fails only its host's runs, while a shared base that cannot load (`run_payload.py`, `shell_reads.py`) fails transcript metrics for every host; `sanitize.py` holds field-level sanitizers and strict validators; `usage.py` token-usage accumulation; `load.py` manifest and JSONL discovery, the lifecycle overlay, `load_runs`, and `load_shared_runs` (the `v1/<login>/` shared-clone reader, which reuses the local grouping, conflict-resolution and limit rules and follows no symlink); `measure.py` per-run measurement and transcript enrichment; `cohort.py` cross-run aggregation; `render.py` table and JSON rendering; `cli.py` argument parsing.

```bash
python3 scripts/analysis/review_run_metrics.py --last 30
python3 scripts/analysis/review_run_metrics.py --last 30 --format json --output "$TMPDIR/review-runs.json"
python3 scripts/analysis/review_run_metrics.py --run-id <run-id> --no-transcripts
python3 scripts/analysis/review_run_metrics.py --shared-dir <clone-of-the-telemetry-repo>
```

`--log-dir` and `--shared-dir` are mutually exclusive: the first reads this machine's runs, the second a clone of the shared telemetry repository as a per-engineer cohort, attributing each run to the uploader login its `v1/<login>/` path carries and counting a run uploaded under two logins once. Transcript enrichment is always off for a shared source, since uploads null the session id.

**Transcript enrichment is bounded to explicit queries.** It costs one session discovery plus a full transcript parse per run, so a query without `--last` or `--run-id` reports the transcript family as `disabled` and prints how to enable it. The cohort itself is never truncated.

**The JSON report is local operational output, not a share-safe export.** It retains `repo_path`, `output_dir`, `session_id`, Git identifiers, and free-form orchestrator adjustment reasons because they are measurement evidence. Redact before sharing outside the local trusted context.

### Measurement contract

- Telemetry and manifest fields are authoritative for run identity, planner versus orchestrator adjustments, the generated-scope assignment, lifecycle, outcomes, critic verdict, and wall time.
- The `synthesis_agents` family (reconciliator and decision critic) is deliberately separate from `lifecycle` (reviewer `agent_start`/`agent_complete` events). Neither synthesis agent produces those events or appears in a dispatch plan, so folding them in would corrupt every reviewer count. Its durations run from the step marker to the completion artifact's mtime. The marker is written at the end of the step's script work, before the orchestrator registers its notes and issues the `Agent` call, so `duration_ms` includes that gap; `dispatch_lag_ms` measures the gap separately from the orchestrator transcript's dispatch timestamp, and is `None` whenever that transcript is unavailable or uncorrelated. A run predating the family reports `missing`, never a zero-duration phase. Quick mode commits the pipeline's own `SKIPPED` verdict without a dispatch marker and creates no row; a dispatched critic whose usable verdict never appears records `stalled` with no duration and degrades the run. Historical `SKIPPED` rows are counted separately as `skipped_runs` and excluded from `total_ms`/`mean_ms`.
- `reviewer_agents` carries one row per reviewer the lifecycle started with `attempts` (the transcript's correlated dispatch count, which can exceed `lifecycle.starts_by_agent` when a dispatch died before bootstrap) and `final_model` (the last dispatch's model), both `None` when the transcript is unavailable or never correlated the agent; there is no saved flag, because lifecycle plus `termination` already say whether an agent finished without saving or died.
- **Two distinct `usage` keys**, separate the same way: `measured["usage"]` (`availability.usage`) is the durable per-run snapshot projected from `usage-snapshot.json` through `manifest_sections.build_usage_manifest`, while `measured["transcript"]["usage"]` (`metric_availability.usage`) is the live transcript-derived family `measure_run()` computes fresh on every call. `usage_snapshot.py` bridges them: its capture calls `measure_run()`, then reads `measured_run["transcript"]["usage"]` to write the durable snapshot that later becomes `measured["usage"]`. At capture time the return value carries both keys side by side, the former near-always `None`, so an edit that read the former would silently capture nothing while looking plausible.
- There are no human overrides in this flow. Deterministic planning runs first; the orchestrator may then add or skip agents and supplies the reasons.
- Lifecycle `agents.incomplete` is a deterministic sorted multiset with one repeated name per unmatched start execution; `incomplete_count` measures executions, `incomplete_identities` unique names, `incomplete_by_agent` per-agent multiplicity. Complete manifests require the exact start-minus-completion multiset and suppress sibling overlays. Running manifests remain partial; the consumer may overlay only a strictly validated same-run JSONL lifecycle suffix after proving the sidecar arrays are exact causal prefixes, and must reduce fresh events without retaining raw prose or scope paths. Malformed, foreign, prefix-inconsistent, or chronologically invalid siblings fail closed for lifecycle only.
- Dispatch `adjustment_rate` measures changed agents over the full compared-agent union; `planner_removal_rate` measures removed agents over planner-dispatched candidates for comparable runs. Wall durations above one year are treated as implausible missing data.
- Valid plans with different agent identity sets disable adjustment comparison and carry only sorted identity-to-status projections. Ingestion rederives both dispatch counts from those projections, requires exact mismatch metadata, and fails malformed projections closed for the dispatch family without retaining plan prose.
- `tool_failures` lists every failed call as evidence, but a non-zero exit that is the program's documented answer is listed under its own category and left out of the cohort's `total`, `recovered`, and `partial_observed_total`. There are two. `poll_outcome`: `agents_status.py` exits 2 while agents are still running and 3 when a `--wait` window expires, and the hosts flag both as errors. `search_miss`: a `grep`, `egrep`, `fgrep`, `rg` or `git grep` that ran alone in its call, exited 1 and printed nothing, recognised the same way on both hosts. A miss that printed something or ran inside a compound command stays a failure, so the count is a lower bound. Read `run_payload._is_search_miss`'s docstring before changing what counts. The hosts differ in where a miss lands. On Claude Code the harness records a lone `grep` or `rg` that found nothing as a success (888 of 888 over 30 days of transcripts to 2026-12-20), so it is no failure row at all. On Codex every search goes through the shell, so every miss is a failure row, and a lone one that printed nothing is listed as `search_miss`: on three real Codex review runs (2026-12-20) 27 of 72 counted failures were search misses and 45 remain. Counted totals therefore compare across hosts; the listed rows and `by_category` do not.
- Transcript correlation is optional and exact: session id plus output directory plus a recognized reviewer, reconciliator, or critic identity.
- `lifecycle.inline_diff_lines` is the hunk-line count of each reviewer's scoped diff (bootstrap counts the file it wrote, which equals its sidecars' `inline_diff_lines` summed over the primary and secondary domains, scope.py's fetched count), summed over dispatched reviewers and distinct from the diffstat total `scope.lines` that sizes the tool-call budget. The cohort's `Inline diff lines` column mixes three meanings across versions: scope's fetched count before 1.120.0, what each briefing carried after its cut from 1.120.0 to 1.121.1, and the unfiltered scoped diff from 1.122.0; compare within a release. It is `None` unless every dispatched reviewer carries the count, and the `inline_diff_empty` warning flags a run whose reviewers were handed no diff line while the diffstat said they should have been.
- Each `transcript.agent_usage` row, and the usage snapshot's and manifest's per-agent rows, carry `patch_lines` (the reviewer's `scoped-diff.patch` line count as the Read tool numbers lines), `patch_lines_read` (how many of those lines its successful reads covered) and `in_scope_reads` (distinct in-scope repository files it read by any route). A Read call covers its `offset`/`limit` range. A shell read covers the line range it names when it is a `sed -n`, `head` or `tail -n +A` range on the patch alone, or a `cat` or `nl` of the patch piped into one such stage as the call's only command, its output showing the reader did not fail. A short pipe that shares its call with other commands is not counted: on three real Codex review runs, 59 of 189 short piped reads shared their call. Any other shell read the detector certifies counts the whole patch, so the count can overstate (a range form the detector does not recognise, a `wc -l`) and understate (a shared pipe, a read the detector cannot resolve). Read `shell_reads._bash_read_line_ranges`'s and `shell_reads._short_pipe_read`'s docstrings before changing which reads count or what they cover. Together they show whether a reviewer read its diff or compensated by reading its changed files. Coverage weighs every hunk alike and the patch lists production files before tests, so a reviewer that reads every production hunk and stops in the tests (security and performance on PR 68482, run `26fc`) shows `patch_lines_read` below `patch_lines` without missing its own code; read a short count against where the patch's first test file starts. Each is `None` when unmeasured: no scoped diff, an agent with no scope of its own, or incomplete read evidence.
- Every usage map (an agent's row, the run's total, the per-model and per-step maps, in the transcript payload, the usage snapshot and the manifest) may carry `reasoning_output_tokens`: how many of `output_tokens` the model spent reasoning, from Claude Code's `usage.output_tokens_details.thinking_tokens` and Codex's per-response `reasoning_output_tokens`. It is a part of `output_tokens`, never added to it or to any total, and the cohort's sums leave it out. Present, it is a measured count, 0 included; absent, some response summed into the map recorded no usable count, so the count is unknown, never 0. Read `usage_maps.py`'s module docstring before changing how a usage map is built or summed.
- Each `transcript.agent_usage` row, and the usage snapshot's and manifest's per-agent rows, carry `effort`, and the payload, the snapshot and the manifest carry `orchestrator_effort`: the reasoning effort the session's responses ran at, over the same entries its usage is read from (Claude Code's `effort` on each assistant record, Codex's `effort` on the `turn_context` of each turn that holds a usage record, so a turn with no response adds none; a Codex child's spawn names the effort it asked for, which is not read). It is the one token the host recorded (for example `high` or `xhigh`), `mixed` when the responses ran at more than one, or `None` when none recorded one. Codex's `none` is an effort level it recorded, not a missing value. A subagent's effort is its own: under orchestrators that stayed at `high`, 67 of 1,881 Claude Code subagents and 105 of 479 Codex children ran at another level.
- Every metric family distinguishes complete, partial, missing, and disabled data. Missing data is never a measured zero, and partial observations never enter complete denominators.
- **Legacy reconstruction is frozen.** Review-run legacy segments and identityless-segment recovery are best-effort; their availability families remain the reporting boundary. `session_analyzer.py` reads the finalized `reviewers/<reviewer>/review.json` the builder envelope names, and an artifact it cannot read is unmeasured rather than approximated. A new inference-precision edge is a known limitation, not another hardening round; crashes, privacy or safety failures, or contamination through foreign run, agent, or artifact identity confusion remain bugs, and new precision belongs in producers (manifests, sidecars, shared contracts).
- Stable reports use schema 5. Transcript-derived observed reads remain their exact schema-2 payload; legacy, missing, boolean, or future versions fail closed.
- A cohort never spans hosts, because Claude Code and Codex runs differ in models, token accounting and tools. Each run row carries `host` (`claude` or `codex`, by `contracts._run_host`, so a run that recorded none is a Claude Code run). A selection of one host is one cohort under `aggregate`, as before hosts were told apart; a selection of both has `aggregate: null` and `cohorts_by_host`, one cohort object per host (`cohort.aggregate_by_host`), and the table prints one block per host. Every table opens with a heading that names its host (`## Claude Code`, `## Codex`), a selection of one host included, so a table read on its own says what it measured. The package exports both: `aggregate_cohort` refuses counted rows of more than one host with a `ValueError` naming `aggregate_by_host`, so no caller can add the hosts' totals.
- Generated scope is descriptive, not proof of model reads, and observed reads are always non-exhaustive. Only scope-bearing regular reviewer reads enter the `all`/`in_scope`/`out_of_scope` partition; exact `review-reconciliator`, `decision-reviewer`, and `critic` identities, plus scope-exempt domainless reviewers (`tests-mutation-reviewer`), route to the separate `non_scope_comparable` bucket. Damaged scope-exempt evidence degrades that family, never the scope-comparable one. Near-match names are regular reviewers.
- Reviewer and synthesis read families carry independent completeness, availability, and cohort denominators; the combined `observed_reads` state is complete only when both are.
- Every observed-read entry is one canonical repository-relative path. Absolute, traversal, dot-segment, empty-segment, backslash-separated, drive-prefixed, empty, and control-character paths invalidate the whole read payload; normalized Unicode and spaces are preserved.
- Transcript privacy reduction excludes raw prompt bodies, source and finding prose, commands, and tool-result bodies. It does not make the report path-free or identifier-free.

## Session sources

A run's transcript family is measured from its session files by the session source of the host that ran it: `review_transcript.py` (`ClaudeRunSource`) on Claude Code, `review_rollout.py` on Codex. `measure_run` picks the source by the manifest's `run.host` (`contracts._run_host`; a manifest without it is a Claude Code run), and `contracts._session_source` loads it by exact path once per process. A source turns its host's records into the facts `run_payload.RunSource` defines, and `run_payload.assemble_run_payload()` builds the one payload both hosts share, so every family and warning code is computed by one implementation; where the hosts' records still make a figure differ, the contract above says so (search misses, for example). The base modules import nothing from a source, and their module docstrings are the contract: `run_payload.py` (the source interface, the call record, call analysis, the assembly), `shell_reads.py` (which shell commands count as a read) and `usage_maps.py` (what a usage map is). Each source's module docstring says how it reads its host; `review_rollout.py`'s holds the Codex run window, child correlation and counting rules in full.

What is common to both hosts:

- A shell command is a `Bash` call on both, read by the same detector and the same expected-exit rules. The detector starts each call in the directory the host recorded for it, so a relative read after an inherited `cd` joins the right directory.
- A run's window spans whole human turns: it opens at the turn that triggered the run, closes at the first human turn after `run.ended_at`, and after the run's end also closes at the response that allocates another run, so a `/pr-review-and-test` turn does not charge its `/pr-test` to the review. Two runs started inside one human turn share that turn as their opening, a limit both hosts have. A window that holds no entry at or after `run.started_at` does not hold the run, and the run is `invalid_run_window` on both hosts (`run_payload._holds_the_run`).
- Each response is counted once, by its last record. Model names pass one gate, `run_payload._SAFE_MODEL`, which admits only `claude-` and `gpt-` names, because a model name reaches the opt-in shared upload unchanged; a response on any other model is in the totals and in no by-model bucket.
- The measured view joins the transcript onto each synthesis row as `attempts` (dispatches correlated for that identity) and `final_model` (the model of the last dispatch), both None when the transcript is unavailable or never correlated that agent.
- `termination`, on each dispatched subagent's row (the orchestrator has none), holds that session's endings and API errors in its host's own words, counted and never classified: group by value in the reader, so a failure kind never seen before appears as a new value rather than as a clean run. It is None for a session with a parse or time gap, because a cut-off record would read as a clean ending. `agent_api_error` and `synthesis_redispatch` are raised from it and from the correlation on both hosts.

Where the hosts differ:

| | Claude Code | Codex |
|---|---|---|
| Sessions | The main transcript `<session id>.jsonl` and `<session id>/subagents/agent-<id>.jsonl` under `--sessions-root` | Each thread's rollout under `--codex-sessions-root`. The orchestrator is the thread whose id is `run.session_id` (the Codex adapters pass `CODEX_THREAD_ID`), found by `codex_rollout.find_thread()`; each child by the thread id its parent's `started` item records, through `codex_rollout.find_child_thread()` |
| A run's subagents | `Agent` dispatches whose prompt names the run's output directory and a recognized agent | Children started in the window under `/root/<task name>`, the task name carrying the agent, the run's tag and the attempt, or the bare agent name that runs before 1.128.1 spawned under (kept to this run by the window alone); repository reviewers are those the manifest's `dispatch.agents` planned or that started. A thread id that started twice is no dispatch |
| A subagent's entries | Its transcript inside the run window | Its own entries (a forked child's copy of its parent's history is skipped), up to the first of its turns that started after `run.ended_at`. A child whose history is not `paginated`, a fork that does not record where its own entries start, or a child whose usage is not measured (no usable usage record, and either a sign that a response ran or a damaged line), is an unmeasured row (`agent_transcript_missing`) |
| Effort | `effort` on each assistant record | `effort` on the `turn_context` of each turn that holds a usage record |
| Command output | The tool result's text | `aggregated_output`; none at or above 65,536 bytes, where the host cut it |
| Other tools | `Read`, `Write`, `Edit` and the rest under their own names | `apply_patch`, MCP and web-search items as calls with no input, reported as `Other` in a failure row; an MCP item is named `mcp__<server>__<tool>`, as on Claude Code, so a later success recovers a failure only on the same tool |
| Warning codes of its own | None | `agent_forked_context` (the child started with the orchestrator's history; it is still measured from its own entries) and `agent_nested_subagent_unmeasured` (the child spawned children whose rollouts are not read, so the run's usage is not complete data and the snapshot's subagent half reads `partial`; the assembly raises it from the source's `unmeasured_subagents`) |

How each host's usage record becomes a usage map:

| Usage map key | Claude Code (`message.usage`) | Codex (`token_usage_record.usage`) |
|---|---|---|
| `input_tokens` | `input_tokens` | `input_tokens` − `cached_input_tokens` − `cache_write_input_tokens` |
| `cache_creation_input_tokens` | `cache_creation_input_tokens` | `cache_write_input_tokens` |
| `cache_read_input_tokens` | `cache_read_input_tokens` | `cached_input_tokens` |
| `output_tokens` | `output_tokens` | `output_tokens` |
| `reasoning_output_tokens` | `output_tokens_details.thinking_tokens` | `reasoning_output_tokens` |

Codex's `total_tokens` is not read. A Codex record whose counters give a negative non-cached input makes the session's usage invalid, and so does model output that no usage record follows before its turn ends, a response whose tokens the host never recorded, except the orchestrator's response still in flight at capture time; `review_rollout.py`'s "What is counted" has the rule.

How a session ended, in `termination`:

| | Claude Code | Codex |
|---|---|---|
| `stop_reasons` | Each assistant record's `message.stop_reason`, as written | Each turn's ending: `task_complete`, `turn_aborted_<reason>` (for example `turn_aborted_interrupted`), or `turn_open` for a turn whose end was never written or that is still running |
| `last_stop_reason` | The last record's | The last turn's |
| `api_errors` | Each `isApiErrorMessage` entry's `apiErrorStatus` and `error` | Each completed turn's error token, with no status, since Codex records none |

When a run's sessions cannot be measured at all, the transcript family is `missing` with a reason, which the usage snapshot and the manifest's `usage.reason` carry:

| Reason | Raised by | Meaning |
|---|---|---|
| `missing_session_id` | Both sources | The manifest has no usable `run.session_id` |
| `invalid_run_window` | Both sources | `run.started_at` and `run.ended_at` are not a valid window, or the window cut from the session holds no entry at or after `run.started_at` |
| `session_not_found_or_ambiguous` | Claude Code source | No single main transcript holds the session |
| `rollout_not_found` | Codex source | No readable rollout holds the thread |
| `unsupported_history_mode` | Codex source | The rollout is not `paginated`, the only mode the readers were checked against, or is a fork that does not record where its own entries start |
| `unsupported_multi_agent_version` | Codex source | The multi-agent version in force during the run's window (its turn contexts, and the last one before it when the window's first turn records none) is not `v2`, is not recorded, or is more than one value |
| `usage_records_absent` | Codex source | The window's usage is not measured: a session is measured when it has at least one usable usage record (one that produces a usage map), or when its entries are complete and show no sign of a response; a CLI before 0.153.2 writes no record. A child in that state is an unmeasured row (`agent_transcript_missing`) |
| `transcript_analysis_failed` | `measure_run` | The source, or a base module it imports, could not be loaded, or the source raised while reading |
| `registry_unavailable` | `measure_run` | The agent registry could not be read, so no agent can be recognized |
| `duplicate_run_id_conflict` | `measure_run` | Differing manifests share the run id, so no session can be attributed to it |
| `transcript_unavailable` | `measure_run`, `usage_snapshot.py` | The transcript family was unavailable without a usable reason of its own |
| `manifest_unavailable` | `usage_snapshot.py` | The run's manifest could not be found or read |
| `measurement_failed` | `usage_snapshot.py` | `measure_run` itself raised |
| `capture_failed:<error type>` | `usage_snapshot.py` | The capture raised outside `measure_run` |

The cohort tool also reports `disabled` when transcript enrichment is off (`--no-transcripts`, or a query without `--last` or `--run-id`); the snapshot never turns it off.

Neither source exposes raw prompts, commands, source, findings, or tool-result bodies. Reviewer output evidence paired with `builder_attempted: false` means only that the required Bash path was not observed. On Claude Code, `review_transcript.usage_summary_for_transcript()` is the public token-count wrapper, so every caller counts a streamed response once, and completion-notification usage stays out of totals.

### Settled design questions

Both were raised in review and decided; reopen them only with new evidence.

**On Claude Code, why reconstruct identity from transcripts instead of using the `SubagentStop` / `PostToolUse` hooks?** The hooks emit `agent_id`, `agent_type`, `resolvedModel`, and `totalToolUseCount` directly, which would replace the correlation layer (session discovery, run-window bounding, dispatch-prompt parsing, and its four warning codes) but not transcript parsing itself, since `observed_reads` still requires reading each subagent transcript. The deciding tradeoff: hooks only measure runs after install, while the parser reads history, including the cohort the budget-utilisation baseline is built on. Correlation failure is reported explicitly rather than silently dropping agents from denominators.

**Why does `review_transcript.py` parse session JSONL when `session_analyzer.py` already does?** Their contracts differ: `session_analyzer.py` retains prose for human-facing ad-hoc reports, while the session source must never expose those bodies. JSONL is read by `review_metrics/load.py::_read_jsonl` (plus its strict variant), `review_transcript.py::_read_jsonl` and `_bounded_jsonl_entries`, `session_analyzer.py`, three sites in `session_metrics.py`, and `telemetry.py::_read_events`. Keep them separate because their contracts differ across binary/text input, strict/tolerant failure, and report/skip behavior, while the genuinely shared surface is about 15 lines. Reopen only if a malformed-line-handling fix has to be re-discovered per copy.

## `usage_snapshot.py`

Captures one run's token usage into its run directory as `usage-snapshot.json`. Step 11 invokes it as a subprocess; it is also runnable by hand over a finished run:

```bash
python3 scripts/analysis/usage_snapshot.py --output-dir <run dir> [--sessions-root ~/.claude/projects] [--codex-sessions-root ~/.codex/sessions]
```

It is a thin projection over `review_metrics.measure_run`, never a second correlation implementation. It resolves the run manifest through `ReviewTelemetry.manifest_path` and falls back to `run-config.json` for a `session_id` or a `host` the manifest lacks, so a Codex run made before `run.host` existed is still read from its rollouts. `review_run_metrics.py` reads only the manifest, so it measures such a run as a Claude Code run, which finds no session.

**Why a subprocess seam, not an import.** `scripts/analysis/` already loads `scripts/review/`'s telemetry, dispatch-status, and critic contracts by exact path. Importing the analysis package back into `orchestration.py` would close that loop; the CLI keeps the dependency one-way.

**The two halves are labelled independently.** At finalize every subagent transcript is closed, so subagent usage is complete evidence; the orchestrator is measuring its own still-open session, so its number is partial by construction. The subagent label is derived from subagent-scoped facts (correlated-vs-expected executions plus agent-scoped warning codes), and the orchestrator label is gated on `window.closed`, so a capture-time snapshot can never read `complete`.

**Window substitution.** A running manifest has no `ended_at`, and an unbounded window closes at the first human turn after it opens. The capture substitutes its own instant as the window end in its private view only; the manifest on disk is untouched, and `window.closed` records which kind of window the numbers cover. Re-running over a settled manifest is what upgrades a partial orchestrator half:

- **Monotonic, scoped to the artifact.** A re-run's candidate is compared half by half against the `usage-snapshot.json` already on disk; a candidate that would downgrade either half (most often rotated-out transcripts) is discarded wholesale and the existing file left byte-for-byte untouched. The guarantee protects the file, not the run: deleting the file is an explicit act, and the next capture re-measures from scratch. The CLI's one-line stdout summary carries `written`/`downgrade_avoided`.
- **The manifest follows, through `ReviewTelemetry.reproject_usage()`.** Telemetry projects the snapshot into the manifest's `usage` section once at finalize; a manual re-run calls this method so the manifest keeps one owning module with two entry points, the same shape `critic_adjustments.write_findings` gives the ledger. It patches only the manifest's `usage` key and its `availability.usage` flag through the same `atomic_write_json` primitive, never rebuilding the other sections. Two gates fail closed with no write: `status == "complete"` (a running manifest is `finalize()`'s alone, so the in-pipeline step-11 call is a no-op and `finalize()`'s full rebuild moments later settles `usage`) and `schema == EVENT_SCHEMA`. The outcome surfaces on stdout as `manifest_reprojection`, a reason string (`written`/`absent`/`not_settled`/`unsupported_schema`/`io_failure`) rather than a bool, and no non-written reason becomes a nonzero exit; the snapshot's own write path does fail loudly, because that write is the CLI's reason for existing.

**Availability doctrine.** An unreadable, absent, or session-less run still writes the artifact with `missing`, null payloads and the source's `reason`: a recorded absence, distinct from a run that never attempted the capture. A Codex run is read from its rollouts under `--codex-sessions-root` (default `$CODEX_HOME/sessions`, else `~/.codex/sessions`, which is what the pipeline's steps 9 and 11 use, since they pass no root). Per-model buckets key on the dispatched model (`claude-opus-5[1m]`), not the per-message model inside the transcript, because the bracketed variant is separately priced. The orchestrator is never dispatched, so its half has its own map, `orchestrator_usage_by_model`, keyed by the model each of its responses reports: it says which model ran the session and shows a switch in the middle of a run, but cannot tell the context-window variant, and it is `None` whenever it cannot account for the orchestrator's total. The two maps stay separate so `usage_by_model` keeps summing to `subagent_totals`.

The snapshot reaches two durable surfaces, the manifest's `usage` section and a compact `usage` block in `pipeline-result.json` (a pirategoat-bot consumer surface), both projected through `manifest_sections.build_usage_manifest()`. Step 11 may capture twice because its settlement pass is re-entered, but only the post-report pass publishes the compact block.

## `session_analyzer.py`

Parses subagent JSONL logs to extract tool-call sequences, categorize behavior, and generate efficiency metrics. Per dispatch it reports the categorized tool sequence (git-grep, git-show, git-log, git-diff, bootstrap, file-read-bash, file-list, other), the dispatch classification (reviewer, reconciliator, crashed), file-read patterns, output-file details (the Write tool or the canonical Bash builder heredoc, with the review read from the `reviewers/<reviewer>/review.json` its envelope names), and aggregate statistics. Output is `text` (default) or `json`.

```bash
# --sessions-dir is the project's absolute path with "/" replaced by "-"
python3 scripts/analysis/session_analyzer.py --sessions-dir ~/.claude/projects/<encoded-project-path> --agent patterns-reviewer --limit 20
python3 scripts/analysis/session_analyzer.py --sessions-dir ~/.claude/projects/<encoded-project-path> --agent security-reviewer --format json
python3 scripts/analysis/session_analyzer.py --sessions-dir ~/.claude/projects/<encoded-project-path> --limit 5 --output "$TMPDIR/analysis.txt"
```

## `session_metrics.py`

Extracts runtime, model, cache tokens, and verdict from session transcripts. Agent type is read from the host's `agent-<id>.meta.json` before transcript inference, and token counts use `review_transcript.usage_summary_for_transcript()` rather than a second per-record parser.

## Codex session tools

`codex_rollout.py` holds the shared primitives for Codex rollout files: thread metadata parsing, date-windowed discovery, single-pass thread scan (token totals from the per-response `token_usage_record` entries), tree building, and the readers a run measurement takes a thread's own entries through (per-response usage, turns, spawns, commands, other tool items). It is deliberately separate from the Claude Code readers (different schema, different discovery model, small shared surface). `codex_session_analyzer.py` traces one thread tree in depth; `codex_session_metrics.py` emits one row per thread plus a roll-up by agent role.

```bash
python3 scripts/analysis/codex_session_analyzer.py --cwd /path/to/project            # newest thread tree for one project
python3 scripts/analysis/codex_session_analyzer.py --thread-id <thread-id> --format json
python3 scripts/analysis/codex_session_metrics.py --agent code-reviewer --since 30 --format markdown
```

## Session data locations

Claude Code stores transcripts separately from the durable review run directories:

```text
~/.claude/projects/<encoded-project-path>/   # absolute path with "/" replaced by "-"
├── {session-uuid}.jsonl           # main session transcript
├── {session-uuid}/
│   ├── subagents/
│   │   └── agent-{id}.jsonl       # one per dispatched agent; line 1 is the dispatch prompt
│   └── tool-results/
│       └── {hash}.txt             # cached tool results
```

Codex writes each thread to a rollout of its own, with no per-project partitioning: `cwd` is a field of the `session_meta` on line 1. A subagent is a rollout beside every other, linked to its parent by the parent's thread id in its `session_meta` and by the `SubAgentActivity` items in the parent's rollout; a forked one opens with a copy of its parent's history, and its own entries start at `subagent_history_start_ordinal`. A live rollout grows while being read, so the session tools skip a subagent rollout written to in the last five minutes, and keep a live root, flagged, so its finished children stay reachable (`--include-active` keeps everything). A run measurement reads the orchestrator's rollout while it is still being written, bounded by the run's window, and counts a half-written last line as a parse gap only once the run is settled; a child's, once the run is settled or the child's own last turn has ended.

```text
~/.codex/sessions/YYYY/MM/DD/
└── rollout-{ISO-timestamp}-{thread-id}.jsonl
```
