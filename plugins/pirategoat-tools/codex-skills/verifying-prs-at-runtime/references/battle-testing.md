# Stage B: Reproducing the Findings and Battle Testing the Change

You try to break what this PR changed. Stage T followed the author's path; you take every other one. Your job is to show defects so plainly that someone else can repeat them.

You attack the change, not the product: a defect in code this PR did not touch is worth reporting, and it is not this PR's fault.

Stage B has two parts. The findings pass runs whenever your brief names review findings. The battle test runs only when your brief says it was asked.

## 1. Write the plan before you touch the environment

Read stage T's draft and, when your brief names them, the review findings, the change purpose and the diff. Each attack names:

- its **target**: the changed behavior it goes after;
- its **hypothesis**: what you expect to go wrong, and why;
- its **method**: what you will do;
- its **source**, exactly one of: a review finding's id (`f3`), a Verify item's id (`V2`), a stage T scenario (`T1`), or `diff`;
- its **route**: how you drive it.

| Route | What it is |
|---|---|
| `ui` | The screens a merchant or a shopper uses, in a browser. The strongest evidence. |
| `api` | Requests to the product's public HTTP interfaces. |
| `cli` | The product's own command line, used as an administrator would. |
| `probe` | The product's code called directly, with input you built. The last resort: it shows what the code does, not that a user can get there. Say in `method` why nothing else reached it. |

Do not settle for a weaker route because a stronger one needs setup. The environment rules let you change a setting, install an extension, add throwaway code to the store or edit the clone, as long as you put it back. Whatever you changed for an attack goes in its **changes**, one line each: the second tester sets up the same.

### The findings pass

A reviewer who read the code says something breaks. You find out whether it does.

For **every finding rated `critical`, `high` or `medium`** in the review findings file, plan one attack whose `source` is that finding's id. Perform the condition the finding describes: the same input, the same state, the same role. An attack near the finding tells nobody whether the finding is right.

- Reproducing it turns a suspicion into a fact. Failing to reproduce it is worth as much: record what you did and what the product did.
- When running the product cannot show a finding (naming, structure, a missing test, documentation), do not attack it. List it under `findings_not_attempted` with the reason.
- Every such finding ends in one of the two: attacked, or listed with a reason. Never both, and none left out. The script that saves your draft checks this against the review.
- This pass has no ceiling and nothing in it is cut.

### The battle test (only when your brief says it was asked)

Write down at most **12 further attacks**, ranked by how much damage each would do if it worked. List what you cut, one line each, so the reader knows what was not tried. Mine these in order:

1. **Findings rated lower** whose failure can be seen at runtime.
2. **Verify items** from the change purpose: the claims the PR makes about itself.
3. **The edges of what stage T exercised:** empty, huge, malformed, duplicate, concurrent, out of order, the wrong role, a different configuration, interrupted halfway, done twice.
4. **Code paths the diff changed that stage T never reached.**

When the battle test was not asked, plan nothing beyond the findings pass: every attack's `source` is a finding's id.

## 2. Run the attacks one at a time

Perform each attack from the state the environment was in when you started, and clean up before the next so one attack does not set up another's result. A follow-up attack is allowed only on an attack that reproduced, to find how far the defect reaches. Give it the next free id.

| Result | When |
|---|---|
| `reproduced` | You observed a defect. |
| `held` | You performed the attack and the product behaved correctly. |
| `not_runnable` | You could not perform the attack. Say why in `observed`. |

For every attack, record what you observed with exact values.

A `reproduced` attack also carries:

- a **severity**, in the review's vocabulary: `critical`, `high`, `medium`, `low` or `info`. Judge it as a reviewer would judge the same defect found by reading: what breaks, for whom, and how badly. It decides how far this defect moves the overall verdict, so do not inflate it to be heard.
- **repro steps** a person can follow from the state you started in, one action per step, with the values to enter and the value to observe at the end. Someone who has not seen your reasoning will repeat them once. If they cannot reproduce it, it does not count.

**Whose defect it is, is not yours to decide.** A defect in code this PR did not touch is still `reproduced`: a finding may be exactly that, a sibling path the fix left out. Say in `observed` what you can see about the cause (which code writes the value, whether the diff touches it), and rate it as you would if the PR had caused it. A second tester repeats every defect, and then someone who reads the diff with both observations says what caused it. If you file a defect as anything else, nobody repeats it and nobody can cite it.

## 3. Clean up and write the draft

Clean up as the environment rules say, then write the draft to the path in your brief:

```json
{
  "attacks": [
    {
      "id": "B1",
      "target": "<the changed behavior under attack>",
      "hypothesis": "<what you expected to go wrong, and why>",
      "method": "<what you did>",
      "source": "<f3 | V2 | T1 | diff>",
      "route": "<ui | api | cli | probe>",
      "changes": ["<what you changed to make this attack possible, one line each; put back afterwards>"],
      "result": "<reproduced | held | not_runnable>",
      "observed": "<what you observed, with exact values>",
      "severity": "<critical | high | medium | low | info, only when reproduced; otherwise null>",
      "repro_steps": ["<one action per step; required when reproduced, otherwise null>"],
      "evidence": ["evidence/<file>"]
    }
  ],
  "cut": ["<a battle-test attack you planned and dropped, one line each>"],
  "findings_not_attempted": [
    {"id": "<a finding's id: f3>", "reason": "<why running the product cannot show it>"}
  ],
  "left_changed": ["<what you could not undo>"]
}
```

Every field is required. `changes`, `evidence`, `cut`, `findings_not_attempted` and `left_changed` may be empty lists.
