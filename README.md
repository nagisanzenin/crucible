# crucible

**Hard gates for the scientific method — so an AI agent can't ship a study that fools itself.**

You give the goal, the vision, and the general method. crucible makes the study *defensible*: it enforces the three disciplines an unsupervised agent always skips — pre-registration, adequate sample size, and blind independent judging — as gates the pipeline **refuses to pass**, not as a checklist a model can ignore.

Without a solid conclusion, every app layer you build on top of it is built on sand. crucible is the layer that makes the conclusion solid.

---

## Why

Homegrown studies rot in three specific, well-documented ways ([docs/00](docs/00-literature-review.html)):

| Failure | What it is | crucible's gate |
|---|---|---|
| **HARKing** | Deciding what counts as success *after* seeing results | **Pre-registration lock** — hypothesis + metric + decision rule are hashed before any data is collected; the run is diffed against the frozen plan and deviations are stamped `EXPLORATORY` |
| **Underpowered N** | "I tested 5 cases"; noise reads as signal | **Computed sample-size** — required *n* is derived from the declared effect/α/power; the run won't produce a `CONFIRMATORY` result below it |
| **Self-grading** | The context that ran the study also judges it | **Blind independent judge** — a separate agent scores outputs with no field naming the arm or hypothesis; its verdict blocks the conclusion |

Nothing in the plugin/agent ecosystem enforces these today — everything is advisory markdown. crucible is the enforcement layer.

## How it works

Studies run **through** crucible's own verbs, and each verb refuses out of order — the same pattern that makes `effortmining` a solid study, generalized from a fixed matrix to an arbitrary `(condition × arm)` study:

```
crucible new      →  scaffold a study
crucible lock     →  freeze + hash the pre-registration      [Gate 0]
crucible power    →  compute required n / minimum effect      [Gate 1]
crucible run      →  execute arms × samples, capture raw data  (refuses if unlocked / underpowered)
crucible judge    →  blind independent scoring                [Gate 2]
crucible analyze  →  pre-registered stats only: effect size + CI
crucible conclude →  verdict scoped to evidence + receipt      (refuses if the judge didn't pass)
```

Because enforcement lives in the verbs (Python), the hard gates hold on **any** harness. Claude Code adds a second layer of `PreToolUse`/`Stop` hooks; on Codex the same checks run and warn.

## Status

Pre-release, but complete and tested: the deterministic core, the three hard gates, the blind judge, hooks, the skill, and a Codex twin all work, with five green test suites (pipeline, gates, kernel numerics, edge/decision-variants, and a security suite that proves every audited gate-bypass is closed).

## Quickstart

```bash
CR="python3 scripts/crucible.py"      # or use the `crucible` skill for a guided flow
$CR new my-study
# edit ~/crucible-studies/my-study/definition.json + cases.jsonl
$CR frame my-study && $CR lock my-study        # Gate 0: pre-register
$CR power my-study && $CR run my-study          # Gate 1: power, then run
$CR judge-payload my-study --out payload.json   # → grade with the crucible-judge agent
$CR judge-apply my-study --receipts receipts.json   # Gate 2: qualify the judge
$CR analyze my-study && $CR conclude my-study   # verdict → report.md
```

Run `crucible` with no arguments for the full map. A complete, gate-by-gate walkthrough is in [docs/02-worked-example.md](docs/02-worked-example.md); the design and its literature grounding are in [docs/00](docs/00-literature-review.html) and [docs/01](docs/01-architecture.md).

## Credits

A generalization of patterns proven in [`effortmining`](https://github.com/nagisanzenin) (blind grader + stats kernel + refuse-gates), [`engram`](https://github.com/nagisanzenin) (receipts + evidence-before-state), `production-grade` (blocking hooks), and `idiolect` (judge independence). Built on the discipline of the `scientific-rigor` skill.

## License

[MITNC-1.0](LICENSE)
