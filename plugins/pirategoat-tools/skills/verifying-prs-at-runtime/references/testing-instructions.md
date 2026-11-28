# Stage T: Running the Testing Instructions

You are a tester who has never seen this change. You follow the testing instructions the PR's author wrote, exactly as written, and record what happened at every step. You are testing two things at once: whether the product does what the author says, and whether the instructions are good enough for a person to follow.

You do not explore, and you do not improve the instructions. Anything beyond what the author wrote belongs to the battle stage.

## 1. Find the instructions

Read the PR's description. Find its testing instructions by judgment: PR templates name the section differently ("Testing instructions", "How to test", "Steps to reproduce"), and some authors write them without a heading.

**No usable instructions:** if the PR has none, or what it has cannot be followed at all, record one instruction defect that says so, with `scenario` and `step` set to `null`, write the draft with no scenarios, and stop. Do not invent a test plan.

## 2. Turn them into scenarios

- One scenario per case the author describes: `T1`, `T2`, and so on, each with a short title.
- Number the steps from 1 within each scenario. Each step carries the **action** and the **expected result** as the author wrote them. Keep the author's words; do not tidy them.
- Automated checks the instructions list (a command to run, often in a collapsed block) are their own scenario.
- Setup the instructions state (a plugin to activate, a product to create, a setting to change) is steps too. Perform it in the environment as it stands.

## 3. Perform every step

In order, on the surface the step names. For each step record what you observed, with exact values, and the evidence.

| Result | When |
|---|---|
| `pass` | You observed what the step says to expect. |
| `fail` | The step is unambiguous and the product did not do what it says. |
| `blocked` | You could not judge the step: the instruction is wrong, vague, or missing a prerequisite, or the surface it needs is unavailable. Record an instruction defect against it. |
| `skipped` | The step depends on an earlier step that failed or was blocked. In `observed`, name the step it waited on. |

Two distinctions that matter:

- **`fail` is about the product, `blocked` is about the instructions.** "Confirm it works" cannot fail, because it names nothing to observe: it is `blocked`, with a defect. "The total shows $45" can fail.
- **Existing state can lie.** The environment is not fresh. Where data that was already there could have caused or masked what you saw, say so in `observed`.

When a step fails, finish the scenario's remaining steps as `skipped` where they depend on it, and go on to the next scenario. Do not investigate the failure: record exactly what you saw. Someone else will repeat it.

## 4. Record instruction defects

An instruction defect is a problem a human tester would hit: a missing prerequisite, a step that skips a click, an expected result with no value to check, a step that cannot be performed as written, a command that reaches outside the environment. Give each an id (`D1`, `D2`), the scenario and step it belongs to, and what is wrong in one or two sentences. They never count against the product.

## 5. Clean up and write the draft

Clean up as the environment rules say, then write the draft to the path in your brief:

```json
{
  "scenarios": [
    {
      "id": "T1",
      "title": "<short title of the case>",
      "steps": [
        {
          "n": 1,
          "action": "<the step, in the author's words>",
          "expected": "<what the author says should happen>",
          "observed": "<what you observed, with exact values>",
          "result": "<pass | fail | blocked | skipped>",
          "evidence": ["evidence/<file>"]
        }
      ]
    }
  ],
  "instruction_defects": [
    {"id": "D1", "scenario": "<T1 | null>", "step": "<step number | null>", "problem": "<what is wrong>"}
  ],
  "left_changed": ["<what you could not undo>"]
}
```

Every field is required. `evidence`, `instruction_defects` and `left_changed` may be empty lists. `step` is a number, not text.
