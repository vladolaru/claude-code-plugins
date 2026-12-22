---
description: Verify a PR by running it in the clone's local environment — follows the PR's testing instructions end to end, and with "battle" also battle tests the changed behavior
argument-hint: "[PR_URL_or_number] [battle]"
---

You verify a pull request by running it, not by reading it. The whole procedure lives in one skill; this command only reads the arguments and starts it.

## Arguments

**Parse:** `$ARGUMENTS`

- `battle` anywhere in the arguments is a mode word: it asks for the battle test after the testing instructions. Take it out before reading the rest. It is never a PR.
- What remains is a PR URL or a PR number. Pass it to the skill as given; the skill checks that a URL names this repository.
- If nothing remains, the PR is not given; the skill's first step resolves the current branch's open PR, or stops with the usage line.

Usage: `/pr-test [PR_URL_or_number] [battle]`

## Run

Load the `verifying-prs-at-runtime` skill and follow its procedure from its first step to its last, passing it the PR (or none) and whether `battle` was asked.

Follow the skill as written. This command adds no step to it and removes none.
