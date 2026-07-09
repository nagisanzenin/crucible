#!/usr/bin/env python3
"""Security regression guards — the exact gate-bypasses a red-team audit found, now
each proven CLOSED. Every test performs the exploit and asserts the gate holds.

Runnable standalone: `python3 tests/test_security.py` (exit 0 = pass).
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(HERE, "..", "scripts", "crucible.py")
HOME = tempfile.mkdtemp(prefix="crucible-sec-")
ENV = dict(os.environ, CRUCIBLE_HOME=HOME)
TS = "2026-07-09T00:00:00Z"
FAILS = []


def cru(*args):
    return subprocess.run([sys.executable, CORE, *args], env=ENV, capture_output=True, text=True)


def put(p, o):
    with open(p, "w") as f:
        json.dump(o, f, indent=2)


def check(name, ok, detail=""):
    print(f"[{'OK ' if ok else 'FAIL'}] {name}")
    if not ok:
        if detail:
            print("      ", detail)
        FAILS.append(name)


def oracle_study(sid, n=40, delta=0.3, arms=None, gold="1", inp="1"):
    """A measurable oracle A/B: A_control='echo 0' (wrong), B='cat' (echoes input)."""
    cru("new", sid)
    sd = os.path.join(HOME, sid)
    d = json.load(open(os.path.join(sd, "definition.json")))
    d["hypothesis"] = "B beats A"
    d["arms"] = arms or [{"name": "A_control", "role": "baseline", "command": "echo 0"},
                         {"name": "B_treatment", "role": "treatment", "command": "cat {input_file}"}]
    d["primary_metric"] = {"name": "correct", "extractor": {"kind": "oracle"},
                           "oracle": {"kind": "exact"}, "scale": "binary", "direction": "higher"}
    d["decision_rule"] = {"kind": "superiority", "delta": delta, "alpha": 0.05, "power": 0.80}
    d["sample_plan"] = {"planned_n_per_arm": n, "effect_justification": "pilot", "seed": 3,
                        "baseline_rate": 0.5, "baseline_sd": None}
    d["analysis_plan"] = {"test": "two_proportion", "corrections": "none"}
    put(os.path.join(sd, "definition.json"), d)
    with open(os.path.join(sd, "cases.jsonl"), "w") as f:
        for i in range(n):
            f.write(json.dumps({"id": f"c{i:04d}", "input": inp, "gold": gold}) + "\n")
    return sd


# 1 — Gate 0: forging the frozen definition inside study.lock is detected (self-auth)
def t_forge_lock():
    sd = oracle_study("forge")
    cru("lock", "forge", "--ts", TS)
    lock = json.load(open(os.path.join(sd, "study.lock")))
    lock["definition"]["hypothesis"] = "POST-HOC: whatever I found"       # forge, keep old hash
    lock["definition"]["decision_rule"]["delta"] = 0.01
    put(os.path.join(sd, "study.lock"), lock)
    r = cru("run", "forge", "--ts", TS)
    check("Gate 0: forged study.lock definition is refused (self-auth)",
          r.returncode == 3 and "integrity" in r.stderr.lower(), r.stderr[-160:])


# 2 — Gate 1: editing power.json does NOT let an underpowered run pass (n re-derived)
def t_power_tamper():
    sd = oracle_study("powtamp", n=20, delta=0.02)   # needs thousands; has 20
    cru("lock", "powtamp", "--ts", TS)
    cru("power", "powtamp", "--ts", TS)
    pj = json.load(open(os.path.join(sd, "power.json")))
    pj["required_n_per_arm"] = 1                      # forge the gate input
    put(os.path.join(sd, "power.json"), pj)
    r = cru("run", "powtamp", "--ts", TS)             # no --exploratory
    check("Gate 1: tampered power.json cannot pass an underpowered run",
          r.returncode == 3 and "underpowered" in r.stderr.lower(), r.stderr[-160:])


# 3 — Gate 2: editing judge-card.json cannot un-block a disqualified judge
def t_judge_card_tamper():
    cru("new", "jtamp")
    sd = os.path.join(HOME, "jtamp")
    d = json.load(open(os.path.join(sd, "definition.json")))
    d["arms"] = [{"name": "A_control", "role": "baseline", "command": "echo 0"},
                 {"name": "B_treatment", "role": "treatment", "command": "cat {input_file}"}]
    d["primary_metric"] = {"name": "c", "extractor": {"kind": "judge"}, "oracle": None,
                           "scale": "binary", "direction": "higher"}
    d["decision_rule"] = {"kind": "superiority", "delta": 0.3, "alpha": 0.05, "power": 0.80}
    d["sample_plan"] = {"planned_n_per_arm": 40, "effect_justification": "x", "seed": 3,
                        "baseline_rate": 0.5, "baseline_sd": None}
    d["analysis_plan"] = {"test": "two_proportion", "corrections": "none"}
    d["judge"] = {"rubric": "pass if 1", "gold_set": "gold.jsonl",
                  "pass_condition": "t>b", "kappa_floor": 0.6}
    put(os.path.join(sd, "definition.json"), d)
    with open(os.path.join(sd, "cases.jsonl"), "w") as f:
        for i in range(40):
            f.write(json.dumps({"id": f"c{i:04d}", "input": "1"}) + "\n")
    with open(os.path.join(sd, "gold.jsonl"), "w") as f:
        for o, lab in [("1", 1), ("1", 1), ("0", 0), ("0", 0)]:
            f.write(json.dumps({"input": "x", "output": o, "label": lab}) + "\n")
    cru("lock", "jtamp", "--ts", TS); cru("power", "jtamp", "--ts", TS); cru("run", "jtamp", "--ts", TS)
    cru("judge-payload", "jtamp", "--out", os.path.join(sd, "p.json"), "--ts", TS)
    items = json.load(open(os.path.join(sd, "p.json")))["items"]
    put(os.path.join(sd, "r.json"), [{"item_id": it["item_id"], "verdict": "fail"} for it in items])
    cru("judge-apply", "jtamp", "--receipts", os.path.join(sd, "r.json"), "--ts", TS)  # → BLOCKED
    card = json.load(open(os.path.join(sd, "judge-card.json")))
    card["status"] = "QUALIFIED"; card["kappa"] = 0.99                # forge the card
    put(os.path.join(sd, "judge-card.json"), card)
    cru("analyze", "jtamp", "--ts", TS)
    r = cru("conclude", "jtamp", "--ts", TS)
    check("Gate 2: forged judge-card cannot un-block a disqualified judge",
          r.returncode == 3 and "GATE 2" in r.stderr, r.stderr[-160:])


# 4 — Gate 0: deleting study.lock then re-locking a changed design is refused (ledger)
def t_delete_lock_relock():
    sd = oracle_study("relock")
    cru("lock", "relock", "--ts", TS)
    os.remove(os.path.join(sd, "study.lock"))            # try to erase the lock
    d = json.load(open(os.path.join(sd, "definition.json")))
    d["decision_rule"]["delta"] = 0.9                    # move the goalpost
    put(os.path.join(sd, "definition.json"), d)
    r = cru("lock", "relock", "--ts", TS)
    check("Gate 0: rm study.lock + re-lock a changed design is refused (ledger remembers)",
          r.returncode == 3 and "immutable" in r.stderr.lower(), r.stderr[-160:])


# 5 — audit trail: a mid-chain ledger edit is detected at conclude and by `ledger`
def t_ledger_tamper():
    sd = oracle_study("ledtamp", n=20, delta=0.02)       # underpowered → run is EXPLORATORY
    cru("lock", "ledtamp", "--ts", TS); cru("power", "ledtamp", "--ts", TS)
    cru("run", "ledtamp", "--exploratory", "--ts", TS); cru("extract", "ledtamp", "--ts", TS)
    cru("analyze", "ledtamp", "--ts", TS)
    lines = [json.loads(l) for l in open(os.path.join(sd, "ledger.jsonl"))]
    forged = False
    for e in lines:                                       # forge exploratory → confirmatory
        if e["event"] == "run":
            e["confirmatory"] = True
            e["reasons"] = []
            forged = True
    with open(os.path.join(sd, "ledger.jsonl"), "w") as f:
        for e in lines:
            f.write(json.dumps(e) + "\n")
    r = cru("conclude", "ledtamp", "--ts", TS)
    check("audit: a mid-chain ledger edit breaks the hash chain and conclude refuses",
          forged and r.returncode == 3 and "integrity" in r.stderr.lower(), r.stderr[-160:])
    check("audit: `ledger` flags a broken chain", cru("ledger", "ledtamp").returncode == 3)


# 6 — whole pipeline: hand-written run.json/analysis.json can't fabricate a conclusion
def t_fabricate_files():
    sd = oracle_study("fab")
    cru("lock", "fab", "--ts", TS)                        # locked, but never run
    put(os.path.join(sd, "run.json"), {"n_per_arm": 999, "confirmatory": True, "reasons": [], "seed": 3})
    put(os.path.join(sd, "analysis.json"),
        {"effect": 1.0, "ci": [0.9, 1.0], "p": 0.0, "significant": True, "meets_delta": True})
    r = cru("conclude", "fab", "--ts", TS)
    check("pipeline: hand-written run/analysis files cannot fabricate a conclusion",
          r.returncode == 3 and "run" in r.stderr.lower(), r.stderr[-160:])


# 7 — RCE: an untrusted case id with shell metacharacters is rejected, no execution
def t_rce_case_id():
    pwned = os.path.join(HOME, "PWNED")
    sd = oracle_study("rce")
    with open(os.path.join(sd, "cases.jsonl"), "w") as f:
        f.write(json.dumps({"id": f"x; touch {pwned}; echo", "input": "1", "gold": "1"}) + "\n")
    cru("lock", "rce", "--ts", TS)
    r = cru("run", "rce", "--exploratory", "--ts", TS)
    check("RCE: malicious case id is rejected before any command runs",
          r.returncode == 2 and not os.path.exists(pwned) and "invalid sample id" in r.stderr.lower(),
          r.stderr[-160:])


def main():
    for t in (t_forge_lock, t_power_tamper, t_judge_card_tamper, t_delete_lock_relock,
              t_ledger_tamper, t_fabricate_files, t_rce_case_id):
        try:
            t()
        except Exception as e:
            check(f"{t.__name__} raised {type(e).__name__}", False, str(e))
    print("\nRESULT:", "PASS" if not FAILS else f"FAIL {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
