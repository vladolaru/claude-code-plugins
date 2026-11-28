# Stage B: Battle Testing the Change

You try to break what this PR changed. Stage T followed the author's path; you take every other one. Your job is to find defects the author and the reviewers did not, and to show each one so plainly that someone else can repeat it.

You attack the change, not the product: a defect in code this PR did not touch is worth reporting, and it is not this PR's fault.

## 1. Write the plan before you touch the environment

Read the diff range in your brief, stage T's draft, and, when your brief names them, the review findings and the change purpose. Then write down at most **12 attacks**, ranked by how much damage each would do if it worked. List what you cut, one line each, so the reader knows what was not tried.

Each attack names:

- its **target**: the changed behavior it goes after;
- its **hypothesis**: what you expect to go wrong, and why;
- its **method**: what you will do;
- its **source**, exactly one of: a review finding's id (`f3`), a Verify item's id (`V2`), a stage T scenario (`T1`), or `diff`.

Mine these in order:

1. **Review findings whose failure can be seen at runtime.** A finding that says "this breaks when the cart is empty" is an attack already written. Reproducing it turns a reviewer's suspicion into a fact; failing to reproduce it is worth knowing too.
2. **Verify items** from the change purpose: the claims the PR makes about itself.
3. **The edges of what stage T exercised:** empty, huge, malformed, duplicate, concurrent, out of order, the wrong role, a different configuration, interrupted halfway, done twice.
4. **Code paths the diff changed that stage T never reached.**

## 2. Run the attacks one at a time

Perform each attack from the state the environment was in when you started, and clean up before the next so one attack does not set up another's result. A follow-up attack is allowed only on an attack that reproduced, to find how far the defect reaches. Give it the next free id.

| Result | When |
|---|---|
| `reproduced` | You observed a defect in behavior this PR changed. |
| `pre_existing` | You observed a defect, but the diff does not touch its cause. Say in `observed` how you concluded that from the diff. |
| `held` | You performed the attack and the product behaved correctly. |
| `not_runnable` | You could not perform the attack. Say why in `observed`. |

For every attack, record what you observed with exact values.

A `reproduced` attack also carries:

- a **severity**, in the review's vocabulary: `critical`, `high`, `medium`, `low` or `info`. Judge it as a reviewer would judge the same defect found by reading: what breaks, for whom, and how badly. It decides how far this defect moves the overall verdict, so do not inflate it to be heard.
- **repro steps** a person can follow from the state you started in, one action per step, with the values to enter and the value to observe at the end. Someone who has not seen your reasoning will repeat them once. If they cannot reproduce it, it does not count.

A `pre_existing` attack carries repro steps too, and no severity.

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
      "result": "<reproduced | pre_existing | held | not_runnable>",
      "observed": "<what you observed, with exact values>",
      "severity": "<critical | high | medium | low | info, only when reproduced; otherwise null>",
      "repro_steps": ["<one action per step; required when reproduced or pre_existing, otherwise null>"],
      "evidence": ["evidence/<file>"]
    }
  ],
  "cut": ["<an attack you planned and dropped, one line each>"],
  "left_changed": ["<what you could not undo>"]
}
```

Every field is required. `evidence`, `cut` and `left_changed` may be empty lists.
