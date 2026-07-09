# Crucible — Architecture &amp; Design Specification (v1)

> **This document is the pre-registration of the build itself.** It is the frozen plan for crucible v1. Deviations discovered during implementation get *recorded* here (a changelog at the bottom), not silently absorbed — the same discipline the plugin enforces on its users. [docs/00](00-literature-review.html) is the literature review that grounds every decision below.

Date: 2026-07-09 · Status: design-approved, pre-build

---

## 0. Thesis

Crucible is a **general-domain** plugin that makes an AI-agent-run study *defensible* by enforcing the scientific method as **hard gates the pipeline refuses to pass** — not a checklist the model can ignore. It targets the three structural failure modes that invalidate homegrown studies:

1. **HARKing / moving goalposts** → **Gate 0: pre-registration lock**
2. **Underpowered / arbitrary N** → **Gate 1: computed sample-size**
3. **Grading your own homework** → **Gate 2: blind independent judge**

It is a **generalization of `effortmining`'s proven study engine** from a fixed `(task-class × effort-tier)` matrix to an arbitrary `(condition × arm)` study. Every mechanism below already exists, battle-tested, in one of the user's plugins; the build is a generalization job, not a from-scratch one (see §11).

---

## 1. Enforcement model — how a hard gate is even possible over an *arbitrary* study

This is the load-bearing design decision. For a *fixed* study (effortmining), the harness knows the cells and owns the run. For an *arbitrary* study, the measurement could be any command, any file, any API call — so a hook cannot reliably decide "is this tool call collecting outcome data?" (undecidable in general).

**Decision: studies run *through* crucible's verbs; gates enforce on crucible's own commands.** The agent's freedom is in the study *design* (arbitrary arms, an arbitrary measurement command, an arbitrary rubric). crucible's structure is the *process* (lock → power → run → judge → conclude). Each verb refuses out of order. This is exactly how `effortmining`'s `run` refuses until `validate` passes — generalized.

Two enforcement layers:

- **Primary — pipeline verbs (portable, in Python).** `crucible run` exits non-zero if no valid lock exists or N is below the computed floor; `crucible conclude` exits non-zero unless the blind judge passed. Deterministic and ungameable *within the sanctioned path*, on any harness (Claude Code, Codex, bare CLI).
- **Secondary — Claude Code hooks (CC-only).** `PreToolUse` denies edits to a locked study's `study.lock`/`ledger.jsonl` and denies writes into `<study>/data/` before a lock exists; `SessionStart` surfaces open studies and their gate state; `Stop` refuses "done" while a study sits mid-pipeline with an unmet gate.

**Honest enforcement boundary (the `idiolect` framing).** crucible *certifies studies that went through its gates*. It cannot police code an agent runs entirely outside it — an agent that collects data with its own script and never calls crucible simply has no crucible conclusion. The value proposition is precise: **the only path to a crucible-blessed conclusion runs through the locked pipeline.** This is a linter's guarantee, not a forensic one, and the docs say so.

---

## 2. The pipeline &amp; where gates fire

```
   Human: goal + vision
          │
      1. FRAME  ── falsifiable hypothesis + analysis plan
          │
   ╔══════▼══════╗
   ║  GATE 0     ║  hash-lock the pre-registration
   ╚══════▼══════╝  ── unlocked → REFUSE all data access
      2. DESIGN  ── arms, baseline, measurement command, unit of analysis
          │
   ╔══════▼══════╗
   ║  GATE 1     ║  compute required n
   ╚══════▼══════╝  ── underpowered → REFUSE confirmatory (explicit waiver only)
      3. INSTRUMENT ── validate the measurement instrument itself
          │
      4. RUN     ── arms × samples, fixed seed, raw outputs captured, every test logged
          │
      5. ANALYZE ── pre-registered stats only · effect size + CI · statcheck/GRIM
          │
   ╔══════▼══════╗
   ║  GATE 2     ║  blind independent judge
   ╚══════▼══════╝  ── judge fail / spec deviation → DEMOTE to EXPLORATORY
      6. CONCLUDE ── claim scoped to evidence · limits · receipt
          │
   Defensible conclusion
```

---

## 3. `study.lock` — the pre-registration artifact (keystone)

A study lives in a directory (`§6`). Its editable definition is `definition.json`; `crucible lock` canonicalizes it, hashes it, and freezes it into `study.lock` + a ledger entry.

```jsonc
// definition.json  (editable BEFORE lock; immutable after)
{
  "study_id": "spaced-recall-2026-07-09",     // slug; also the dir name
  "title": "Does prompt B beat prompt A on answer correctness?",
  "hypothesis": "Prompt B yields a higher correctness rate than prompt A.",  // falsifiable
  "design": "comparative",                      // comparative | threshold
  "arms": [
    {"name": "A_control", "role": "baseline", "command": "python run_prompt.py --variant A --input {sample}"},
    {"name": "B_treatment", "role": "treatment", "command": "python run_prompt.py --variant B --input {sample}"}
  ],
  "samples": {"source": "file", "path": "cases.jsonl", "n_available": 400},
  "unit_of_analysis": "case",                   // for clustered SEs
  "primary_metric": {
    "name": "correctness",
    "extractor": {"kind": "judge"},             // judge | oracle
    "oracle": null,                             // e.g. {"kind":"regex","pattern":"..."} when kind=oracle
    "scale": "binary",                          // binary | continuous
    "direction": "higher"                       // higher | lower | neq
  },
  "decision_rule": {
    "kind": "superiority",                      // superiority | noninferiority | threshold
    "delta": 0.05,                              // min effect of interest (superiority margin)
    "alpha": 0.05,
    "power": 0.80
  },
  "sample_plan": {
    "planned_n_per_arm": 200,
    "effect_justification": "Pilot on 20 cases showed ~8pp gap; prior X reports 5-10pp.",  // frozen; anti-inflation
    "seed": 20260709
  },
  "analysis_plan": {
    "test": "two_proportion",                   // two_proportion | paired_t | welch_t | bootstrap_diff
    "paired": true,                             // same samples across arms
    "corrections": "none"                       // none | bonferroni | benjamini_hochberg
  },
  "judge": {
    "rubric": "Score PASS if the answer is factually correct and complete; FAIL otherwise.",
    "gold_set": "gold.jsonl",                   // optional; required for a QUALIFIED judge (§4 Gate 2)
    "pass_condition": "B_treatment correctness CI lower bound > A_control by >= delta"
  },
  "exploratory_allowed": true
}
```

**Lock mechanics.**
- `crucible lock` canonicalizes JSON (sorted keys, no whitespace ambiguity), computes `sha256`, writes `study.lock` (frozen copy + hash + lock timestamp passed in by the caller), and appends `{event:"lock", hash, ts}` to `ledger.jsonl` (append-only).
- **Immutability:** after lock, `definition.json` edits are rejected by the verbs (hash mismatch → refuse) and by the `PreToolUse` guard. Changing the design means a **new** `study_id` — you cannot silently re-register.
- **Spec-diff at conclude:** `crucible conclude` re-derives the analysis actually run and diffs it against the locked `analysis_plan`. Any mismatch demotes the affected claim to `EXPLORATORY` and records the diff. This is what makes plan-then-deviate visible.

---

## 4. Gate contracts

### Gate 0 — Pre-registration lock &nbsp;<sub>HARD</sub>
- **Guards:** `crucible run`, `crucible record`, any write into `<study>/data/`.
- **Check:** `study.lock` exists **and** its hash equals the ledger head **and** equals `sha256(canonical(definition.json))`.
- **Block:** `crucible run` exits 3 with a reason if unlocked; the `PreToolUse` hook denies premature `data/` writes and any post-lock edit to `study.lock`/`ledger.jsonl`.
- **Anti-gaming:** `effect_justification` is frozen inside the lock (defends against post-hoc effect-size inflation, §9).

### Gate 1 — Computed sample-size &nbsp;<sub>HARD</sub>
- **Guards:** production of a `CONFIRMATORY` result by `crucible run` / `crucible analyze`.
- **Math** (deterministic; the model never computes it):
  - Two-sample means, per group: `n = 2·(z_{1−α/2} + z_{1−β})² / d²`, `d = Δ/σ`. At α=.05 two-sided, power .80: `n ≈ 15.70 / d²`.
  - Two proportions, per group: `n = ( z_{1−α/2}·√(2p̄q̄) + z_{1−β}·√(p₁q₁ + p₂q₂) )² / (p₁−p₂)²`.
  - `σ` / baseline `p` come from the pilot or a declared value in `sample_plan`.
- **Block:** if achieved `N < n` → `CONFIRMATORY` refused. An explicit `crucible run --exploratory` waiver is allowed and recorded in the ledger (result is stamped `EXPLORATORY`).
- **MDE report:** given a fixed `N`, compute and display the minimum detectable effect; warn if `delta < MDE` ("this study cannot see an effect that small").

### Gate 2 — Blind independent judge &nbsp;<sub>HARD</sub> (when `extractor.kind = judge`)
- **Payload contract (blindness is structural, not instructed).** `crucible judge-payload` emits **exactly**:
  ```json
  {"success_criterion": "<rubric>", "samples": [{"sample_id": "...", "arm_token": "X2", "output": "..."}]}
  ```
  `arm_token` is a randomized neutral label; the token→arm map stays in the core. **There is no `arm`, `role`, `hypothesis`, `treatment`, `metric`, or `direction` field, and there never will be** (lifted verbatim in spirit from `effortmining`'s `build_grader_payload` docstring). Adding an identifying field is a bug.
- **Qualification (before first trusted use).** If a `gold_set` is provided, `crucible judge-apply` first runs the judge on it and computes agreement (Cohen's κ / % agreement) vs the human labels; below the floor (`--kappa-floor`, default 0.6) the judge is **blocked** and the study cannot conclude on a judge metric. A positional/order-bias probe re-scores with sample order permuted and reports the flip rate. Output: a **judge card** (κ, flip rate, model, ts) attached to the report. Without a gold set, the judge runs but the conclusion is stamped `JUDGE-UNQUALIFIED` (advisory, not blocked — see Open Questions).
- **Independence (`idiolect`'s rule).** The deterministic checks (oracle extractor, statcheck, GRIM) and the blind judge never see each other's outputs. "Two correlated judges are one judge."
- **Block:** `crucible conclude` exits non-zero unless the pre-registered `judge.pass_condition` is met on the primary metric.
- **Honesty:** judge output is a linter verdict; the report never says "arm A is better" without an effect size + CI.

### Also enforced in v1 (cheap, deterministic, high-value)
- **Effect-size + CI presence** &nbsp;<sub>HARD</sub> — the serializer refuses to emit any `p` / "significant" claim without a paired effect size + CI. (Trivial output-schema check; part of honest reporting.)
- **No optional stopping** &nbsp;<sub>HARD</sub> — the core counts evaluations of the primary test against accumulating data; >1 without a registered α-spending schedule blocks the "significant" label. (The agent cannot peek without the counter incrementing.)

### Advisory in v1 (compute + warn; harden later)
- **statcheck** — recompute `p` from `(statistic, df)`; warn on inconsistency.
- **GRIM/GRIMMER** — check `mean×N` integer-granularity for integer-bounded data.
- **Executed-family correction** — apply Benjamini-Hochberg across all tests run this session; warn if a "significant" result doesn't survive.
- **Blinding leak-scan** — semantic scan for arm identity leaking through `output` content.

---

## 5. Python core API — `scripts/crucible.py` (stdlib-only)

Doctrine, inherited verbatim from `effort.py`/`engram.py`: **the deterministic core is the single source of truth; the LLM never computes a pass rate, a p-value, an n, or a gate decision — it shells out.** `argparse` subcommands, `cmd_*` handlers, atomic writes, `_require_within_home` guard, `append_jsonl`, timestamps passed in via `--ts` (never `Date.now()` — keeps runs replayable).

| Verb | Does | Gate |
|---|---|---|
| `crucible new <slug> [--title]` | Scaffold `<study>/definition.json` template + dir | — |
| `crucible frame <study>` | Lint the definition: falsifiable? metric measurable? arms ≥2? decision rule complete? (advisory) | — |
| `crucible lock <study> --ts T` | Canonicalize + `sha256` + freeze + ledger | **0** |
| `crucible power <study>` | Compute required `n` / MDE from the decision rule + variance | **1** math |
| `crucible run <study> --ts T [--exploratory]` | Execute `arms × samples` via each arm's `command`, capture raw stdout to `data/`, seeded deterministic order, resumable, never re-bills a done cell | **0**, **1** |
| `crucible extract <study>` | Apply the oracle extractor → `scores.jsonl` (when `kind=oracle`) | — |
| `crucible judge-payload <study> --out P` | Emit the structurally-blind payload (Write to file; never shell-interpolate free text) | **2** shape |
| `crucible judge-apply <study> --receipts P [--kappa-floor F]` | De-anonymize, validate-all-before-apply, qualify judge, → `scores.jsonl` | **2** |
| `crucible analyze <study>` | Pre-registered test only: effect size + Wilson/Newcombe/bootstrap CI; statcheck/GRIM; family correction | linters |
| `crucible conclude <study> --ts T` | Gate-2 check + spec-diff + confirmatory/exploratory stamp + receipt + `report.md` | **2** |
| `crucible status <study>` | Gate state: `LOCKED · POWERED · RUN 200/200 · JUDGED · CONCLUDABLE` | — |
| `crucible ledger <study>` | Dump the append-only ledger | — |

**Stats kernel** — ported directly from `effortmining/bench/effort.py`: `wilson_interval`, `newcombe_diff_ci`, `bootstrap_ci` (B=10000), `percentile`, plus `power_n_means`, `power_n_proportions`, `mde`. Non-inferiority / superiority decision reuses `noninferiority`'s point-guard + interval-guard shape.

---

## 6. State &amp; artifacts

Studies live under `~/crucible-studies/<study_id>/` (outside the plugin; user data):

```
definition.json      # editable pre-lock, frozen after
study.lock           # {hash, canonical_definition, locked_ts}
ledger.jsonl         # append-only: lock, waivers, gate events, stopping-counter
data/                # raw per-(arm,sample) outputs  — GATED behind lock
scores.jsonl         # extracted / judged scores
receipts/            # judge receipts + per-step receipts (evidence-before-state)
report.md            # the conclusion, scoped + limits + judge card
judge-card.json      # κ, flip rate, model, ts
```

**Evidence-before-state (`engram` Article 10):** every verb writes its receipt *before* advancing gate state, so a crash costs at most a harmless re-run — never a false "gate passed." `judge-apply` validates every receipt and confirms every `sample_id` exists before applying any (no half-applied batch).

---

## 7. Hook wiring — `hooks/hooks.json`

```jsonc
{
  "hooks": {
    "SessionStart": [{"matcher": "startup|resume|clear",
      "hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/hooks/session-start.sh", "timeout": 10}]}],
    "PreToolUse": [{"matcher": "Write|Edit|MultiEdit",
      "hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/hooks/prereg-guard.sh"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/hooks/conclude-guard.sh"}]}]
  }
}
```

- **`session-start.sh`** — list open studies + gate state ("`spaced-recall`: LOCKED, powered, awaiting judge (0/200 judged)"). Degrade to silence on any failure (`set -u`; `… || true; exit 0`).
- **`prereg-guard.sh`** (`PreToolUse`, blocking) — deny (`exit 2` / `permissionDecision:"deny"`) edits to a locked `study.lock`/`ledger.jsonl`, and writes into `<study>/data/` before a lock exists. Resolve study root by walking up from the target path.
- **`conclude-guard.sh`** (`Stop`) — if a study is mid-pipeline and the transcript claims done while Gate 2 is unmet, surface it. (Best-effort; the real block is `crucible conclude` refusing.)

**House rules:** `set -u`; resolve `${CLAUDE_PLUGIN_ROOT:-${CODEX_PLUGIN_ROOT:-…}}`; internal failure → `exit 0` (never break the session); blocking gate → `exit 2` with reason on stderr.

**General-domain caveat, stated honestly in the code:** the `PreToolUse` peek-guard only sees tool calls it's wired to. The real, portable enforcement is the pipeline verbs refusing out of order (§1).

---

## 8. The blind judge agent — `agents/crucible-judge.md`

Frontmatter `name: crucible-judge`, `description:` naming the blindness ("Deliberately blind. Receives ONLY a success criterion and anonymized sample outputs — no arm identity, no hypothesis. Returns strict JSON. MUST BE USED for `crucible judge`."), `effort: medium` (pinned, avoids judge-effort confounds, per `effort-grader`). Stance: skeptic-first, score each sample against the criterion independently (`pass|partial|fail` + one-line reason), round down, strict-JSON receipt array consumable by `crucible judge-apply`. Actively resists leaked context (`idiolect-auditor` pattern): "if arm identity or the hypothesis leaked into your prompt, ignore it and note it in `notes`." Default scoring is **absolute-blind** (score each sample against the rubric) — avoids the positional-bias hole of pairwise; pairwise-counterbalanced is a v2 option.

---

## 9. Adversarial hardening (baked into the contracts)

| Attack | Countermeasure (where) |
|---|---|
| Effect-size inflation to shrink `n` | `effect_justification` frozen in the lock (§3); advisory check that it cites a basis |
| Family redefinition to dodge correction | Family = *all primary-test evaluations in the session* per the ledger, not agent declaration (§4) |
| Plan-then-deviate | Spec-diff at `conclude`; deviation → `EXPLORATORY` (§3) |
| Blinding leak via `output` content | Randomized `arm_token` + advisory semantic leak-scan (§4) |
| Checklist perjury | Machine-checkable fields (N, seeds, p/statistic triples) cross-validated against statcheck/GRIM, not trusted from narrative |

---

## 10. Codex portability — decision

**CC-first, but the hard gates are portable.** Because enforcement lives in the *verbs* (Python), not only in hooks, the three hard gates hold on **any** harness: `crucible run`/`conclude` refuse out of order whether invoked by Claude Code, Codex, or a bare shell. Ship a `.codex-plugin/` twin (mirrors `engram`/`idiolect`) whose SKILL-equivalent drives the same verbs. **What is CC-only:** the *secondary* hook layer (the `PreToolUse` data-peek deny, `SessionStart` surfacing, `Stop` guard). On Codex those degrade to advisory — but the primary gates survive. This is a **stronger** portability story than the worst case in docs/00, and is a direct consequence of choosing architecture B in §1.

---

## 11. Reuse ledger — what ports, from where

| From | Lift | Into |
|---|---|---|
| `effortmining/bench/effort.py` | `wilson_interval`, `newcombe_diff_ci`, `bootstrap_ci`, `noninferiority` shape; `build_grader_payload` 3-key blind pattern; Phase-0 refuse-gate; resumable seeded runner; mock-never-proven provenance | Stats kernel; Gate 2 payload; Gate 0/1; `crucible run` |
| `effortmining/agents/effort-grader.md` | Skeptic-first blind-grader frontmatter + strict-JSON + pinned effort | `crucible-judge.md` |
| `engram/scripts/engram.py` | Receipt schema; evidence-before-state; validate-all-before-apply; min-N calibration gate | `receipts/`; `judge-apply`; Gate 1 |
| `production-grade/hooks/oracle-gate.sh` | `exit 2` blocking `PreToolUse` hook; "arm after first green" | `prereg-guard.sh` |
| `idiolect/agents/idiolect-auditor.md` | Resist-leaked-context judge; "two correlated judges are one judge"; "linter not forensic" | `crucible-judge.md`; §1 boundary |
| `scientific-rigor/SKILL.md` | Checklists + experiment/report templates | Rubric corpus for `frame` lint + report template |

---

## 12. v1 scope &amp; non-goals

**In:** comparative + threshold studies; oracle **and** judge metrics; 3 hard gates + 2 hard linters (effect-size+CI, no-optional-stopping) + advisory statcheck/GRIM/family/leak-scan; single-file stdlib Python core; blind judge agent; CC plugin + Codex twin; the `crucible` skill (UX layer); docs.

**Out (roadmap):** OSF pre-registration bridge (external verifiability); sequential / α-spending designs; full multiple-comparison as a hard gate; estimation-only (no-comparison) studies; cross-study meta-analysis / p-curve; auto-generated HTML study reports (an artifact-smith later).

---

## 13. Open questions (resolve during build)

1. **Judge without gold set:** block, or conclude with a `JUDGE-UNQUALIFIED` stamp? → *Lean: stamp, don't block* (a gold set is often unavailable; the stamp keeps it honest). Revisit after the test run.
2. **Oracle extractor spec:** support `regex` + `exact` + `command` (an external scorer script) in v1; JSONPath later.
3. **Study dir location:** `~/crucible-studies/` (chosen) vs in-repo `.crucible/`. Global keeps studies portable across projects.
4. **statcheck/GRIM depth:** implement the arithmetic in v1 as advisory; promote to hard once the test run confirms no false positives.

---

## Changelog (build deviations from this plan)

Recorded honestly, per the discipline this plugin enforces. Every item is a place the
implementation diverged from §0–§13 above, and why.

**Security hardening (post-audit, 2026-07-09).** A three-agent adversarial audit found all
three gates bypassable because the verbs *trusted loose files on disk*. Fixed:

- **Self-authenticating lock.** `load_lock` now verifies `sha256(canonical(lock.definition)) == lock.hash` on every read, so editing the frozen pre-registration in place is detected (was: never re-checked).
- **Gate 1 re-derives n.** `run` computes required-n from the *locked* definition (`compute_required_n`), never from `power.json` — which is now a display cache. Closes both the "edit power.json" and the "power a favourable draft, then lock a harder delta" bypasses.
- **Hash-chained ledger + conclude reads from it.** Each ledger entry carries `prev` = hash of the prior entry. `conclude` verifies the chain, checks `lock.hash == ledger-head lock`, and reads the authoritative gate facts (confirmatory, judge status, significant) from the *ledger*, not from `run.json`/`judge-card.json`/`analysis.json` (now display caches). Hand-writing those files, or editing a mid-chain ledger entry, is refused.
- **Honest integrity model.** These make accidental/lazy gate-skipping impossible and single-file tampering *evident*. A determined local user with the code who rebuilds the entire chain consistently is out of scope — that is equivalent to running the study honestly, and no local tool without a secret can prevent it. Stated in the module docstring.
- **RCE fixed.** Untrusted sample `id`s are validated against `^[A-Za-z0-9._-]+$` (`load_samples`) and shell interpolations are `shlex.quote`d (`_run_one`). A malicious case id is rejected before any command runs.

**Contract deviations (design choices, recorded):**

- **Judge payload shape** is `{success_criterion, scale, items:[{item_id, input, output}]}` (not the §4 `{sample_id, arm_token, output}` under `samples`). `input` was added because the judge needs the task to grade against; it is arm-invariant, so structural blindness holds. A self-check asserts each item has exactly these three keys.
- **v1 analysis is independent-sample (unpaired).** The `paired` field was dropped from the schema. Newcombe / two-proportion-z (binary) and independent bootstrap + permutation (continuous) are used. This is *conservative* for paired designs (wider CI, larger p) — never anti-conservative in the typical positively-correlated case. Paired analysis (McNemar / paired bootstrap) is roadmap.
- **`analysis_plan.test` is advisory.** The core runs the scale-appropriate test and only flags `spec_deviation` if the pre-registered test is incompatible with the metric scale (a compatibility set, not a string match) — this avoids the trap where pre-registering `welch_t` forced an automatic EXPLORATORY demotion.
- **`threshold` decision kind** is evaluated like `superiority` in v1 (a documented simplification; a true one-sample-vs-threshold test is roadmap).
- **`direction: "neq"`** is correctly two-sided (significant when the CI excludes 0 on either side).
- **Multi-arm (>2 arms)** is allowed: baseline vs the first treatment is the gated primary comparison; every additional treatment gets a **Benjamini-Hochberg-corrected secondary** comparison recorded in `analysis.json` (never silently dropped).
- **Advisory checks:** GRIM consistency is wired into `analyze` output; statcheck is reported as n/a (the core computes all statistics, so there is no reported triple to recheck); the blinding leak-scan and a full statcheck remain roadmap.
- **`power` stays runnable pre-lock** as a planning calculator (with clean validation, no traceback on a malformed draft); the gate that matters (`run`) recomputes from the locked definition regardless.

**Test suite (in `tests/`):** `test_pipeline` (oracle pipeline + Gate 0/1), `test_gates` (Gate 2 + hook + blindness), `test_stats` (kernel numerics), `test_edge` (continuous path, decision variants, degenerate inputs — 7 original bugs fixed and now regression-guarded), `test_security` (every audited exploit, proven closed). All green.
