# Worked example — a study, gate by gate

A real study driven end-to-end (this is the plugin's own dogfood). The question is
deliberately simple so the mechanics are visible: **does an arm that evaluates an
arithmetic expression beat an arm that always answers `0`, on a correctness rubric
graded by a blind judge?**

The point isn't the (obvious) answer — it's that the conclusion is *defensible*:
pre-registered, powered, and graded by a judge that never saw which arm was which.

## 1. Scaffold + design

```bash
crucible new example-arith --title "Does an eval arm beat a constant-0 arm?"
```

Edit `definition.json` — the two arms, the metric, the decision rule:

```jsonc
"arms": [
  { "name": "A_const",  "role": "baseline",  "command": "echo 0" },
  { "name": "B_eval",   "role": "treatment", "command": "python3 -c \"import sys; print(eval(sys.stdin.read().strip()))\"" }
],
"primary_metric": { "name": "correct", "extractor": {"kind": "judge"}, "scale": "binary", "direction": "higher" },
"decision_rule":  { "kind": "superiority", "delta": 0.5, "alpha": 0.05, "power": 0.80 },
"sample_plan":    { "planned_n_per_arm": 20, "baseline_rate": 0.4, "seed": 20260709,
                    "effect_justification": "pilot: eval ~1.0, const ~0.0" },
"judge": { "rubric": "PASS if the output is the correct numeric answer to the input expression.",
           "gold_set": "gold.jsonl", "kappa_floor": 0.6 }
```

`cases.jsonl` holds the inputs (`{"id":"c01","input":"6 * 7"}`, …); `gold.jsonl` holds a
few human-labelled `{input, output, label}` rows that will *qualify the judge*.

## 2. Gate 0 — pre-register, then lock

```bash
crucible frame example-arith     # ✓ no issues. Ready to lock.
crucible lock  example-arith     # ✓ GATE 0 armed — hash 824a5788… · immutable
```

From here the design is frozen. Editing `study.lock` is detected; deleting it and
re-locking a *different* design is refused (the ledger remembers).

## 3. Gate 1 — power

```bash
crucible power example-arith
#   required n / arm:  14
#   planned  n / arm:  20
#   ✓ planned n meets the requirement.
```

`run` will now permit a **confirmatory** result. Had you planned fewer than 14, it
would refuse one — you'd add samples or accept an explicit `--exploratory` run.

## 4. Run + Gate 2 — the blind judge

```bash
crucible run           example-arith     # 2 arms × 20 samples → CONFIRMATORY
crucible judge-payload example-arith --out payload.json
```

`payload.json` contains **only** `{item_id, input, output}` — 40 real items plus the
6 gold items, shuffled, with no field naming the arm. A separate **crucible-judge**
agent grades it blind and writes `receipts.json`. Then:

```bash
crucible judge-apply example-arith --receipts receipts.json
#   judge card: QUALIFIED (κ=1.0 vs floor 0.6, n_gold=6)
```

The judge agreed with every human gold label (κ=1.0), so it clears Gate 2. A judge
that disagreed (κ below the floor) would be `UNQUALIFIED-BLOCKED` and `conclude`
would refuse — you cannot certify a result on a grader that can't grade.

## 5. Analyze + conclude

```bash
crucible analyze  example-arith
#   baseline  A_const:  0.0000   treatment B_eval: 1.0000 ↑
#   effect: +1.0000   95% CI [+0.7721, +1.0000]   p=0.0000
crucible conclude example-arith
#   ✓ concluded — CONFIRMATORY / HYPOTHESIS SUPPORTED
```

`report.md` records the verdict, the **pre-registration hash**, the judge card, the
effect + CI (never a bare p), explicit limitations, and the seed for reproduction.
`crucible status example-arith` shows every gate green; `crucible ledger` verifies
the hash-chained audit trail.

## What made it solid

- The success criterion was **locked before any data existed** — no goalpost-moving.
- The sample size was **computed, not guessed** — the "confirmatory" stamp is earned.
- The grader was **blind and independently qualified** — not the arm grading itself.

Every one of those is a gate the pipeline *refused to pass* without. That's the
difference between a number and a conclusion.
