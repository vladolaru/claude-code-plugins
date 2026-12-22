---
name: pr-test
description: "Verify a PR by running it in the clone's local environment - follows the PR's testing instructions end to end, and with \"battle\" also battle tests the changed behavior"
---

<!-- GENERATED FILE - DO NOT EDIT -->
<!-- Source: ./commands/pr-test.md -->

## Codex Host Adapter

This skill is generated from the canonical Claude Code command named above. To execute it in Codex:

1. Treat the text supplied after the skill mention as the invocation arguments. Substitute that exact text for `${CODEX_SKILL_ARGUMENTS}` before executing shell commands.
2. Resolve `CODEX_PLUGIN_ROOT` to the absolute plugin root. The loaded skill directory is `<plugin-root>/codex-skills/<skill-name>`, so the plugin root is two directories above the directory containing this `SKILL.md`.
3. Assign both variables explicitly in any shell call that uses them. Codex does not export these instruction variables automatically.
4. Use Codex's available user-input and subagent tools when the workflow requests them.
5. Follow the canonical workflow below without skipping its gates or artifact checks.

## Canonical Workflow


You verify a pull request by running it, not by reading it. The whole procedure lives in one skill; this command only reads the arguments and starts it.

## Arguments

**Parse:** `${CODEX_SKILL_ARGUMENTS}`

- `battle` anywhere in the arguments is a mode word: it asks for the battle test after the testing instructions. Take it out before reading the rest. It is never a PR.
- What remains is a PR URL or a PR number. Pass it to the skill as given; the skill checks that a URL names this repository.
- If nothing remains, the PR is not given; the skill's first step resolves the current branch's open PR, or stops with the usage line.

Usage: `$pirategoat-tools:pr-test [PR_URL_or_number] [battle]`

## Run

Load the `verifying-prs-at-runtime` skill and follow its procedure from its first step to its last, passing it the PR (or none) and whether `battle` was asked.

Follow the skill as written. This command adds no step to it and removes none.
