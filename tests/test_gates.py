#!/usr/bin/env python3
"""Gate 2 (blind judge qualification) + prereg-guard hook + payload blindness.

Runnable standalone: `python3 tests/test_gates.py` (exit 0 = pass).
"""
import json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(HERE, "..", "scripts", "crucible.py")
HOOK = os.path.join(HERE, "..", "hooks", "prereg_guard.py")
HOME = tempfile.mkdtemp(prefix="crucible-test-")
ENV = dict(os.environ, CRUCIBLE_HOME=HOME)
FAILS = []


def run(*args, expect=0):
    r = subprocess.run([sys.executable, CORE, *args], env=ENV, capture_output=True, text=True)
    ok = r.returncode == expect
    print(f"[{'OK ' if ok else 'FAIL'}] crucible {args[0]} {args[1] if len(args) > 1 else ''}"
          f"  (exit {r.returncode}, want {expect})")
    if not ok:
        print(r.stdout, r.stderr); FAILS.append(" ".join(args))
    return r


def hook(path, expect):
    r = subprocess.run([sys.executable, HOOK], env=ENV, capture_output=True, text=True,
                       input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": path}}))
    ok = r.returncode == expect
    print(f"[{'OK ' if ok else 'FAIL'}] hook {os.path.relpath(path, HOME)}  (exit {r.returncode}, want {expect})")
    if not ok:
        FAILS.append(f"hook:{path}")


def put(p, o):
    with open(p, "w") as f:
        json.dump(o, f, indent=2)


def main():
    run("new", "j1")
    sd = os.path.join(HOME, "j1")
    d = json.load(open(os.path.join(sd, "definition.json")))
    d["hypothesis"] = "B outputs 1 (pass); A outputs 0 (fail)."
    d["arms"] = [{"name": "A_control", "role": "baseline", "command": "echo 0"},
                 {"name": "B_treatment", "role": "treatment", "command": "cat {input_file}"}]
    d["primary_metric"] = {"name": "correct", "extractor": {"kind": "judge"}, "oracle": None,
                           "scale": "binary", "direction": "higher"}
    d["decision_rule"] = {"kind": "superiority", "delta": 0.3, "alpha": 0.05, "power": 0.80}
    d["sample_plan"] = {"planned_n_per_arm": 50, "effect_justification": "pilot", "seed": 7,
                        "baseline_rate": 0.5, "baseline_sd": None}
    d["analysis_plan"] = {"test": "two_proportion", "paired": True, "corrections": "none"}
    d["judge"] = {"rubric": "PASS if the output is exactly 1.", "gold_set": "gold.jsonl",
                  "pass_condition": "treatment > baseline", "kappa_floor": 0.6}
    put(os.path.join(sd, "definition.json"), d)
    with open(os.path.join(sd, "cases.jsonl"), "w") as f:
        for i in range(50):
            f.write(json.dumps({"id": f"c{i:03d}", "input": "1"}) + "\n")
    with open(os.path.join(sd, "gold.jsonl"), "w") as f:
        for o, lab in [("1", 1), ("1", 1), ("0", 0), ("0", 0)]:
            f.write(json.dumps({"input": "x", "output": o, "label": lab}) + "\n")

    run("lock", "j1"); run("power", "j1"); run("run", "j1")
    pj = os.path.join(sd, "payload.json")
    run("judge-payload", "j1", "--out", pj)

    # blindness: every item has exactly {item_id, input, output}, nothing that names an arm
    payload = json.load(open(pj))
    forbidden = {"arm", "role", "treatment", "control", "baseline", "hypothesis", "metric", "direction"}
    for it in payload["items"]:
        if set(it.keys()) != {"item_id", "input", "output"} or (forbidden & set(it.keys())):
            FAILS.append("payload not blind")
            break
    if len(payload["items"]) != 104:
        FAILS.append(f"expected 104 items, got {len(payload['items'])}")

    # qualified judge (blind rule on output) → concludes
    rq = [{"item_id": it["item_id"], "verdict": "pass" if it["output"].strip() == "1" else "fail"}
          for it in payload["items"]]
    put(os.path.join(sd, "rq.json"), rq)
    run("judge-apply", "j1", "--receipts", os.path.join(sd, "rq.json"))
    if json.load(open(os.path.join(sd, "judge-card.json")))["status"] != "QUALIFIED":
        FAILS.append("expected QUALIFIED")
    run("analyze", "j1"); run("conclude", "j1")

    # unqualified judge (always fail) → Gate 2 blocks conclude
    rb = [{"item_id": it["item_id"], "verdict": "fail"} for it in payload["items"]]
    put(os.path.join(sd, "rb.json"), rb)
    run("judge-apply", "j1", "--receipts", os.path.join(sd, "rb.json"))
    if json.load(open(os.path.join(sd, "judge-card.json")))["status"] != "UNQUALIFIED-BLOCKED":
        FAILS.append("expected BLOCKED")
    run("conclude", "j1", expect=3)

    # validate-all-before-apply
    put(os.path.join(sd, "rp.json"), rq[:-1])
    run("judge-apply", "j1", "--receipts", os.path.join(sd, "rp.json"), expect=2)

    # prereg-guard hook
    run("new", "draft")
    draft = os.path.join(HOME, "draft")
    hook(os.path.join(sd, "study.lock"), 2)
    hook(os.path.join(sd, "ledger.jsonl"), 2)
    hook(os.path.join(draft, "data", "x.out"), 2)
    hook(os.path.join(draft, "definition.json"), 0)
    hook(os.path.join(HOME, "elsewhere.txt"), 0)

    print("RESULT:", "PASS" if not FAILS else f"FAIL {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
