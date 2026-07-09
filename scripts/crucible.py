#!/usr/bin/env python3
"""crucible — the deterministic core.

Doctrine (inherited from effort.py / engram.py): this core is the single source of
truth. The LLM never computes a pass rate, a p-value, a required n, or a gate
decision — it shells out to these verbs, and each verb refuses out of order. That
refusal, in Python, is what makes the three hard gates hold on ANY harness.

Gates:
  0  pre-registration lock   — `run` refuses until a matching study.lock exists
  1  computed sample-size    — `run` refuses a CONFIRMATORY result below required n
  2  blind independent judge — `conclude` refuses if the judge failed qualification

Stdlib only. See docs/01-architecture.md for the full contract.
"""

import argparse
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
from datetime import datetime, timezone

# ─────────────────────────────────────────────────────────────────────────────
# Paths & IO
# ─────────────────────────────────────────────────────────────────────────────

EXIT_OK, EXIT_ERR, EXIT_USAGE, EXIT_GATE = 0, 1, 2, 3

VERDICT_SCORE = {"pass": 1.0, "partial": 0.5, "fail": 0.0}
FORBIDDEN_JUDGE_KEYS = {"arm", "role", "treatment", "control", "baseline",
                        "hypothesis", "metric", "direction", "condition", "tier"}


def studies_root():
    root = os.environ.get("CRUCIBLE_HOME")
    if root:
        return os.path.abspath(os.path.expanduser(root))
    return os.path.join(os.path.expanduser("~"), "crucible-studies")


def _require_within_root(path):
    root = os.path.realpath(studies_root())
    rp = os.path.realpath(path)
    if rp != root and not rp.startswith(root + os.sep):
        die(f"refusing to touch a path outside {root}: {path}")
    return path


def study_dir(study_id):
    return os.path.join(studies_root(), study_id)


def now_iso(ts=None):
    if ts:
        return ts
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def die(msg, code=EXIT_ERR):
    sys.stderr.write(f"crucible: {msg}\n")
    sys.exit(code)


def gate_refuse(msg, nxt=None):
    sys.stderr.write(f"\n  ✗ GATE REFUSED\n    {msg}\n")
    if nxt:
        sys.stderr.write(f"    → next: {nxt}\n")
    sys.stderr.write("\n")
    sys.exit(EXIT_GATE)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def atomic_write_json(path, obj):
    _require_within_root(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def write_text(path, text):
    _require_within_root(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def append_jsonl(path, obj):
    _require_within_root(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def slugify(s):
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s.strip().lower())
    return re.sub(r"-+", "-", s).strip("-") or "study"


# ─────────────────────────────────────────────────────────────────────────────
# Statistics kernel (ported in spirit from effortmining/bench/effort.py)
# ─────────────────────────────────────────────────────────────────────────────

def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p):
    """Inverse standard-normal CDF (Acklam's rational approximation)."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
               ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / \
               (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)
    q = math.sqrt(-2 * math.log(1 - p))
    return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
            ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)


def wilson_interval(k, n, alpha=0.05):
    if n == 0:
        return (0.0, 0.0, 1.0)
    z = norm_ppf(1 - alpha / 2)
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z / denom) * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (p, max(0.0, center - half), min(1.0, center + half))


def newcombe_diff_ci(k1, n1, k2, n2, alpha=0.05):
    """Newcombe method-10 CI for the difference of two proportions (p1 - p2)."""
    p1, l1, u1 = wilson_interval(k1, n1, alpha)
    p2, l2, u2 = wilson_interval(k2, n2, alpha)
    diff = p1 - p2
    lower = diff - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)
    upper = diff + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)
    return (diff, max(-1.0, lower), min(1.0, upper))


def two_proportion_z(k1, n1, k2, n2):
    if n1 == 0 or n2 == 0:
        return (0.0, 1.0)
    p1, p2 = k1 / n1, k2 / n2
    pool = (k1 + k2) / (n1 + n2)
    se = math.sqrt(pool * (1 - pool) * (1 / n1 + 1 / n2))
    if se == 0:
        return (0.0, 1.0)
    z = (p1 - p2) / se
    p = 2 * (1 - norm_cdf(abs(z)))
    return (z, p)


def mean_sd(xs):
    n = len(xs)
    if n == 0:
        return (0.0, 0.0)
    m = sum(xs) / n
    if n == 1:
        return (m, 0.0)
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    return (m, math.sqrt(var))


def bootstrap_diff_ci(a, b, alpha=0.05, iters=10000, seed=0):
    """Percentile bootstrap CI for mean(a) - mean(b)."""
    if not a or not b:
        return (0.0, 0.0, 0.0)
    rng = random.Random(seed)
    na, nb = len(a), len(b)
    diffs = []
    for _ in range(iters):
        ma = sum(a[rng.randrange(na)] for _ in range(na)) / na
        mb = sum(b[rng.randrange(nb)] for _ in range(nb)) / nb
        diffs.append(ma - mb)
    diffs.sort()
    lo = diffs[int((alpha / 2) * iters)]
    hi = diffs[min(iters - 1, int((1 - alpha / 2) * iters))]
    return ((sum(a) / na) - (sum(b) / nb), lo, hi)


def permutation_p(a, b, iters=10000, seed=0):
    """Two-sided permutation test p-value for a difference in means."""
    if not a or not b:
        return 1.0
    obs = abs(sum(a) / len(a) - sum(b) / len(b))
    pooled = list(a) + list(b)
    na = len(a)
    rng = random.Random(seed)
    count = 0
    for _ in range(iters):
        rng.shuffle(pooled)
        d = abs(sum(pooled[:na]) / na - sum(pooled[na:]) / (len(pooled) - na))
        if d >= obs - 1e-12:
            count += 1
    return (count + 1) / (iters + 1)


def power_n_means(d, alpha=0.05, power=0.80):
    if d <= 0:
        return math.inf
    z = norm_ppf(1 - alpha / 2) + norm_ppf(power)
    return math.ceil(2 * (z ** 2) / (d ** 2))


def power_n_proportions(p1, p2, alpha=0.05, power=0.80):
    if p1 == p2:
        return math.inf
    za, zb = norm_ppf(1 - alpha / 2), norm_ppf(power)
    pbar = (p1 + p2) / 2
    num = (za * math.sqrt(2 * pbar * (1 - pbar)) +
           zb * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2
    return math.ceil(num / (p1 - p2) ** 2)


def mde_means(n, alpha=0.05, power=0.80):
    z = norm_ppf(1 - alpha / 2) + norm_ppf(power)
    return z * math.sqrt(2.0 / n) if n > 0 else math.inf


def mde_proportions(n, p_base, alpha=0.05, power=0.80):
    z = norm_ppf(1 - alpha / 2) + norm_ppf(power)
    return z * math.sqrt(2 * p_base * (1 - p_base) / n) if n > 0 else math.inf


def grim_consistent(reported_mean, n, decimals):
    """GRIM: mean of n integer observations must land on a k/n grid."""
    if n == 0:
        return True
    k = round(reported_mean * n)
    return round(k / n, decimals) == round(reported_mean, decimals)


# ─────────────────────────────────────────────────────────────────────────────
# Study model
# ─────────────────────────────────────────────────────────────────────────────

REQUIRED_TOP = ["study_id", "title", "hypothesis", "design", "arms",
                "samples", "primary_metric", "decision_rule",
                "sample_plan", "analysis_plan"]


def load_definition(study_id):
    path = os.path.join(study_dir(study_id), "definition.json")
    d = read_json(path)
    if d is None:
        die(f"no study '{study_id}' at {path}. Run: crucible new {study_id}", EXIT_USAGE)
    return d


def validate_definition(d):
    missing = [k for k in REQUIRED_TOP if k not in d]
    if missing:
        return f"definition missing required fields: {', '.join(missing)}"
    if not isinstance(d.get("arms"), list) or len(d["arms"]) < 2:
        return "a comparative study needs >= 2 arms"
    roles = [a.get("role") for a in d["arms"]]
    if "baseline" not in roles:
        return "exactly one arm must have role 'baseline'"
    for a in d["arms"]:
        if "name" not in a or "command" not in a:
            return "each arm needs a 'name' and a 'command'"
    pm = d.get("primary_metric", {})
    if pm.get("extractor", {}).get("kind") not in ("oracle", "judge"):
        return "primary_metric.extractor.kind must be 'oracle' or 'judge'"
    if pm.get("scale") not in ("binary", "continuous"):
        return "primary_metric.scale must be 'binary' or 'continuous'"
    dr = d.get("decision_rule", {})
    if dr.get("kind") not in ("superiority", "noninferiority", "threshold"):
        return "decision_rule.kind must be superiority|noninferiority|threshold"
    return None


def load_lock(study_id):
    return read_json(os.path.join(study_dir(study_id), "study.lock"))


def locked_definition(study_id):
    """The authoritative definition is the one frozen in the lock."""
    lock = load_lock(study_id)
    if not lock:
        return None
    return lock["definition"]


def ledger_path(study_id):
    return os.path.join(study_dir(study_id), "ledger.jsonl")


def ledger_append(study_id, event, ts=None, **kw):
    rec = {"event": event, "ts": now_iso(ts)}
    rec.update(kw)
    append_jsonl(ledger_path(study_id), rec)


def ledger_count(study_id, event):
    return sum(1 for r in read_jsonl(ledger_path(study_id)) if r.get("event") == event)


def baseline_arm(d):
    for a in d["arms"]:
        if a.get("role") == "baseline":
            return a
    return d["arms"][0]


def treatment_arms(d):
    b = baseline_arm(d)
    return [a for a in d["arms"] if a["name"] != b["name"]]


def load_samples(study_id, d):
    src = d["samples"]
    path = os.path.join(study_dir(study_id), src.get("path", "cases.jsonl"))
    if not os.path.exists(path):
        die(f"samples file not found: {path}", EXIT_USAGE)
    rows = read_jsonl(path)
    for i, r in enumerate(rows):
        if "id" not in r:
            r["id"] = f"s{i:04d}"
        if "input" not in r:
            r["input"] = ""
    return rows


def required_n(study_id):
    p = read_json(os.path.join(study_dir(study_id), "power.json"))
    return p.get("required_n_per_arm") if p else None


def opaque_id(seed, *parts):
    return sha256_hex(f"{seed}|" + "|".join(str(p) for p in parts))[:12]


# ─────────────────────────────────────────────────────────────────────────────
# Commands
# ─────────────────────────────────────────────────────────────────────────────

def cmd_new(args):
    sid = slugify(args.study)
    sd = study_dir(sid)
    if os.path.exists(os.path.join(sd, "definition.json")):
        die(f"study '{sid}' already exists at {sd}", EXIT_USAGE)
    template = {
        "study_id": sid,
        "title": args.title or "TODO: one-line study title",
        "hypothesis": "TODO: a falsifiable statement (X beats Y on metric M).",
        "design": "comparative",
        "arms": [
            {"name": "A_control", "role": "baseline",
             "command": "cat {input_file}"},
            {"name": "B_treatment", "role": "treatment",
             "command": "cat {input_file}"},
        ],
        "samples": {"source": "file", "path": "cases.jsonl"},
        "unit_of_analysis": "case",
        "primary_metric": {
            "name": "correctness",
            "extractor": {"kind": "judge"},
            "oracle": None,
            "scale": "binary",
            "direction": "higher",
        },
        "decision_rule": {"kind": "superiority", "delta": 0.05,
                          "alpha": 0.05, "power": 0.80},
        "sample_plan": {
            "planned_n_per_arm": 200,
            "effect_justification": "TODO: cite the pilot / prior that motivates the delta.",
            "seed": 20260101,
            "baseline_rate": 0.5,
            "baseline_sd": None,
        },
        "analysis_plan": {"test": "two_proportion", "paired": True,
                          "corrections": "none"},
        "judge": {
            "rubric": "TODO: PASS if <criterion>, else FAIL.",
            "gold_set": None,
            "pass_condition": "treatment rate exceeds baseline by >= delta with CI lower bound > 0",
            "kappa_floor": 0.6,
        },
        "exploratory_allowed": True,
    }
    atomic_write_json(os.path.join(sd, "definition.json"), template)
    append_jsonl(os.path.join(sd, "cases.jsonl"),
                 {"id": "example-1", "input": "2+2=?", "gold": "4"})
    append_jsonl(os.path.join(sd, "cases.jsonl"),
                 {"id": "example-2", "input": "capital of France?", "gold": "Paris"})
    print(f"\n  ✓ study scaffolded: {sd}")
    print(f"    edit    {os.path.join(sd, 'definition.json')}")
    print(f"    edit    {os.path.join(sd, 'cases.jsonl')}   (one JSON object per line: id, input, gold?)")
    print(f"    then    crucible frame {sid}   (lint)  →  crucible lock {sid}\n")


def cmd_frame(args):
    d = load_definition(args.study)
    err = validate_definition(d)
    issues = []
    if err:
        issues.append(("STRUCTURE", err))
    for field, hint in [("hypothesis", "hypothesis"), ("title", "title"),
                        ("effect_justification", "sample_plan.effect_justification")]:
        val = d.get(field) or d.get("sample_plan", {}).get(field, "")
        if isinstance(val, str) and val.strip().upper().startswith("TODO"):
            issues.append(("PLACEHOLDER", f"{hint} still says TODO"))
    if d.get("primary_metric", {}).get("extractor", {}).get("kind") == "judge":
        if str(d.get("judge", {}).get("rubric", "")).strip().upper().startswith("TODO"):
            issues.append(("PLACEHOLDER", "judge.rubric still says TODO"))
        if not d.get("judge", {}).get("gold_set"):
            issues.append(("ADVISORY", "no judge gold_set — the judge will run UNQUALIFIED (advisory stamp, not blocked)"))
    dr = d.get("decision_rule", {})
    if d.get("primary_metric", {}).get("scale") == "binary" and \
            d.get("sample_plan", {}).get("baseline_rate") is None:
        issues.append(("ADVISORY", "sample_plan.baseline_rate is null — needed to compute required n"))
    print(f"\n  frame lint — {args.study}")
    if not issues:
        print("    ✓ no issues. Ready to lock.\n    → crucible lock", args.study, "\n")
        return
    for kind, msg in issues:
        mark = "✗" if kind in ("STRUCTURE",) else "•"
        print(f"    {mark} [{kind}] {msg}")
    blocking = any(k == "STRUCTURE" for k, _ in issues)
    if blocking:
        print("\n    fix STRUCTURE issues before locking.\n")
        sys.exit(EXIT_USAGE)
    print("\n    advisories only — you may lock.\n    → crucible lock", args.study, "\n")


def cmd_lock(args):
    d = load_definition(args.study)
    err = validate_definition(d)
    if err:
        die(f"cannot lock an invalid definition: {err}", EXIT_USAGE)
    canon = canonical_json(d)
    h = sha256_hex(canon)
    existing = load_lock(args.study)
    if existing:
        if existing["hash"] == h:
            print(f"\n  ✓ already locked (hash {h[:12]}). Immutable.\n")
            return
        gate_refuse(
            f"study '{args.study}' is already locked with a DIFFERENT definition.\n"
            f"    locked hash:  {existing['hash'][:12]}\n"
            f"    current hash: {h[:12]}\n"
            "    A pre-registration is immutable. Changing the design means a NEW study_id.",
            nxt=f"crucible new {args.study}-v2   (and copy over what you want to keep)")
    lock = {"hash": h, "locked_ts": now_iso(args.ts), "definition": d}
    atomic_write_json(os.path.join(study_dir(args.study), "study.lock"), lock)
    ledger_append(args.study, "lock", ts=args.ts, hash=h)
    print(f"\n  ✓ GATE 0 armed — pre-registration LOCKED")
    print(f"    hash {h[:12]} · {now_iso(args.ts)}")
    print(f"    the definition is now immutable; data collection is unblocked.")
    print(f"    → crucible power {args.study}\n")


def _variance_inputs(d):
    sp = d.get("sample_plan", {})
    dr = d.get("decision_rule", {})
    delta = float(dr.get("delta", 0.0))
    alpha = float(dr.get("alpha", 0.05))
    power = float(dr.get("power", 0.80))
    return sp, dr, delta, alpha, power


def cmd_power(args):
    d = locked_definition(args.study) or load_definition(args.study)
    sp, dr, delta, alpha, power = _variance_inputs(d)
    scale = d["primary_metric"]["scale"]
    planned = int(sp.get("planned_n_per_arm", 0))
    result = {"scale": scale, "alpha": alpha, "power": power, "delta": delta,
              "planned_n_per_arm": planned}
    if delta <= 0:
        die("decision_rule.delta must be > 0 to compute power", EXIT_USAGE)

    if scale == "binary":
        p1 = sp.get("baseline_rate")
        if p1 is None:
            die("sample_plan.baseline_rate required to compute n for a binary metric", EXIT_USAGE)
        direction = d["primary_metric"].get("direction", "higher")
        p2 = p1 + delta if direction != "lower" else p1 - delta
        p2 = min(0.999, max(0.001, p2))
        need = power_n_proportions(p1, p2, alpha, power)
        mde = mde_proportions(planned, p1, alpha, power) if planned else None
        result.update({"baseline_rate": p1, "target_rate": p2})
    else:
        sd_ = sp.get("baseline_sd")
        if not sd_:
            die("sample_plan.baseline_sd required to compute n for a continuous metric", EXIT_USAGE)
        dcohen = delta / float(sd_)
        need = power_n_means(dcohen, alpha, power)
        mde = mde_means(planned, alpha, power) * float(sd_) if planned else None
        result.update({"baseline_sd": sd_, "cohen_d": round(dcohen, 4)})

    result["required_n_per_arm"] = None if need == math.inf else int(need)
    result["mde"] = None if mde is None else round(mde, 4)
    atomic_write_json(os.path.join(study_dir(args.study), "power.json"), result)
    ledger_append(args.study, "power", ts=args.ts,
                  required_n=result["required_n_per_arm"], planned=planned)

    print(f"\n  GATE 1 — power / sample size ({scale})")
    print(f"    target effect (delta): {delta}   α={alpha}   power={power}")
    print(f"    required n / arm:      {result['required_n_per_arm']}")
    print(f"    planned  n / arm:      {planned}")
    if result["mde"] is not None:
        print(f"    min detectable effect at planned n: {result['mde']}"
              + ("   ⚠ larger than your delta — underpowered" if result["mde"] > delta else ""))
    if result["required_n_per_arm"] and planned < result["required_n_per_arm"]:
        print(f"\n    ⚠ planned n is BELOW required n. `run` will refuse a CONFIRMATORY result.")
        print(f"      add samples, or accept an EXPLORATORY run with: crucible run {args.study} --exploratory")
    else:
        print(f"\n    ✓ planned n meets the requirement.")
    print(f"    → crucible run {args.study}\n")


def _run_one(command, cwd, input_text, input_file, timeout):
    cmd = command.replace("{input_file}", input_file) \
                 .replace("{sample_id}", os.path.basename(input_file))
    try:
        proc = subprocess.run(cmd, shell=True, cwd=cwd, input=input_text,
                              capture_output=True, text=True, timeout=timeout)
        return proc.stdout, proc.returncode
    except subprocess.TimeoutExpired:
        return "", -1


def cmd_run(args):
    lock = load_lock(args.study)
    if not lock:
        gate_refuse("GATE 0 — no pre-registration lock. Data collection is blocked.",
                    nxt=f"crucible lock {args.study}")
    d = lock["definition"]
    # tamper check: definition.json must still match the lock
    cur = load_definition(args.study)
    if sha256_hex(canonical_json(cur)) != lock["hash"]:
        sys.stderr.write("  ⚠ definition.json diverges from the lock; the LOCKED definition is authoritative.\n")

    samples = load_samples(args.study, d)
    n_have = len(samples)
    need = required_n(args.study)
    confirmatory = True
    reasons = []
    if need is None:
        confirmatory = False
        reasons.append("power not computed (run `crucible power` first for a confirmatory result)")
    elif n_have < need:
        if not args.exploratory:
            gate_refuse(
                f"GATE 1 — underpowered: you have {n_have} samples/arm but need {need} "
                f"for delta={d['decision_rule'].get('delta')} at "
                f"power={d['decision_rule'].get('power')}.",
                nxt=f"add samples to cases.jsonl, OR: crucible run {args.study} --exploratory")
        confirmatory = False
        reasons.append(f"explicit --exploratory waiver (n={n_have} < required {need})")

    sd = study_dir(args.study)
    seed = d.get("sample_plan", {}).get("seed", 0)
    order = list(range(len(samples)))
    random.Random(seed).shuffle(order)
    timeout = args.timeout

    done, ran = 0, 0
    for arm in d["arms"]:
        adir = os.path.join(sd, "data", arm["name"])
        for idx in order:
            s = samples[idx]
            out_path = os.path.join(adir, f"{s['id']}.out")
            in_path = os.path.join(adir, f"{s['id']}.in")
            if os.path.exists(out_path):
                done += 1
                continue
            write_text(in_path, str(s.get("input", "")))
            stdout, rc = _run_one(arm["command"], sd, str(s.get("input", "")),
                                  in_path, timeout)
            write_text(out_path, stdout)
            ran += 1
    ledger_append(args.study, "run", ts=args.ts, n_per_arm=n_have,
                  confirmatory=confirmatory, ran=ran, resumed=done)
    atomic_write_json(os.path.join(sd, "run.json"),
                      {"n_per_arm": n_have, "confirmatory": confirmatory,
                       "reasons": reasons, "seed": seed})
    print(f"\n  ✓ run complete — {len(d['arms'])} arms × {n_have} samples "
          f"({ran} executed, {done} resumed)")
    print(f"    result class: {'CONFIRMATORY' if confirmatory else 'EXPLORATORY'}"
          + ("" if confirmatory else f"  ({'; '.join(reasons)})"))
    kind = d["primary_metric"]["extractor"]["kind"]
    nxt = (f"crucible judge-payload {args.study} --out payload.json"
           if kind == "judge" else f"crucible extract {args.study}")
    print(f"    → {nxt}\n")


def _apply_oracle(oracle, output, sample):
    kind = oracle.get("kind")
    gold = str(sample.get("gold", ""))
    out = output.strip()
    if kind == "exact":
        return 1.0 if out == gold else 0.0
    if kind == "contains":
        return 1.0 if gold and gold in output else 0.0
    if kind == "regex":
        m = re.search(oracle["pattern"], output)
        if oracle.get("equals_gold"):
            return 1.0 if (m and m.group(oracle.get("group", 0)) == gold) else 0.0
        return 1.0 if m else 0.0
    die(f"unknown oracle kind: {kind}", EXIT_USAGE)


def cmd_extract(args):
    d = locked_definition(args.study)
    if not d:
        gate_refuse("no lock; nothing to extract.", nxt=f"crucible lock {args.study}")
    pm = d["primary_metric"]
    if pm["extractor"]["kind"] != "oracle":
        die("extractor.kind is 'judge' — use `crucible judge-payload` instead", EXIT_USAGE)
    oracle = pm.get("oracle") or {}
    samples = {s["id"]: s for s in load_samples(args.study, d)}
    sd = study_dir(args.study)
    scores = []
    for arm in d["arms"]:
        adir = os.path.join(sd, "data", arm["name"])
        for sid, s in samples.items():
            out_path = os.path.join(adir, f"{sid}.out")
            if not os.path.exists(out_path):
                die(f"missing output {out_path}; run the study first", EXIT_USAGE)
            with open(out_path, encoding="utf-8") as f:
                output = f.read()
            scores.append({"sample_id": sid, "arm": arm["name"],
                           "score": _apply_oracle(oracle, output, s)})
    path = os.path.join(sd, "scores.jsonl")
    if os.path.exists(path):
        os.remove(path)
    for row in scores:
        append_jsonl(path, row)
    ledger_append(args.study, "extract", ts=args.ts, n=len(scores))
    print(f"\n  ✓ extracted {len(scores)} scores via oracle "
          f"'{oracle.get('kind')}'\n    → crucible analyze {args.study}\n")


def cmd_judge_payload(args):
    d = locked_definition(args.study)
    if not d:
        gate_refuse("no lock.", nxt=f"crucible lock {args.study}")
    pm = d["primary_metric"]
    if pm["extractor"]["kind"] != "judge":
        die("extractor.kind is 'oracle' — no judge needed; use `crucible extract`", EXIT_USAGE)
    samples = {s["id"]: s for s in load_samples(args.study, d)}
    sd = study_dir(args.study)
    seed = d.get("sample_plan", {}).get("seed", 0)

    items, token_map = [], {}
    for arm in d["arms"]:
        adir = os.path.join(sd, "data", arm["name"])
        for sid, s in samples.items():
            out_path = os.path.join(adir, f"{sid}.out")
            if not os.path.exists(out_path):
                die(f"missing output {out_path}; run the study first", EXIT_USAGE)
            with open(out_path, encoding="utf-8") as f:
                output = f.read()
            tok = opaque_id(seed, sid, arm["name"])
            items.append({"item_id": tok, "input": s.get("input", ""), "output": output})
            token_map[tok] = {"sample_id": sid, "arm": arm["name"], "kind": "real"}

    # blind gold items (indistinguishable from real to the judge)
    gold_path = d.get("judge", {}).get("gold_set")
    if gold_path:
        gp = os.path.join(sd, gold_path)
        for i, g in enumerate(read_jsonl(gp)):
            tok = opaque_id(seed, "gold", i)
            items.append({"item_id": tok, "input": g.get("input", ""),
                          "output": g.get("output", "")})
            token_map[tok] = {"kind": "gold", "label": g.get("label")}

    random.Random(seed + 1).shuffle(items)

    # structural blindness self-check — the whole point of Gate 2
    for it in items:
        leaked = FORBIDDEN_JUDGE_KEYS & set(it.keys())
        if leaked:
            die(f"BUG: judge payload item leaks {leaked}; blindness violated", EXIT_ERR)
        if set(it.keys()) != {"item_id", "input", "output"}:
            die(f"BUG: payload item has unexpected keys {set(it.keys())}", EXIT_ERR)

    payload = {"success_criterion": d["judge"]["rubric"],
               "scale": pm["scale"], "items": items}
    atomic_write_json(os.path.join(sd, "_token_map.json"), token_map)
    atomic_write_json(args.out, payload)
    ledger_append(args.study, "judge-payload", ts=args.ts, items=len(items))
    print(f"\n  ✓ blind payload written: {args.out}  ({len(items)} items, "
          f"{sum(1 for v in token_map.values() if v['kind']=='gold')} gold, shuffled)")
    print("    the payload contains ONLY {item_id, input, output} — no arm, no hypothesis.")
    print(f"    1. dispatch the crucible-judge agent on {args.out}")
    print("    2. save its JSON verdicts to receipts.json")
    print(f"    3. crucible judge-apply {args.study} --receipts receipts.json\n")


def _kappa(pairs):
    """Cohen's kappa for binary agreement over (judge, gold) label pairs."""
    n = len(pairs)
    if n == 0:
        return None
    agree = sum(1 for a, b in pairs if a == b) / n
    pj1 = sum(1 for a, _ in pairs if a == 1) / n
    pg1 = sum(1 for _, b in pairs if b == 1) / n
    pe = pj1 * pg1 + (1 - pj1) * (1 - pg1)
    if pe == 1:
        return 1.0
    return (agree - pe) / (1 - pe)


def cmd_judge_apply(args):
    d = locked_definition(args.study)
    if not d:
        gate_refuse("no lock.", nxt=f"crucible lock {args.study}")
    sd = study_dir(args.study)
    token_map = read_json(os.path.join(sd, "_token_map.json"))
    if not token_map:
        die("no _token_map.json; run `crucible judge-payload` first", EXIT_USAGE)
    receipts = read_json(args.receipts)
    if isinstance(receipts, dict) and "verdicts" in receipts:
        receipts = receipts["verdicts"]
    if not isinstance(receipts, list):
        die("--receipts must be a JSON list of {item_id, verdict}", EXIT_USAGE)

    verdict_by_id = {}
    for r in receipts:
        iid, v = r.get("item_id"), r.get("verdict")
        if iid not in token_map:
            die(f"receipt references unknown item_id {iid}", EXIT_USAGE)
        if v not in VERDICT_SCORE:
            die(f"bad verdict '{v}' (want pass|partial|fail) for {iid}", EXIT_USAGE)
        verdict_by_id[iid] = v
    # validate-all-before-apply: every real item must be judged
    missing = [t for t, v in token_map.items()
               if v["kind"] == "real" and t not in verdict_by_id]
    if missing:
        die(f"{len(missing)} real items were not judged (e.g. {missing[0]}); "
            "no scores applied", EXIT_USAGE)

    scale = d["primary_metric"]["scale"]
    scores, gold_pairs = [], []
    for tok, meta in token_map.items():
        if tok not in verdict_by_id:
            continue
        raw = VERDICT_SCORE[verdict_by_id[tok]]
        val = (1.0 if raw >= 1.0 else 0.0) if scale == "binary" else raw
        if meta["kind"] == "real":
            scores.append({"sample_id": meta["sample_id"], "arm": meta["arm"],
                           "score": val})
        elif meta["kind"] == "gold" and meta.get("label") is not None:
            gold_pairs.append((1 if val >= 1.0 else 0, int(meta["label"])))

    floor = args.kappa_floor if args.kappa_floor is not None \
        else d.get("judge", {}).get("kappa_floor", 0.6)
    kappa = _kappa(gold_pairs)
    if kappa is None:
        status = "UNQUALIFIED-ADVISORY"
    elif kappa >= floor:
        status = "QUALIFIED"
    else:
        status = "UNQUALIFIED-BLOCKED"
    card = {"status": status, "kappa": None if kappa is None else round(kappa, 3),
            "kappa_floor": floor, "n_gold": len(gold_pairs), "ts": now_iso(args.ts)}
    atomic_write_json(os.path.join(sd, "judge-card.json"), card)

    path = os.path.join(sd, "scores.jsonl")
    if os.path.exists(path):
        os.remove(path)
    for row in scores:
        append_jsonl(path, row)
    ledger_append(args.study, "judge-apply", ts=args.ts, status=status,
                  kappa=card["kappa"], n=len(scores))
    print(f"\n  ✓ judge applied — {len(scores)} scores")
    print(f"    judge card: {status}"
          + (f" (κ={card['kappa']} vs floor {floor}, n_gold={len(gold_pairs)})"
             if kappa is not None else " (no gold set — not qualified)"))
    if status == "UNQUALIFIED-BLOCKED":
        print("    ⚠ GATE 2 will REFUSE the conclusion: the judge disagrees with humans.")
    print(f"    → crucible analyze {args.study}\n")


def _load_scores(sd):
    by_arm = {}
    for row in read_jsonl(os.path.join(sd, "scores.jsonl")):
        by_arm.setdefault(row["arm"], []).append(row["score"])
    return by_arm


def cmd_analyze(args):
    d = locked_definition(args.study)
    if not d:
        gate_refuse("no lock.", nxt=f"crucible lock {args.study}")
    sd = study_dir(args.study)
    by_arm = _load_scores(sd)
    if not by_arm:
        die("no scores.jsonl; run extract or judge-apply first", EXIT_USAGE)

    # optional-stopping guard
    prior = ledger_count(args.study, "analyze")
    ledger_append(args.study, "analyze", ts=args.ts)
    optional_stopping = prior >= 1 and \
        d.get("analysis_plan", {}).get("alpha_spending") is None

    pm = d["primary_metric"]
    dr = d["decision_rule"]
    alpha = float(dr.get("alpha", 0.05))
    delta = float(dr.get("delta", 0.0))
    direction = pm.get("direction", "higher")
    base = baseline_arm(d)["name"]
    treat = treatment_arms(d)[0]["name"]
    a = by_arm.get(treat, [])
    b = by_arm.get(base, [])

    res = {"metric": pm["name"], "scale": pm["scale"], "baseline": base,
           "treatment": treat, "n_treatment": len(a), "n_baseline": len(b),
           "alpha": alpha, "delta": delta, "direction": direction,
           "optional_stopping": optional_stopping}

    if pm["scale"] == "binary":
        k1, n1 = int(round(sum(a))), len(a)
        k2, n2 = int(round(sum(b))), len(b)
        diff, lo, hi = newcombe_diff_ci(k1, n1, k2, n2, alpha)
        z, p = two_proportion_z(k1, n1, k2, n2)
        res.update({"test": "two_proportion", "rate_treatment": k1 / n1 if n1 else 0,
                    "rate_baseline": k2 / n2 if n2 else 0, "effect": diff,
                    "ci": [lo, hi], "p": p})
    else:
        mt, _ = mean_sd(a)
        mb, _ = mean_sd(b)
        seed = d.get("sample_plan", {}).get("seed", 0)
        diff, lo, hi = bootstrap_diff_ci(a, b, alpha, seed=seed)
        p = permutation_p(a, b, seed=seed)
        res.update({"test": "bootstrap_diff", "mean_treatment": mt,
                    "mean_baseline": mb, "effect": diff, "ci": [lo, hi], "p": p})

    # decision (oriented by direction)
    lo, hi = res["ci"]
    oriented_lo = lo if direction != "lower" else -hi
    kind = dr.get("kind")
    if kind == "noninferiority":
        significant = oriented_lo > -delta
    else:  # superiority / threshold → effect beyond zero in the hypothesized direction
        significant = oriented_lo > 0
    res["significant"] = bool(significant) and not optional_stopping
    res["meets_delta"] = bool(abs(res["effect"]) >= delta)

    # spec-diff vs the pre-registered analysis plan
    planned_test = d.get("analysis_plan", {}).get("test")
    res["spec_deviation"] = (planned_test is not None and planned_test != res["test"])

    atomic_write_json(os.path.join(sd, "analysis.json"), res)
    arrow = {"higher": "↑", "lower": "↓", "neq": "≠"}.get(direction, "")
    print(f"\n  analysis — {pm['name']} ({res['test']})")
    print(f"    baseline  {base}:  {res.get('rate_baseline', res.get('mean_baseline')):.4f}")
    print(f"    treatment {treat}: {res.get('rate_treatment', res.get('mean_treatment')):.4f}  {arrow}")
    print(f"    effect: {res['effect']:+.4f}   95% CI [{res['ci'][0]:+.4f}, {res['ci'][1]:+.4f}]   p={res['p']:.4f}")
    if optional_stopping:
        print("    ⚠ optional stopping detected (analyze run >1×, no α-spending) — 'significant' withheld")
    print(f"    verdict: {'SIGNIFICANT' if res['significant'] else 'not significant'}"
          f" (decision={kind}, delta={delta})")
    print(f"    → crucible conclude {args.study}\n")


def cmd_conclude(args):
    d = locked_definition(args.study)
    if not d:
        gate_refuse("no lock.", nxt=f"crucible lock {args.study}")
    sd = study_dir(args.study)
    analysis = read_json(os.path.join(sd, "analysis.json"))
    if not analysis:
        die("no analysis.json; run `crucible analyze` first", EXIT_USAGE)

    # GATE 2 — blind judge qualification (judge metrics only)
    is_judge = d["primary_metric"]["extractor"]["kind"] == "judge"
    card = read_json(os.path.join(sd, "judge-card.json")) if is_judge else None
    if is_judge:
        if not card:
            gate_refuse("GATE 2 — judge metric but no judge card.",
                        nxt=f"crucible judge-apply {args.study} --receipts receipts.json")
        if card["status"] == "UNQUALIFIED-BLOCKED":
            gate_refuse(
                f"GATE 2 — the blind judge FAILED qualification "
                f"(κ={card['kappa']} < floor {card['kappa_floor']}). "
                "Its verdicts disagree with human labels; the conclusion is not trustworthy.",
                nxt="improve the rubric or the judge, re-run judge-apply")

    # effect-size + CI presence (no bare p)
    if "effect" not in analysis or "ci" not in analysis:
        die("refusing to conclude without an effect size and CI", EXIT_ERR)

    run = read_json(os.path.join(sd, "run.json")) or {}
    reasons = []
    if not run.get("confirmatory", False):
        reasons += run.get("reasons", ["run was not confirmatory"])
    if analysis.get("spec_deviation"):
        reasons.append(f"analysis deviated from the pre-registered plan "
                       f"({d.get('analysis_plan', {}).get('test')} → {analysis['test']})")
    if analysis.get("optional_stopping"):
        reasons.append("optional stopping (multiple analyses without α-spending)")
    if is_judge and card and card["status"] == "UNQUALIFIED-ADVISORY":
        reasons.append("judge ran without a gold set (unqualified — advisory)")
    status = "CONFIRMATORY" if not reasons else "EXPLORATORY"

    supported = analysis["significant"] and analysis["meets_delta"]
    if status == "EXPLORATORY":
        verdict = "INCONCLUSIVE (exploratory — generates a hypothesis to test, does not confirm one)"
    elif supported:
        verdict = "HYPOTHESIS SUPPORTED"
    elif analysis["significant"]:
        verdict = "EFFECT DETECTED but below the pre-registered delta (not practically decisive)"
    else:
        verdict = "HYPOTHESIS NOT SUPPORTED"

    lock = load_lock(args.study)
    report = _render_report(d, analysis, card, status, verdict, reasons, lock, run, args.ts)
    write_text(os.path.join(sd, "report.md"), report)
    receipt = {"study": args.study, "status": status, "verdict": verdict,
               "effect": analysis["effect"], "ci": analysis["ci"], "p": analysis["p"],
               "significant": analysis["significant"], "lock_hash": lock["hash"],
               "reasons": reasons, "ts": now_iso(args.ts)}
    atomic_write_json(os.path.join(sd, "receipts",
                      f"conclude-{now_iso(args.ts).replace(':', '')}.json"), receipt)
    ledger_append(args.study, "conclude", ts=args.ts, status=status, verdict=verdict)

    print(f"\n  ✓ concluded — {status}")
    print(f"    {verdict}")
    print(f"    effect {analysis['effect']:+.4f}  CI [{analysis['ci'][0]:+.4f}, "
          f"{analysis['ci'][1]:+.4f}]  p={analysis['p']:.4f}")
    if reasons:
        print(f"    exploratory because: {'; '.join(reasons)}")
    print(f"    report: {os.path.join(sd, 'report.md')}\n")


def _render_report(d, a, card, status, verdict, reasons, lock, run, ts):
    L = []
    L.append(f"# {d['title']}\n")
    L.append(f"**Verdict: {verdict}**  \n**Result class: {status}**\n")
    L.append(f"> Hypothesis: {d['hypothesis']}\n")
    L.append("## Pre-registration")
    L.append(f"- Lock hash: `{lock['hash']}`")
    L.append(f"- Locked: {lock['locked_ts']}")
    L.append(f"- Design: {d['design']} · decision rule: {d['decision_rule']['kind']} "
             f"· delta {d['decision_rule']['delta']} · α {d['decision_rule']['alpha']} "
             f"· power {d['decision_rule']['power']}\n")
    L.append("## Result")
    base_v = a.get("rate_baseline", a.get("mean_baseline"))
    treat_v = a.get("rate_treatment", a.get("mean_treatment"))
    L.append(f"- Baseline ({a['baseline']}): {base_v:.4f}  (n={a['n_baseline']})")
    L.append(f"- Treatment ({a['treatment']}): {treat_v:.4f}  (n={a['n_treatment']})")
    L.append(f"- **Effect: {a['effect']:+.4f}**, 95% CI [{a['ci'][0]:+.4f}, {a['ci'][1]:+.4f}], "
             f"p={a['p']:.4f} ({a['test']})")
    L.append(f"- Significant: {a['significant']} · meets delta: {a['meets_delta']}\n")
    if card:
        L.append("## Judge card (blind independent grader)")
        L.append(f"- Status: {card['status']}")
        L.append(f"- Cohen's κ vs human gold: {card['kappa']} (floor {card['kappa_floor']}, "
                 f"n_gold={card['n_gold']})\n")
    L.append("## Limitations")
    if reasons:
        for r in reasons:
            L.append(f"- {r}")
    else:
        L.append("- Pre-registered, powered, and (where judged) qualified. "
                 "Standard external-validity caveats apply — results hold for the tested samples and arms.")
    L.append("")
    L.append("## Reproducibility")
    L.append(f"- Seed: {run.get('seed')}")
    L.append(f"- Samples/arm: {run.get('n_per_arm')}")
    L.append(f"- Definition frozen in `study.lock` (hash above); re-run `crucible run` "
             f"to regenerate from scratch.\n")
    L.append(f"_Generated by crucible at {now_iso(ts)}._")
    return "\n".join(L)


def cmd_status(args):
    sd = study_dir(args.study)
    lock = load_lock(args.study)
    power = read_json(os.path.join(sd, "power.json"))
    run = read_json(os.path.join(sd, "run.json"))
    scores = os.path.exists(os.path.join(sd, "scores.jsonl"))
    card = read_json(os.path.join(sd, "judge-card.json"))
    analysis = read_json(os.path.join(sd, "analysis.json"))
    concluded = ledger_count(args.study, "conclude") > 0

    def mark(ok):
        return "✓" if ok else "○"

    print(f"\n  study: {args.study}")
    print(f"    {mark(lock)} GATE 0  locked" + (f"  [{lock['hash'][:12]}]" if lock else ""))
    if power:
        need, plan = power.get("required_n_per_arm"), power.get("planned_n_per_arm")
        ok = need is None or (plan and plan >= need)
        print(f"    {mark(True)} GATE 1  power  (need {need}/arm, planned {plan})"
              + ("" if ok else "  ⚠ underpowered"))
    else:
        print("    ○ GATE 1  power not computed")
    if run:
        print(f"    {mark(True)} run    n={run.get('n_per_arm')}/arm, "
              f"{'CONFIRMATORY' if run.get('confirmatory') else 'EXPLORATORY'}")
    else:
        print("    ○ run    not run")
    print(f"    {mark(scores)} scored")
    if card:
        print(f"    {mark(card['status'] != 'UNQUALIFIED-BLOCKED')} GATE 2  judge {card['status']}")
    if analysis:
        print(f"    {mark(True)} analyzed  effect {analysis['effect']:+.4f} "
              f"CI [{analysis['ci'][0]:+.4f},{analysis['ci'][1]:+.4f}] p={analysis['p']:.4f}")
    print(f"    {mark(concluded)} concluded")
    print()


def cmd_ledger(args):
    for r in read_jsonl(ledger_path(args.study)):
        print(json.dumps(r, ensure_ascii=False))


def cmd_studies(args):
    root = studies_root()
    if not os.path.isdir(root):
        return
    rows = []
    for sid in sorted(os.listdir(root)):
        sd = os.path.join(root, sid)
        if not os.path.exists(os.path.join(sd, "definition.json")):
            continue
        locked = os.path.exists(os.path.join(sd, "study.lock"))
        concluded = ledger_count(sid, "conclude") > 0
        analyzed = os.path.exists(os.path.join(sd, "analysis.json"))
        ready = locked and analyzed and not concluded
        if getattr(args, "ready", False) and not ready:
            continue
        if getattr(args, "open_only", False) and concluded:
            continue
        state = ("concluded" if concluded else "ready to conclude" if ready
                 else "locked, in progress" if locked else "draft (unlocked)")
        rows.append((sid, state))
    if not rows:
        return
    label = "crucible: studies ready to conclude" if getattr(args, "ready", False) \
        else "crucible studies"
    print(f"  {label}:")
    for sid, state in rows:
        print(f"    · {sid} — {state}")


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def build_parser():
    p = argparse.ArgumentParser(prog="crucible",
                                description="Hard gates for the scientific method.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, needs_study=True, ts=True):
        sp = sub.add_parser(name)
        if needs_study:
            sp.add_argument("study")
        if ts:
            sp.add_argument("--ts", default=None, help="ISO timestamp override (for replay)")
        sp.set_defaults(func=fn)
        return sp

    sp = add("new", cmd_new)
    sp.add_argument("--title", default=None)
    add("frame", cmd_frame, ts=False)
    add("lock", cmd_lock)
    add("power", cmd_power)
    sp = add("run", cmd_run)
    sp.add_argument("--exploratory", action="store_true",
                    help="waive the sample-size gate; result is stamped EXPLORATORY")
    sp.add_argument("--timeout", type=int, default=120)
    add("extract", cmd_extract)
    sp = add("judge-payload", cmd_judge_payload)
    sp.add_argument("--out", required=True)
    sp = add("judge-apply", cmd_judge_apply)
    sp.add_argument("--receipts", required=True)
    sp.add_argument("--kappa-floor", type=float, default=None)
    add("analyze", cmd_analyze)
    add("conclude", cmd_conclude)
    add("status", cmd_status, ts=False)
    add("ledger", cmd_ledger, ts=False)
    sp = add("studies", cmd_studies, needs_study=False, ts=False)
    sp.add_argument("--open-only", action="store_true")
    sp.add_argument("--ready", action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
