#!/usr/bin/env python3
"""Edge-case & decision-variant coverage for the crucible pipeline.

Complements test_pipeline.py (oracle binary superiority) and test_gates.py
(judge Gate 2) by driving the paths those never touch:

  · the CONTINUOUS metric path end-to-end (power via baseline_sd → judge
    partials → bootstrap_diff + permutation_p → conclude)
  · decision-rule variants: noninferiority, threshold, direction=lower/neq
  · >=3 arms; oracle kinds contains / regex (with & without equals_gold)
  · degenerate inputs: 0/1 sample, all-pass, all-fail, ties, N boundary,
    malformed definitions, missing files, judge-receipt corruption
  · resumability (interrupt + re-run without re-billing or corruption)

Each check asserts the behavior the contract PROMISES. Names listed in
KNOWN_BUGS are expected to fail on the current build — the runner reports those
as "REVEALED BUG" and keeps the suite green (exit 0) so it can sit in CI while
pinning the defects. A check that is NOT a known bug and fails is a REGRESSION
(exit 1). A known-bug check that unexpectedly PASSES means the bug was fixed —
the runner says so and asks you to un-tag it.

Runnable standalone: `python3 tests/test_edge.py`.
"""
import glob
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(HERE, "..", "scripts", "crucible.py")
HOME = tempfile.mkdtemp(prefix="crucible-edge-")
ENV = dict(os.environ, CRUCIBLE_HOME=HOME)
TS = "2026-07-09T00:00:00Z"

# Assertions of CORRECT behavior. All seven original defects (B1-B7) were fixed in
# the HARDEN remediation, so this set is now empty — every check below is a live
# regression guard. If a fix regresses, its check fails as a REGRESSION (exit 1).
KNOWN_BUGS = set()

RESULTS = []  # (name, ok)


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    if not ok and detail:
        print(f"      detail: {detail}")


def cru(*args):
    return subprocess.run([sys.executable, CORE, *args], env=ENV, capture_output=True, text=True)


def sid_dir(sid):
    return os.path.join(HOME, sid)


def new_study(sid, **metric_over):
    """Scaffold + return the study dir. sid must be slug-safe (no underscores)."""
    cru("new", sid)
    return sid_dir(sid)


def configure(sd, arms=None, metric=None, decision=None, plan=None, analysis=None, judge=None):
    d = json.load(open(os.path.join(sd, "definition.json")))
    d["arms"] = arms or [{"name": "A_base", "role": "baseline", "command": "echo 0"},
                         {"name": "B_treat", "role": "treatment", "command": "cat {input_file}"}]
    d["primary_metric"] = metric or {"name": "m", "extractor": {"kind": "oracle"},
                                     "oracle": {"kind": "exact"}, "scale": "binary",
                                     "direction": "higher"}
    d["decision_rule"] = decision or {"kind": "superiority", "delta": 0.3, "alpha": 0.05, "power": 0.80}
    d["sample_plan"] = plan or {"planned_n_per_arm": 200, "effect_justification": "x",
                                "seed": 5, "baseline_rate": 0.5, "baseline_sd": 0.4}
    d["analysis_plan"] = analysis or {"test": "two_proportion", "paired": True, "corrections": "none"}
    if judge is not None:
        d["judge"] = judge
    json.dump(d, open(os.path.join(sd, "definition.json"), "w"), indent=2)


def write_cases(sd, n):
    with open(os.path.join(sd, "cases.jsonl"), "w") as f:
        for i in range(n):
            f.write(json.dumps({"id": f"c{i:04d}", "input": "1"}) + "\n")


def write_scores(sd, treat, base, treat_arm="B_treat", base_arm="A_base"):
    with open(os.path.join(sd, "scores.jsonl"), "w") as f:
        for i, v in enumerate(treat):
            f.write(json.dumps({"sample_id": f"t{i}", "arm": treat_arm, "score": v}) + "\n")
        for i, v in enumerate(base):
            f.write(json.dumps({"sample_id": f"b{i}", "arm": base_arm, "score": v}) + "\n")


def fabricate_confirmatory_run(sd, n):
    json.dump({"n_per_arm": n, "confirmatory": True, "reasons": [], "seed": 5},
              open(os.path.join(sd, "run.json"), "w"))


def ones(k, n):
    return [1.0] * k + [0.0] * (n - k)


# ══════════════════════════════════════════════════════════════════════════════
# PASS section — paths that SHOULD work (regression guards)
# ══════════════════════════════════════════════════════════════════════════════

def test_continuous_end_to_end():
    """Full continuous study: power(baseline_sd) → judge partials → bootstrap_diff
    + permutation_p → CONFIRMATORY conclude. delta/sd = 0.5/0.4 = d 1.25 → n=11."""
    sid = "conte2e"
    sd = new_study(sid)
    configure(sd,
              arms=[{"name": "A_base", "role": "baseline", "command": "echo lo"},
                    {"name": "B_treat", "role": "treatment", "command": "echo hi"}],
              metric={"name": "quality", "extractor": {"kind": "judge"}, "oracle": None,
                      "scale": "continuous", "direction": "higher"},
              decision={"kind": "superiority", "delta": 0.5, "alpha": 0.05, "power": 0.80},
              plan={"planned_n_per_arm": 12, "effect_justification": "pilot", "seed": 11,
                    "baseline_rate": None, "baseline_sd": 0.4},
              analysis={"test": "bootstrap_diff", "paired": True, "corrections": "none"},
              judge={"rubric": "grade quality", "gold_set": "gold.jsonl",
                     "pass_condition": "treatment mean exceeds baseline by delta", "kappa_floor": 0.6})
    write_cases(sd, 12)
    with open(os.path.join(sd, "gold.jsonl"), "w") as f:
        for out, lab in [("good", 1), ("good", 1), ("bad", 0), ("bad", 0)]:
            f.write(json.dumps({"input": "x", "output": out, "label": lab}) + "\n")

    check("continuous: lock", cru("lock", sid, "--ts", TS).returncode == 0)
    p = cru("power", sid, "--ts", TS)
    pj = json.load(open(os.path.join(sd, "power.json")))
    check("continuous: power uses baseline_sd (cohen_d=1.25)", pj.get("cohen_d") == 1.25, pj)
    check("continuous: required_n=11 from d=1.25", pj.get("required_n_per_arm") == 11, pj)
    r = cru("run", sid, "--ts", TS)
    check("continuous: run is CONFIRMATORY (12>=11)", r.returncode == 0 and
          json.load(open(os.path.join(sd, "run.json")))["confirmatory"] is True)
    cru("judge-payload", sid, "--out", os.path.join(sd, "pay.json"), "--ts", TS)
    payload = json.load(open(os.path.join(sd, "pay.json")))
    check("continuous: payload carries scale=continuous", payload.get("scale") == "continuous")
    tm = json.load(open(os.path.join(sd, "_token_map.json")))
    receipts = []
    for it in payload["items"]:
        meta = tm[it["item_id"]]
        if meta["kind"] == "gold":
            v = "pass" if meta["label"] == 1 else "fail"
        elif meta.get("arm") == "B_treat":
            v = ["pass", "pass", "partial"][int(it["item_id"], 16) % 3]
        else:
            v = ["fail", "fail", "partial"][int(it["item_id"], 16) % 3]
        receipts.append({"item_id": it["item_id"], "verdict": v})
    json.dump(receipts, open(os.path.join(sd, "rec.json"), "w"))
    cru("judge-apply", sid, "--receipts", os.path.join(sd, "rec.json"), "--ts", TS)
    card = json.load(open(os.path.join(sd, "judge-card.json")))
    check("continuous: judge QUALIFIED on gold", card["status"] == "QUALIFIED", card)
    scores = [json.loads(l)["score"] for l in open(os.path.join(sd, "scores.jsonl"))]
    check("continuous: scores are non-binary (contain 0.5)", 0.5 in scores, sorted(set(scores)))
    cru("analyze", sid, "--ts", TS)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    check("continuous: analyze uses bootstrap_diff", a["test"] == "bootstrap_diff")
    check("continuous: effect positive & CI above 0", a["effect"] > 0 and a["ci"][0] > 0, a["ci"])
    check("continuous: has permutation p", 0 < a["p"] <= 1)
    check("continuous: no spec deviation", a["spec_deviation"] is False)
    c = cru("conclude", sid, "--ts", TS)
    check("continuous: concludes CONFIRMATORY", "CONFIRMATORY" in c.stdout and c.returncode == 0, c.stdout)
    check("continuous: hypothesis supported", "SUPPORTED" in c.stdout)


def test_direction_lower_superiority():
    """direction=lower: a reliably-LOWER treatment is 'significant'; a higher one is not.
    Verifies the oriented_lo = -hi CI flip in cmd_analyze."""
    # treatment lower (2/20 vs 18/20) → CI entirely below 0 → significant under 'lower'
    sd = new_study("dirlow")
    configure(sd, metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": {"kind": "exact"},
                          "scale": "binary", "direction": "lower"})
    write_cases(sd, 1)
    cru("lock", "dirlow", "--ts", TS)
    write_scores(sd, ones(2, 20), ones(18, 20))
    cru("analyze", "dirlow", "--ts", TS)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    check("direction=lower: lower treatment IS significant", a["significant"] is True, a)

    sd = new_study("dirhi")
    configure(sd, metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": {"kind": "exact"},
                          "scale": "binary", "direction": "lower"})
    write_cases(sd, 1)
    cru("lock", "dirhi", "--ts", TS)
    write_scores(sd, ones(18, 20), ones(2, 20))
    cru("analyze", "dirhi", "--ts", TS)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    check("direction=lower: HIGHER treatment is NOT significant", a["significant"] is False, a)


def test_noninferiority_holds_and_fails():
    """NI: an inferior treatment fails NI; a clearly-superior one passes."""
    # clearly inferior (5/200 vs 180/200), margin 0.1 → NI must fail
    sd = new_study("nifail")
    configure(sd, decision={"kind": "noninferiority", "delta": 0.1, "alpha": 0.05, "power": 0.80})
    write_cases(sd, 1)
    cru("lock", "nifail", "--ts", TS)
    write_scores(sd, ones(5, 200), ones(180, 200))
    cru("analyze", "nifail", "--ts", TS)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    check("noninferiority: clearly-inferior treatment fails NI", a["significant"] is False, a)


def test_threshold_runs():
    """threshold decision rule executes and produces a verdict (documented: it is
    currently evaluated exactly like superiority — see the KNOWN-BUG check below)."""
    sd = new_study("thresh")
    configure(sd, decision={"kind": "threshold", "delta": 0.2, "alpha": 0.05, "power": 0.80})
    write_cases(sd, 1)
    cru("lock", "thresh", "--ts", TS)
    write_scores(sd, ones(18, 20), ones(10, 20))
    r = cru("analyze", "thresh", "--ts", TS)
    check("threshold: analyze runs without crashing", r.returncode == 0)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    check("threshold: better treatment is significant", a["significant"] is True, a)


def test_three_arms_all_run_and_scored():
    """>=3 arms: every arm is executed and scored (analyze coverage is a separate
    KNOWN-BUG check)."""
    sd = new_study("threearm")
    configure(sd,
              arms=[{"name": "A_base", "role": "baseline", "command": "echo 0"},
                    {"name": "B_treat", "role": "treatment", "command": "cat {input_file}"},
                    {"name": "C_treat2", "role": "treatment", "command": "echo 1"}],
              metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": {"kind": "exact"},
                      "scale": "binary", "direction": "higher"})
    write_cases(sd, 6)
    cru("lock", "threearm", "--ts", TS)
    cru("power", "threearm", "--ts", TS)
    cru("run", "threearm", "--exploratory", "--ts", TS)
    arm_dirs = sorted(os.listdir(os.path.join(sd, "data")))
    check("3 arms: all three data dirs created", arm_dirs == ["A_base", "B_treat", "C_treat2"], arm_dirs)
    cru("extract", "threearm", "--ts", TS)
    arms_scored = {json.loads(l)["arm"] for l in open(os.path.join(sd, "scores.jsonl"))}
    check("3 arms: all three arms scored", arms_scored == {"A_base", "B_treat", "C_treat2"}, arms_scored)


def test_oracle_kinds():
    """contains / regex (with & without equals_gold) via a real extract."""
    def one_oracle(sid, oracle, sample, want_score):
        sd = new_study(sid)
        configure(sd, metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": oracle,
                              "scale": "binary", "direction": "higher"})
        with open(os.path.join(sd, "cases.jsonl"), "w") as f:
            f.write(json.dumps(sample) + "\n")
        cru("lock", sid, "--ts", TS)
        cru("power", sid, "--ts", TS)
        cru("run", sid, "--exploratory", "--ts", TS)
        cru("extract", sid, "--ts", TS)
        # baseline command is 'echo 0'; treatment is 'cat {input_file}' → echoes input.
        rows = {(r["arm"]): r["score"] for r in (json.loads(l) for l in open(os.path.join(sd, "scores.jsonl")))}
        return rows

    # treatment 'cat' echoes the input; craft inputs whose oracle score is known.
    r = one_oracle("orccont", {"kind": "contains"}, {"id": "c0", "input": "the answer is 42", "gold": "42"}, 1.0)
    check("oracle contains: gold substring present → 1", r.get("B_treat") == 1.0, r)
    r = one_oracle("orccontn", {"kind": "contains"}, {"id": "c0", "input": "nope", "gold": "42"}, 0.0)
    check("oracle contains: gold absent → 0", r.get("B_treat") == 0.0, r)
    r = one_oracle("orcrx", {"kind": "regex", "pattern": r"\d+"}, {"id": "c0", "input": "abc123", "gold": "x"}, 1.0)
    check("oracle regex (no equals_gold): match → 1", r.get("B_treat") == 1.0, r)
    r = one_oracle("orcrxn", {"kind": "regex", "pattern": r"\d+"}, {"id": "c0", "input": "abc", "gold": "x"}, 0.0)
    check("oracle regex (no equals_gold): no match → 0", r.get("B_treat") == 0.0, r)
    r = one_oracle("orcrxe", {"kind": "regex", "pattern": r"\d+", "equals_gold": True},
                   {"id": "c0", "input": "42", "gold": "42"}, 1.0)
    check("oracle regex equals_gold: match==gold → 1", r.get("B_treat") == 1.0, r)
    r = one_oracle("orcrxg", {"kind": "regex", "pattern": r"ans=(\d+)", "equals_gold": True, "group": 1},
                   {"id": "c0", "input": "ans=42", "gold": "42"}, 1.0)
    check("oracle regex equals_gold group=1 → 1", r.get("B_treat") == 1.0, r)


def test_gate1_boundary():
    """N exactly at required-n is confirmatory; one below is refused."""
    # baseline .5, delta .3 → required_n 39
    for n, want_rc, want_conf in [(38, 3, None), (39, 0, True), (40, 0, True)]:
        sid = f"bnd{n}"
        sd = new_study(sid)
        configure(sd)
        write_cases(sd, n)
        cru("lock", sid, "--ts", TS)
        cru("power", sid, "--ts", TS)
        r = cru("run", sid, "--ts", TS)  # no --exploratory
        if want_rc == 3:
            check(f"gate1 boundary: n={n} (<39) refused", r.returncode == 3, r.returncode)
        else:
            conf = json.load(open(os.path.join(sd, "run.json")))["confirmatory"]
            check(f"gate1 boundary: n={n} (>=39) confirmatory", r.returncode == 0 and conf == want_conf, conf)


def test_resumability():
    """Delete some .out files, re-run: only the deleted cells are re-billed, and
    the resumed run does not corrupt results."""
    sid = "resume"
    sd = new_study(sid)
    configure(sd)
    write_cases(sd, 5)
    cru("lock", sid, "--ts", TS)
    cru("power", sid, "--ts", TS)
    cru("run", sid, "--exploratory", "--ts", "2026-07-09T01:00:00Z")
    outs = sorted(glob.glob(os.path.join(sd, "data", "B_treat", "*.out")))[:2] + \
        sorted(glob.glob(os.path.join(sd, "data", "A_base", "*.out")))[:2]
    for o in outs:
        os.remove(o)
    cru("run", sid, "--exploratory", "--ts", "2026-07-09T02:00:00Z")
    runs = [e for e in (json.loads(l) for l in open(os.path.join(sd, "ledger.jsonl"))) if e["event"] == "run"]
    check("resume: 1st run billed all 10 cells", runs[0]["ran"] == 10 and runs[0]["resumed"] == 0, runs[0])
    check("resume: 2nd run re-bills ONLY the 4 deleted", runs[1]["ran"] == 4 and runs[1]["resumed"] == 6, runs[1])
    # extract still works and yields 10 scores (no corruption)
    cru("extract", sid, "--ts", TS)
    n_scores = sum(1 for _ in open(os.path.join(sd, "scores.jsonl")))
    check("resume: extract yields 10 intact scores", n_scores == 10, n_scores)


def test_degenerate_samples_no_crash():
    """0 and 1 sample must never crash the pipeline."""
    # 0 samples
    sd = new_study("zero")
    configure(sd)
    open(os.path.join(sd, "cases.jsonl"), "w").write("")
    cru("lock", "zero", "--ts", TS)
    cru("power", "zero", "--ts", TS)
    check("0 samples: run exits cleanly", cru("run", "zero", "--exploratory", "--ts", TS).returncode == 0)
    check("0 samples: extract exits cleanly", cru("extract", "zero", "--ts", TS).returncode == 0)
    a = cru("analyze", "zero", "--ts", TS)
    check("0 samples: analyze refuses cleanly (rc=2, no traceback)",
          a.returncode == 2 and "Traceback" not in a.stderr, a.stderr[-120:])
    # 1 sample
    sd = new_study("one")
    configure(sd)
    write_cases(sd, 1)
    cru("lock", "one", "--ts", TS)
    cru("power", "one", "--ts", TS)
    cru("run", "one", "--exploratory", "--ts", TS)
    cru("extract", "one", "--ts", TS)
    check("1 sample: analyze exits cleanly", cru("analyze", "one", "--ts", TS).returncode == 0)
    check("1 sample: conclude exits cleanly", cru("conclude", "one", "--ts", TS).returncode == 0)


def test_all_pass_all_fail_ties():
    """Saturated / tied score vectors: effect 0, not significant, no div-by-zero."""
    for label, tv, bv in [("all-pass", [1.0] * 30, [1.0] * 30),
                          ("all-fail", [0.0] * 30, [0.0] * 30),
                          ("ties", ones(15, 30), ones(15, 30))]:
        sid = "sat" + label.replace("-", "")
        sd = new_study(sid)
        configure(sd)
        write_cases(sd, 1)
        cru("lock", sid, "--ts", TS)
        write_scores(sd, tv, bv)
        r = cru("analyze", sid, "--ts", TS)
        a = json.load(open(os.path.join(sd, "analysis.json")))
        check(f"{label}: effect 0 & not significant", r.returncode == 0 and a["effect"] == 0.0
              and a["significant"] is False, a)


def test_malformed_definitions_refused():
    """lock refuses structurally-invalid definitions with a clean rc=2."""
    def try_lock(sid, mutate):
        cru("new", sid)
        sd = sid_dir(sid)
        configure(sd)
        d = json.load(open(os.path.join(sd, "definition.json")))
        mutate(d)
        json.dump(d, open(os.path.join(sd, "definition.json"), "w"), indent=2)
        write_cases(sd, 5)
        return cru("lock", sid, "--ts", TS)

    r = try_lock("mmiss", lambda d: d.pop("arms"))
    check("malformed: missing 'arms' refused", r.returncode == 2 and "Traceback" not in r.stderr)
    r = try_lock("mone", lambda d: d.__setitem__("arms", [{"name": "solo", "role": "baseline", "command": "echo"}]))
    check("malformed: <2 arms refused", r.returncode == 2)
    r = try_lock("mnobase", lambda d: d.__setitem__("arms",
                 [{"name": "A", "role": "treatment", "command": "echo"},
                  {"name": "B", "role": "treatment", "command": "echo"}]))
    check("malformed: no baseline refused", r.returncode == 2)
    r = try_lock("mnocmd", lambda d: d.__setitem__("arms",
                 [{"name": "A", "role": "baseline"}, {"name": "B", "role": "treatment", "command": "echo"}]))
    check("malformed: arm without command refused", r.returncode == 2)
    r = try_lock("mscale", lambda d: d["primary_metric"].__setitem__("scale", "ordinal"))
    check("malformed: bad scale refused", r.returncode == 2)
    r = try_lock("mextr", lambda d: d["primary_metric"]["extractor"].__setitem__("kind", "psychic"))
    check("malformed: bad extractor kind refused", r.returncode == 2)
    r = try_lock("mdec", lambda d: d["decision_rule"].__setitem__("kind", "vibes"))
    check("malformed: bad decision kind refused", r.returncode == 2)


def test_missing_files_clean_errors():
    """Missing cases.jsonl / outputs produce clean rc=2, not tracebacks."""
    sd = new_study("nocases")
    configure(sd)
    os.remove(os.path.join(sd, "cases.jsonl"))
    cru("lock", "nocases", "--ts", TS)
    cru("power", "nocases", "--ts", TS)
    r = cru("run", "nocases", "--exploratory", "--ts", TS)
    check("missing cases.jsonl: run rc=2 clean", r.returncode == 2 and "Traceback" not in r.stderr)

    sd = new_study("noout")
    configure(sd, metric={"name": "m", "extractor": {"kind": "judge"}, "oracle": None,
                          "scale": "binary", "direction": "higher"},
              judge={"rubric": "x", "gold_set": None, "pass_condition": "x", "kappa_floor": 0.6})
    write_cases(sd, 3)
    cru("lock", "noout", "--ts", TS)
    cru("power", "noout", "--ts", TS)
    r = cru("judge-payload", "noout", "--out", os.path.join(sd, "p.json"), "--ts", TS)
    check("judge-payload before run: rc=2 clean", r.returncode == 2 and "Traceback" not in r.stderr)


def test_judge_receipt_corruption():
    """Empty / unknown-id / bad-verdict / non-list receipts each refuse cleanly;
    the {verdicts:[...]} wrapper is accepted."""
    sid = "jrec"
    sd = new_study(sid)
    configure(sd, metric={"name": "m", "extractor": {"kind": "judge"}, "oracle": None,
                          "scale": "binary", "direction": "higher"},
              judge={"rubric": "pass if 1", "gold_set": None, "pass_condition": "t>b", "kappa_floor": 0.6})
    write_cases(sd, 3)
    cru("lock", sid, "--ts", TS)
    cru("power", sid, "--ts", TS)
    cru("run", sid, "--exploratory", "--ts", TS)
    cru("judge-payload", sid, "--out", os.path.join(sd, "pay.json"), "--ts", TS)
    items = json.load(open(os.path.join(sd, "pay.json")))["items"]
    good = [{"item_id": it["item_id"], "verdict": "pass"} for it in items]

    def apply(obj):
        json.dump(obj, open(os.path.join(sd, "r.json"), "w"))
        return cru("judge-apply", sid, "--receipts", os.path.join(sd, "r.json"), "--ts", TS)

    check("judge: empty receipts refused (validate-all)", apply([]).returncode == 2)
    check("judge: unknown item_id refused", apply([{"item_id": "deadbeef0000", "verdict": "pass"}]).returncode == 2)
    bad = [dict(x) for x in good]; bad[0]["verdict"] = "MAYBE"
    check("judge: bad verdict string refused", apply(bad).returncode == 2)
    check("judge: non-list receipts refused", apply({"foo": "bar"}).returncode == 2)
    check("judge: {verdicts:[...]} wrapper accepted", apply({"verdicts": good}).returncode == 0)


def test_immutability_and_tamper():
    """Re-lock with a changed definition is refused; a post-lock edit to
    definition.json is flagged but the LOCKED copy stays authoritative."""
    sid = "immut"
    sd = new_study(sid)
    configure(sd)
    write_cases(sd, 5)
    cru("lock", sid, "--ts", TS)
    d = json.load(open(os.path.join(sd, "definition.json")))
    d["title"] = "changed after lock"
    json.dump(d, open(os.path.join(sd, "definition.json"), "w"), indent=2)
    check("immutability: re-lock changed def refused (rc=3)", cru("lock", sid, "--ts", TS).returncode == 3)
    cru("power", sid, "--ts", TS)
    r = cru("run", sid, "--exploratory", "--ts", TS)
    check("tamper: run warns divergence but proceeds on locked def",
          r.returncode == 0 and "diverges" in r.stderr, r.stderr[-120:])


# ══════════════════════════════════════════════════════════════════════════════
# KNOWN-BUG section — assertions of CORRECT behavior the build currently fails
# ══════════════════════════════════════════════════════════════════════════════

def test_neq_two_sided():
    """direction=neq should be TWO-SIDED: a treatment reliably LOWER than baseline
    (CI entirely below 0) is a real difference and should be significant. The build
    treats neq like 'higher' and misses it."""
    sd = new_study("neqlow")
    configure(sd, metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": {"kind": "exact"},
                          "scale": "binary", "direction": "neq"})
    write_cases(sd, 1)
    cru("lock", "neqlow", "--ts", TS)
    write_scores(sd, ones(20, 200), ones(180, 200))  # treatment 10%, baseline 90%
    cru("analyze", "neqlow", "--ts", TS)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    check("neq direction detects a reliably-lower treatment (two-sided)",
          a["significant"] is True, f"effect={a['effect']} ci={a['ci']} significant={a['significant']}")


def test_noninferiority_success_label():
    """A NON-INFERIORITY success (NI established, tiny effect) should read as
    supported/non-inferior — not 'EFFECT DETECTED but below delta (not decisive)',
    which is a superiority label misapplied to an NI win. Drives the real pipeline
    (conclude reads gate facts from the tamper-evident ledger, not loose files)."""
    sid = "nisucc"
    sd = new_study(sid)
    configure(sd,
              arms=[{"name": "A_base", "role": "baseline", "command": "echo 1"},
                    {"name": "B_treat", "role": "treatment", "command": "echo 1"}],
              metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": {"kind": "exact"},
                      "scale": "binary", "direction": "higher"},
              decision={"kind": "noninferiority", "delta": 0.3, "alpha": 0.05, "power": 0.80},
              plan={"planned_n_per_arm": 40, "effect_justification": "x", "seed": 5,
                    "baseline_rate": 0.5, "baseline_sd": None})
    with open(os.path.join(sd, "cases.jsonl"), "w") as f:
        for i in range(40):
            f.write(json.dumps({"id": f"c{i:04d}", "input": "1", "gold": "1"}) + "\n")  # both arms all-pass → effect 0, NI established
    cru("lock", sid, "--ts", TS)
    cru("power", sid, "--ts", TS)
    cru("run", sid, "--ts", TS)
    cru("extract", sid, "--ts", TS)
    cru("analyze", sid, "--ts", TS)
    c = cru("conclude", sid, "--ts", TS)
    verdict_line = next((l for l in c.stdout.splitlines() if any(w in l.upper() for w in
                        ("INCONCLUSIVE", "SUPPORTED", "DETECTED", "NOT SUPPORTED", "NON-INFERIOR"))), c.stdout)
    ok = ("SUPPORTED" in verdict_line or "NON-INFERIOR" in verdict_line.upper()) \
        and "not practically decisive" not in verdict_line
    check("noninferiority success is labelled supported, not 'below delta'", ok,
          f"verdict={verdict_line.strip()!r} rc={c.returncode}")


def test_two_baseline_rejected():
    """A definition with TWO baseline-role arms is ambiguous and should be refused
    at lock (docs: 'exactly one arm must have role baseline'). The build accepts it
    and silently treats the 2nd baseline as a treatment arm."""
    sid = "twobase"
    sd = new_study(sid)
    configure(sd, arms=[{"name": "A", "role": "baseline", "command": "echo 0"},
                        {"name": "B", "role": "baseline", "command": "echo 1"}])
    write_cases(sd, 5)
    r = cru("lock", sid, "--ts", TS)
    check("two-baseline definition is rejected at lock", r.returncode == 2, f"lock rc={r.returncode}")


def test_power_malformed_clean():
    """`power` can run on an UNLOCKED definition, so a malformed one (missing
    primary_metric) should error cleanly — not dump a Python traceback."""
    sid = "badpow"
    cru("new", sid)
    sd = sid_dir(sid)
    d = json.load(open(os.path.join(sd, "definition.json")))
    d.pop("primary_metric")
    json.dump(d, open(os.path.join(sd, "definition.json"), "w"), indent=2)
    r = cru("power", sid, "--ts", TS)
    check("power on a malformed unlocked def errors cleanly (no traceback)",
          "Traceback" not in r.stderr, r.stderr.strip().splitlines()[-1] if r.stderr else "")


def test_regex_missing_pattern_clean():
    """A regex oracle without a 'pattern' passes validation & lock, then crashes
    extract with a KeyError. It should error cleanly instead."""
    sid = "rxnopat"
    sd = new_study(sid)
    configure(sd, metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": {"kind": "regex"},
                          "scale": "binary", "direction": "higher"})
    write_cases(sd, 3)
    cru("lock", sid, "--ts", TS)
    cru("power", sid, "--ts", TS)
    cru("run", sid, "--exploratory", "--ts", TS)
    r = cru("extract", sid, "--ts", TS)
    check("regex oracle without 'pattern' errors cleanly (no traceback)",
          "Traceback" not in r.stderr and r.returncode == 2,
          f"rc={r.returncode} tail={r.stderr.strip().splitlines()[-1] if r.stderr else ''}")


def test_multiarm_analyze_coverage():
    """A 3-arm study collects & scores all arms, but analyze silently compares only
    baseline vs the FIRST treatment. The 3rd arm's data should not vanish without a
    trace — analyze should cover it or emit a warning."""
    sid = "marm"
    sd = new_study(sid)
    configure(sd, arms=[{"name": "A_base", "role": "baseline", "command": "echo 0"},
                        {"name": "B_treat", "role": "treatment", "command": "echo 1"},
                        {"name": "C_treat2", "role": "treatment", "command": "echo 1"}],
              metric={"name": "m", "extractor": {"kind": "oracle"}, "oracle": {"kind": "exact"},
                      "scale": "binary", "direction": "higher"})
    write_cases(sd, 6)
    cru("lock", sid, "--ts", TS)
    cru("power", sid, "--ts", TS)
    cru("run", sid, "--exploratory", "--ts", TS)
    cru("extract", sid, "--ts", TS)
    r = cru("analyze", sid, "--ts", TS)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    covered = "C_treat2" in json.dumps(a) or "C_treat2" in r.stdout or "arm" in r.stdout.lower() and "ignore" in r.stdout.lower()
    check("analyze does not silently drop extra treatment arms", covered,
          "C_treat2 collected & scored but never referenced by analyze or any warning")


def test_grim_statcheck_wired():
    """docs/01 §4 lists GRIM/statcheck as advisory checks in v1; grim_consistent()
    exists in the kernel but is never called. analyze output should carry an
    advisory (grim/statcheck/corrected p). Currently it does not."""
    sid = "advis"
    sd = new_study(sid)
    configure(sd)
    write_cases(sd, 1)
    cru("lock", sid, "--ts", TS)
    write_scores(sd, ones(18, 20), ones(10, 20))
    cru("analyze", sid, "--ts", TS)
    a = json.load(open(os.path.join(sd, "analysis.json")))
    wired = any(k in a for k in ("grim", "grim_consistent", "statcheck", "corrected_p", "family_p"))
    check("GRIM/statcheck advisory is wired into analyze output", wired, f"analysis keys={sorted(a)}")


def main():
    tests = [
        # PASS section
        test_continuous_end_to_end, test_direction_lower_superiority,
        test_noninferiority_holds_and_fails, test_threshold_runs,
        test_three_arms_all_run_and_scored, test_oracle_kinds, test_gate1_boundary,
        test_resumability, test_degenerate_samples_no_crash, test_all_pass_all_fail_ties,
        test_malformed_definitions_refused, test_missing_files_clean_errors,
        test_judge_receipt_corruption, test_immutability_and_tamper,
        # KNOWN-BUG section
        test_neq_two_sided, test_noninferiority_success_label, test_two_baseline_rejected,
        test_power_malformed_clean, test_regex_missing_pattern_clean,
        test_multiarm_analyze_coverage, test_grim_statcheck_wired,
    ]
    for t in tests:
        try:
            t()
        except Exception as e:
            RESULTS.append((f"{t.__name__} raised {type(e).__name__}: {e}", False))

    regressions, revealed, fixed = [], [], []
    print()
    for name, ok in RESULTS:
        known = name in KNOWN_BUGS
        if ok and not known:
            tag = "OK  "
        elif ok and known:
            tag = "FIXED?"; fixed.append(name)
        elif not ok and known:
            tag = "BUG "; revealed.append(name)
        else:
            tag = "REGR"; regressions.append(name)
        print(f"[{tag}] {name}")

    print("\n" + "=" * 72)
    print(f"  passed (regression guards): {sum(1 for n, o in RESULTS if o and n not in KNOWN_BUGS)}")
    print(f"  REVEALED BUGS (expected fails, pinned): {len(revealed)}")
    for n in revealed:
        print(f"      · {n}")
    if fixed:
        print(f"  BUGS APPARENTLY FIXED (remove from KNOWN_BUGS): {len(fixed)}")
        for n in fixed:
            print(f"      · {n}")
    if regressions:
        print(f"  REGRESSIONS (unexpected — FAILURE): {len(regressions)}")
        for n in regressions:
            print(f"      · {n}")
    print("=" * 72)
    print("RESULT:", "PASS (bugs pinned)" if not regressions else f"FAIL — {len(regressions)} regression(s)")
    return 1 if regressions else 0


if __name__ == "__main__":
    sys.exit(main())
