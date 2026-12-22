# Stage Experiments: Reproducing the Findings and Battle Testing the Change

You look for where the behavior this PR changed goes wrong. Stage Testing followed the author's path; you take every other one. Your job is to show defects so plainly that someone else can repeat them.

You test the change, not the product. A defect you meet elsewhere is still worth reporting, in the same way; someone else says what caused it.

Stage Experiments has two parts. The findings pass runs whenever your brief names review findings. The battle test runs only when your brief says it was asked.

## 1. Write the plan before you touch the environment

Read Stage Testing's draft and, when your brief names them, the review findings, the change purpose and the diff. The review findings file is the review's whole record: read its `findings` list only (each finding's `id`, `severity`, `title`, `description`, `file` and `line`). Each experiment names:

- its **target**: the changed behavior it goes after;
- its **hypothesis**: what you expect to go wrong, and why;
- its **method**: what you will do;
- its **source**, exactly one of: a review finding's id (`f3`), a Verify item's id (`V2`), a Stage Testing scenario (`T1`), or `diff`;
- its **route**: how you drive it.

| Route | What it is |
|---|---|
| `ui` | The screens a merchant or a shopper uses, in a browser. The strongest evidence. |
| `api` | Requests to the product's public HTTP interfaces. |
| `cli` | The product's own command line, used as an administrator would. |
| `probe` | The product's code called directly, with input you built. The last resort: it shows what the code does, not that a user can get there. Say in `method` why nothing else reached it. |

Do not settle for a weaker route because a stronger one needs setup: the environment rules say what you may change to build it. Whatever you changed for an experiment goes in its **changes**, one line each: the second tester sets up the same.

### The findings pass

A reviewer who read the code says something breaks. You find out whether it does.

For **every finding rated `critical`, `high` or `medium`** in the review findings file, plan one experiment whose `source` is that finding's id. Perform the condition the finding describes: the same input, the same state, the same role. An experiment near the finding tells nobody whether the finding is right.

- Reproducing it turns a suspicion into a fact. Failing to reproduce it is worth as much: record what you did and what the product did.
- When running the product cannot show a finding (naming, structure, a missing test, documentation), do not plan an experiment for it. List it under `findings_not_attempted` with the reason.
- Every such finding ends in one of the two: tried in an experiment, or listed with a reason. Never both, and none left out. The script that saves your draft checks this against the review.
- Nothing in this pass is skipped.

### The battle test (only when your brief says it was asked)

Plan every experiment worth making, ranked by how much harm the defect each one looks for would do, and run them in that order. There is no fixed number: a small change may deserve five, a change to how money moves may deserve thirty. Mine these in order:

1. **Findings rated lower** whose failure can be seen at runtime. These are not owed: listing one you leave alone under `findings_not_attempted` is allowed and never required.
2. **Verify items** from the change purpose: the claims the review rests on, the author's and its own.
3. **The edges of what Stage Testing exercised:** empty, huge, malformed, duplicate, concurrent, out of order, the wrong role, a different configuration, interrupted halfway, done twice.
4. **Code paths the diff changed that Stage Testing never reached.**

**An experiment you planned may be skipped for one of three reasons only,** and the draft records each one with its reason:

| Reason | When |
|---|---|
| `cannot_run` | The rules, the brief's cautions or the environment make it impossible, and nothing you are allowed to change gets you there. Say what stands in the way. |
| `out_of_scope` | It is not about anything this PR changes. Say what it is about. |
| `shown_by` | A step or another experiment already shows the same thing. Name it in `by`, and say in `detail` what makes it the same: the code that runs and the input it gets, not a resemblance. |

"It would take long", "it is probably fine" and "it is a variant" are not reasons. A setup you would have to build is not `cannot_run`: build it, as the environment rules allow.

If you have to stop before the plan is done, leave the experiments you did not reach as they are in the draft, `pending`, and say in your reply that you stopped. A draft with an experiment still `pending` is not finished: you will be asked to continue from it. An experiment leaves the plan only with a result, or as skipped with its reason.

When the battle test was not asked, plan nothing beyond the findings pass: every experiment's `source` is a finding's id.

**The plan is the first version of your draft.** Before the first experiment, write the draft (section 3) with every planned experiment, each with the result `pending` and an `observed` of "not reached yet", and with every one you skipped. Rewrite it after each experiment, so nothing is lost if you have to stop. `pending` is no answer, and no experiment keeps it.

## 2. Run the experiments one at a time

Perform each experiment from the state the environment was in when you started, and clean up before the next so one experiment does not set up another's result. A follow-up experiment is allowed only on an experiment that reproduced, to find how far the defect reaches. Give it the next free id.

| Result | When |
|---|---|
| `reproduced` | You observed a defect. |
| `held` | You performed the experiment and the product behaved correctly. |
| `not_runnable` | You could not perform the experiment. Say why in `observed`. |

**An experiment on a finding answers the finding.** When the product does what the finding says it does, the outcome it predicts included, the result is `reproduced`, even where no harm follows: a finding may say only that a check is missing or that a request is let through, and predict nothing worse. Then the `defect` sentence says what the product does and that you saw nothing worse follow, and the severity is yours to rate (`info` when nobody is harmed). `held` on a finding means the product did not do what the finding says. A finding you showed to be true and recorded as `held`, because the outcome was harmless, is reported as never exercised: nobody repeats a `held` experiment, and nothing can cite it as support.

For every experiment, record what you observed with exact values.

**When your result contradicts Stage Testing's** on the same behaviour (its step showed something working that your experiment shows broken, or the other way round), find out why before you write it down. Compare how each of you set up the store, the order of the changes and the role you used. Write the difference you found in `observed`, or that you found none. "Timing" or "a flaky load" is a finding only when a repeat shows it.

A `reproduced` experiment also carries:

- **the defect, in one sentence** (`defect`): what goes wrong and for whom, so that someone who was not there would know it when they saw it ("A shopper whose payment check takes longer than 5 s is shown no payment method"). State the harm. Leave out how you reached it and what caused it. The second tester is asked whether this sentence is true, and nothing else, so details that may differ on a second visit (the wording on the page, a timing, a count) belong in `observed`. The sentence also names the defect in the report.
- a **severity**, in the review's vocabulary: `critical`, `high`, `medium`, `low` or `info`. Judge it as a reviewer would judge the same defect found by reading: what breaks, for whom, and how badly. It decides how far this defect moves the overall verdict, so do not inflate it to be heard.
- **repro steps** a person can follow from the state you started in, one action per step, with the values to enter and the value to observe at the end. Someone who has not seen your reasoning will repeat them once. If they cannot reproduce it, it does not count.

**Whose defect it is, is not yours to decide.** A defect in code this PR did not touch is still `reproduced`: a finding may be exactly that, a sibling path the fix left out. Say in `observed` what you can see about the cause (which code writes the value, whether the diff touches it), and rate it as you would if the PR had caused it. When you suspect the PR did not cause it and the check is cheap, show it: revert the PR's hunk, repeat the steps, put the hunk back, and say in `observed` what happened with the change out. You are the only one who can run the product without this change. A second tester repeats every defect, and then someone who reads the diff with both observations says what caused it. If you file a defect as anything else, nobody repeats it and nobody can cite it.

## 3. Clean up and write the draft

Clean up as the environment rules say, then write the draft to the path in your brief:

```json
{
  "experiments": [
    {
      "id": "E1",
      "target": "<the changed behavior being tested>",
      "hypothesis": "<what you expected to go wrong, and why>",
      "method": "<what you did>",
      "source": "<f3 | V2 | T1 | diff>",
      "route": "<ui | api | cli | probe>",
      "changes": ["<what you changed to make this experiment possible, one line each; put back afterwards>"],
      "result": "<reproduced | held | not_runnable>",
      "observed": "<what you observed, with exact values>",
      "defect": "<the defect in one sentence, only when reproduced; otherwise null>",
      "severity": "<critical | high | medium | low | info, only when reproduced; otherwise null>",
      "repro_steps": ["<one action per step; required when reproduced, otherwise null>"],
      "evidence": ["evidence/<file>"]
    }
  ],
  "skipped": [
    {
      "experiment": "<the experiment you planned, in one line>",
      "reason": "<cannot_run | out_of_scope | shown_by>",
      "by": "<for shown_by, the step or experiment that shows it: T1, T1.2 or E3; otherwise null>",
      "detail": "<what stands in the way, what it is about, or what makes the other one the same>"
    }
  ],
  "findings_not_attempted": [
    {"id": "<a finding's id: f3>", "reason": "<why running the product cannot show it>"}
  ],
  "left_changed": ["<what you could not undo>"]
}
```

Every field is required. `changes`, `evidence`, `skipped`, `findings_not_attempted` and `left_changed` may be empty lists.
