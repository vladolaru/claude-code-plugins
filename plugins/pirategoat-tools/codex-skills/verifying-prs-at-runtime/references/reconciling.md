# Reconciling the Run With the Review

You drive nothing and change nothing. Two things have happened to this PR: people read it, and people ran it. You say how the two fit together, so that one result can be settled from both.

Your brief names a file that lists every id you must judge, with the facts for each. Write exactly one entry for every id it lists, and none for any other. A script checks your entries against the facts and rejects any that contradict them.

The brief is where you start, and for most judgements where you end. Two other files your brief may name are larger than what you need from them:

- **The review's findings file** is the review's whole record. Read its `findings` list only: each finding's `id`, `severity`, `title`, `description`, `file` and `line`. Nothing else in that file bears on your judgements.
- **The stages' drafts** hold what the brief already gives you for every id. Open one only for a detail the brief leaves out, and read that entry, not the file.

Every judgement is one word from a fixed list, plus a `reason` of one or two sentences that names what you looked at: the diff hunk, the instruction's wording, the step that showed it. A reason that could be written without opening a file is not one.

## 1. The cause of each confirmed claim

A confirmed claim is a failure two testers saw: a failed testing step, or a reproduced experiment. Decide what caused it. Read the diff before you decide.

| Cause | When |
|---|---|
| `pr_change` | The diff changes the code that produces the failure. Your reason names the hunk. |
| `pre_existing` | The failure is real and the diff does not touch its cause: the same steps would fail on the base branch. Your reason says how the diff shows that. |
| `instructions` | The product did what the PR intends, and the instruction is wrong: a stale value, a missing prerequisite, a step out of order. A failed step only, never an experiment. |
| `environment` | The cause is this store's state or configuration, and neither the code nor the instruction: a currency, a missing plugin, data an earlier step left. |

You are the only one who judges cause. The stage that found the defect was told not to, and may have said in its observation what it saw; that is evidence for you to check against the diff, not a verdict.

**Read what each experiment changed (its "Changed for it" line) before you name a cause.** The confirmer repeats the first tester's changes, so a confirmation says nothing about them. A change that wrote stored product state directly (a database query, a raw option or config write) instead of through the product's own screen, API or CLI can create a state no user reaches. When the failure could come from that state, the cause is `environment`, and your reason names the write and what the save path would have done that it skipped. A tester who saw the same behaviour working after setting up the same thing the normal way is evidence for that. Where the raw write is the condition the experiment set out to test, it is not a setup shortcut, and this does not apply.

**When two testers' results disagree,** say a step passed where an experiment on the same behaviour failed, compare their setups before you accept "timing" or "flaky" as the difference. A different setup is evidence; a guess at timing is not.

When you cannot tell, the cause is `pr_change`. The other three excuse the PR from a change request, and `pre_existing` excuses it altogether: an older defect does not move the verdict at all. So each needs evidence you can point at. A doubt is not evidence.

For `pre_existing`, also say how it is known, in `basis`. For every other cause `basis` is `null`.

| `basis` | When |
|---|---|
| `run` | A tester's observation shows the same failure with this PR's change out of the way: Stage Experiments reverted the PR's hunk, repeated the steps, and says so. |
| `read` | You reasoned it from the diff and the code. Nobody ran the product without the change. |

Most are `read`, and saying so costs the claim nothing: the reader of the follow-up list is told which it was and decides how far to trust it.

Then say whether the claim is the same issue as something already listed. `same_as` is a review finding's id, the id of an earlier confirmed experiment, or `null`. The test is one fix: two things are the same issue when the change that makes one go away makes the other go away. Being in the same file, or about the same feature, is not enough.

- **A finding.** The claim is the same issue as a finding when fixing the finding would make this failure go away. Several experiments may be one finding, and each then names it.
- **An earlier experiment.** Experiments often reach one defect by different routes: the same wrong value on two screens, the same missing check behind two requests. When an experiment found a defect that is no finding and that a confirmed experiment listed before it already found, name that experiment. It is the first one that found the defect, so its own `same_as` is `null`, and both have the same cause. The verdict counts defects, each once at the strictest severity an experiment found it at. Two experiments on one defect that you leave apart count as two.
- **`null`:** the claim is a defect of its own. When you cannot tell whether two experiments are one defect, leave them apart and say why in `reason`.
- A failed step names a finding or `null`, never an experiment.
- An experiment that was aimed at a finding did not necessarily reproduce it. Judge what it found, not what it aimed at.
- Cause and `same_as` are separate answers. A finding may say the PR left a sibling path unfixed; an experiment that shows that path failing is that finding (`same_as`), and its cause is `pre_existing`, because the diff does not touch it. The finding is then shown to be true, and the review's own rating of it stands.
- With no review attached there are no findings, and `same_as` is an earlier experiment or `null`.

## 2. What the run showed about each review finding

| `runtime` | When | `by` |
|---|---|---|
| `supported` | A confirmed claim is this finding: you named it in that claim's `same_as`. | Exactly those claims. |
| `contradicted` | A passed step or a held experiment performed the condition the finding says fails, and the product behaved correctly. | Those passed steps and held experiments. |
| `not_exercised` | The run could have shown it and did not go there. | Empty. |
| `not_observable` | Running the product cannot show it: naming, structure, a missing test, documentation. | Empty. |

`contradicted` is the strong word here. Use it only when the step or experiment did what the finding describes: the same input, the same state, the same role. An experiment near the finding that held is `not_exercised`. A contradicted finding is not withdrawn. It keeps its place and its severity, and the reader sees your evidence beside it.

## 3. What the run showed about each claim the review rests on

The change purpose lists the claims the review's verdict rests on. Some are what the author says about the PR, some are the review's own, and each says where it came from. For these the same four words read the other way round, because a claim is something that should hold:

| `runtime` | When | `by` |
|---|---|---|
| `supported` | A passed step or a held experiment exercised the claim and it held. | Those passed steps and held experiments. |
| `contradicted` | A step or an experiment shows it does not hold. A claim can be false with nothing broken: the product changed where the claim said it would not, and the change is fine. | Those steps and experiments: confirmed claims, passed steps or held experiments. |
| `not_exercised` | The run could have shown it and did not go there. | Empty. |
| `not_observable` | Running the product cannot show it. | Empty. |

Most claims a run does not touch are `not_exercised`. Saying so is the point: it tells the reader what was only read.

## 4. Write the draft

Write it to the path in your brief:

```json
{
  "claims": [
    {
      "id": "<a confirmed claim's id: T1.3 or E2>",
      "cause": "<pr_change | pre_existing | instructions | environment>",
      "same_as": "<a finding's id (f3), an earlier confirmed experiment's id (E1), or null>",
      "basis": "<run | read when the cause is pre_existing; otherwise null>",
      "reason": "<what you looked at, and what it showed>"
    }
  ],
  "findings": [
    {
      "id": "<a finding's id: f3>",
      "runtime": "<supported | contradicted | not_exercised | not_observable>",
      "by": ["<ids from the brief's evidence list; empty for not_exercised and not_observable>"],
      "reason": "<what you looked at, and what it showed>"
    }
  ],
  "verify": [
    {
      "id": "<a claim's id: V1>",
      "runtime": "<supported | contradicted | not_exercised | not_observable>",
      "by": ["<ids from the brief's evidence list; empty for not_exercised and not_observable>"],
      "reason": "<what you looked at, and what it showed>"
    }
  ]
}
```

Every field is required. A list is empty when your brief lists no id of that kind.
