#!/usr/bin/env python3
"""End-to-end: full oracle pipeline + Gate 0 (lock) and Gate 1 (power) refusals.

Runnable standalone: `python3 tests/test_pipeline.py` (exit 0 = pass).
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(HERE, "..", "scripts", "crucible.py")
HOME = tempfile.mkdtemp(prefix="crucible-test-")
ENV = dict(os.environ, CRUCIBLE_HOME=HOME)
FAILS = []


def run(*args, expect=0):
    r = subprocess.run([sys.executable, CORE, *args], env=ENV, capture_output=True, text=True)
    ok = r.returncode == expect
    print(f"[{'OK ' if ok else 'FAIL'}] crucible {' '.join(a for a in args if not a.startswith('/'))}"
          f"  (exit {r.returncode}, want {expect})")
    if not ok:
        print(r.stdout, r.stderr)
        FAILS.append(" ".join(args))
    return r


def put(p, o):
    with open(p, "w") as f:
        json.dump(o, f, indent=2)


def main():
    run("new", "demo", "--title", "pipeline test")
    sd = os.path.join(HOME, "demo")
    d = json.load(open(os.path.join(sd, "definition.json")))
    d["hypothesis"] = "B echoes the input (correct); A always says 0 (wrong)."
    d["arms"] = [{"name": "A_control", "role": "baseline", "command": "echo 0"},
                 {"name": "B_treatment", "role": "treatment", "command": "cat {input_file}"}]
    d["primary_metric"] = {"name": "correct", "extractor": {"kind": "oracle"},
                           "oracle": {"kind": "exact"}, "scale": "binary", "direction": "higher"}
    d["decision_rule"] = {"kind": "superiority", "delta": 0.3, "alpha": 0.05, "power": 0.80}
    d["sample_plan"] = {"planned_n_per_arm": 50, "effect_justification": "pilot",
                        "seed": 42, "baseline_rate": 0.5, "baseline_sd": None}
    d["analysis_plan"] = {"test": "two_proportion", "paired": True, "corrections": "none"}
    put(os.path.join(sd, "definition.json"), d)
    with open(os.path.join(sd, "cases.jsonl"), "w") as f:
        for i in range(50):
            f.write(json.dumps({"id": f"c{i:03d}", "input": "1", "gold": "1"}) + "\n")

    run("run", "demo", expect=3)                 # Gate 0: no lock
    run("frame", "demo")
    run("lock", "demo")
    tampered = dict(d); tampered["title"] = "changed"
    put(os.path.join(sd, "definition.json"), tampered)
    run("lock", "demo", expect=3)                # immutability
    put(os.path.join(sd, "definition.json"), d)
    run("power", "demo")
    run("run", "demo")                           # powered → confirmatory
    run("extract", "demo")
    run("analyze", "demo")
    run("conclude", "demo")
    run("status", "demo")
    rep = open(os.path.join(sd, "report.md")).read()
    for want in ("CONFIRMATORY", "SUPPORTED"):
        if want not in rep:
            FAILS.append(f"report missing {want}")

    # Gate 1 refuse + exploratory waiver
    run("new", "under")
    sd2 = os.path.join(HOME, "under")
    u = json.load(open(os.path.join(sd2, "definition.json")))
    u["arms"] = d["arms"]; u["primary_metric"] = d["primary_metric"]
    u["hypothesis"] = "tiny delta"
    u["decision_rule"] = {"kind": "superiority", "delta": 0.01, "alpha": 0.05, "power": 0.80}
    u["sample_plan"] = {"planned_n_per_arm": 20, "effect_justification": "x", "seed": 1,
                        "baseline_rate": 0.5, "baseline_sd": None}
    u["analysis_plan"] = d["analysis_plan"]
    put(os.path.join(sd2, "definition.json"), u)
    with open(os.path.join(sd2, "cases.jsonl"), "w") as f:
        for i in range(20):
            f.write(json.dumps({"id": f"c{i}", "input": "1", "gold": "1"}) + "\n")
    run("lock", "under")
    run("power", "under")
    run("run", "under", expect=3)                # Gate 1: underpowered
    run("run", "under", "--exploratory")
    run("extract", "under")
    run("analyze", "under")
    run("conclude", "under")
    if "EXPLORATORY" not in open(os.path.join(sd2, "report.md")).read():
        FAILS.append("expected EXPLORATORY")

    print("RESULT:", "PASS" if not FAILS else f"FAIL {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
