#!/usr/bin/env python3
"""crucible — the deterministic core.

Doctrine (inherited from effort.py / engram.py): this core is the single source of
truth. The LLM never computes a pass rate, a p-value, a required n, or a gate
decision — it shells out to these verbs, and each verb refuses out of order. That
refusal, in Python, is what makes the three hard gates hold on ANY harness.

Gates:
  0  pre-registration lock   — self-authenticating study.lock; `run` refuses until
                               a matching lock exists; the design is immutable
  1  computed sample-size    — `run` RE-DERIVES required n from the locked
                               definition (never trusts a loose power.json)
  2  blind independent judge — `conclude` reads the judge verdict from the
                               tamper-evident ledger; a BLOCKED judge stops it

Integrity model (honest): the ledger is a hash chain and study.lock self-verifies,
so accidental or lazy gate-skipping is prevented and any single-file tampering of
the audit trail is DETECTED at `conclude`. Like any local tool with no secret, a
determined user who rewrites the entire chain consistently is out of scope — but
that is equivalent to just running the study honestly. crucible certifies that the
PROCESS was not short-cut and is tamper-evident; it does not certify that raw
outputs weren't fabricated (that is the experimenter's integrity, as in any lab).

Stdlib only. See docs/01-architecture.md for the full contract.
"""

import argparse
import hashlib
import json
import math
import os
import random
import re
import shlex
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
ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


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


def _num(x):
    """Normalize a float for stable hashing/serialization (kills -0.0, rounds)."""
    return round(float(x), 6) + 0.0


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


def write_scores(sd, scores):
    """Atomic full rewrite of scores.jsonl (never remove-then-append)."""
    path = os.path.join(sd, "scores.jsonl")
    _require_within_root(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for row in scores:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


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


def benjamini_hochberg(pvals):
    """Return BH-adjusted p-values (q-values) preserving input order."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    q = [0.0] * m
    prev = 1.0
    for rank, i in enumerate(reversed(order)):
        k = m - rank
        prev = min(prev, pvals[i] * m / k)
        q[i] = prev
    return q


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

# analysis_plan.test values considered compatible with each metric scale — a
# pre-registered test in the compatible set does NOT trigger a spec deviation
# (the core runs the scale-appropriate independent test; the field is advisory).
COMPATIBLE_TESTS = {
    "binary": {"two_proportion", "paired_diff", "mcnemar", "", None},
    "continuous": {"bootstrap_diff", "paired_diff", "welch_t", "paired_t", "", None},
}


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
    if roles.count("baseline") != 1:
        return "exactly one arm must have role 'baseline'"
    for a in d["arms"]:
        if "name" not in a or "command" not in a:
            return "each arm needs a 'name' and a 'command'"
    pm = d.get("primary_metric", {})
    if pm.get("extractor", {}).get("kind") not in ("oracle", "judge"):
        return "primary_metric.extractor.kind must be 'oracle' or 'judge'"
    if pm.get("scale") not in ("binary", "continuous"):
        return "primary_metric.scale must be 'binary' or 'continuous'"
    if pm.get("direction") not in ("higher", "lower", "neq"):
        return "primary_metric.direction must be 'higher', 'lower', or 'neq'"
    dr = d.get("decision_rule", {})
    if dr.get("kind") not in ("superiority", "noninferiority", "threshold"):
        return "decision_rule.kind must be superiority|noninferiority|threshold"
    return None


def load_lock(study_id):
    """Load and SELF-AUTHENTICATE the lock: the stored hash must match the stored
    definition, so editing the frozen pre-registration in place is detected."""
    lock = read_json(os.path.join(study_dir(study_id), "study.lock"))
    if lock is None:
        return None
    if "definition" not in lock or "hash" not in lock:
        gate_refuse("study.lock is corrupt (missing hash/definition).")
    if sha256_hex(canonical_json(lock["definition"])) != lock["hash"]:
        gate_refuse(
            "study.lock integrity check FAILED — the frozen pre-registration was "
            "altered after locking (its hash no longer matches its definition). "
            "This pre-registration is void and the study cannot be trusted.",
            nxt="start a fresh study: crucible new <id>-v2")
    return lock


def locked_definition(study_id):
    lock = load_lock(study_id)
    return lock["definition"] if lock else None


def ledger_path(study_id):
    return os.path.join(study_dir(study_id), "ledger.jsonl")


def _entry_hash(rec):
    return sha256_hex(canonical_json(rec))


def ledger_append(study_id, event, ts=None, **kw):
    """Append a hash-chained ledger entry: each record carries `prev` = hash of the
    prior record, so deleting/editing any single entry breaks the chain."""
    path = ledger_path(study_id)
    prior = read_jsonl(path)
    prev_hash = _entry_hash(prior[-1]) if prior else ""
    rec = {"event": event, "ts": now_iso(ts)}
    rec.update(kw)
    rec["prev"] = prev_hash
    append_jsonl(path, rec)
    return rec


def verify_ledger(study_id):
    prev_hash = ""
    for r in read_jsonl(ledger_path(study_id)):
        if r.get("prev", "") != prev_hash:
            return False
        prev_hash = _entry_hash(r)
    return True


def ledger_events(study_id, event):
    return [r for r in read_jsonl(ledger_path(study_id)) if r.get("event") == event]


def latest_event(study_id, event):
    evs = ledger_events(study_id, event)
    return evs[-1] if evs else None


def ledger_count(study_id, event):
    return len(ledger_events(study_id, event))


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
        if not ID_RE.match(str(r["id"])):
            die(f"invalid sample id {r['id']!r}: ids must match [A-Za-z0-9._-] "
                "(no spaces, slashes, or shell metacharacters)", EXIT_USAGE)
        if "input" not in r:
            r["input"] = ""
    return rows


def compute_required_n(d):
    """Re-derive the required n/arm straight from a (locked) definition. This is
    the authoritative Gate-1 input — power.json is only a display cache."""
    dr = d.get("decision_rule", {})
    sp = d.get("sample_plan", {})
    scale = d.get("primary_metric", {}).get("scale")
    delta = float(dr.get("delta", 0.0))
    alpha = float(dr.get("alpha", 0.05))
    power = float(dr.get("power", 0.80))
    if delta <= 0:
        return None
    if scale == "binary":
        p1 = sp.get("baseline_rate")
        if p1 is None:
            return None
        direction = d["primary_metric"].get("direction", "higher")
        p2 = p1 + delta if direction != "lower" else p1 - delta
        p2 = min(0.999, max(0.001, p2))
        n = power_n_proportions(p1, p2, alpha, power)
    elif scale == "continuous":
        sd_ = sp.get("baseline_sd")
        if sd_ is None:
            return None
        n = power_n_means(delta / float(sd_), alpha, power)
    else:
        return None
    return None if n == math.inf else int(n)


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
            {"name": "A_control", "role": "baseline", "command": "cat {input_file}"},
            {"name": "B_treatment", "role": "treatment", "command": "cat {input_file}"},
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
        "analysis_plan": {"test": "two_proportion", "corrections": "none"},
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
    print(f"    edit    {os.path.join(sd, 'cases.jsonl')}   (one JSON object/line: id, input, gold?)")
    print(f"    then    crucible frame {sid}   (lint)  →  crucible lock {sid}\n")


def cmd_frame(args):
    d = load_definition(args.study)
    err = validate_definition(d)
    issues = []
    if err:
        issues.append(("STRUCTURE", err))
    for field, hint in [("hypothesis", "hypothesis"), ("title", "title")]:
        val = d.get(field, "")
        if isinstance(val, str) and val.strip().upper().startswith("TODO"):
            issues.append(("PLACEHOLDER", f"{hint} still says TODO"))
    if str(d.get("sample_plan", {}).get("effect_justification", "")).strip().upper().startswith("TODO"):
        issues.append(("PLACEHOLDER", "sample_plan.effect_justification still says TODO"))
    if d.get("primary_metric", {}).get("extractor", {}).get("kind") == "judge":
        if str(d.get("judge", {}).get("rubric", "")).strip().upper().startswith("TODO"):
            issues.append(("PLACEHOLDER", "judge.rubric still says TODO"))
        if not d.get("judge", {}).get("gold_set"):
            issues.append(("ADVISORY", "no judge gold_set — the judge will run UNQUALIFIED (advisory stamp, not blocked)"))
    if d.get("primary_metric", {}).get("scale") == "binary" and \
            d.get("sample_plan", {}).get("baseline_rate") is None:
        issues.append(("ADVISORY", "sample_plan.baseline_rate is null — needed to compute required n"))
    if d.get("primary_metric", {}).get("scale") == "continuous" and \
            d.get("sample_plan", {}).get("baseline_sd") is None:
        issues.append(("ADVISORY", "sample_plan.baseline_sd is null — needed to compute required n"))
    if isinstance(d.get("arms"), list) and len(d["arms"]) > 2:
        issues.append(("ADVISORY", f"{len(d['arms'])} arms — v1 gates on baseline vs the first "
                       "treatment; extra arms get a secondary (BH-corrected) comparison only"))
    print(f"\n  frame lint — {args.study}")
    if not issues:
        print("    ✓ no issues. Ready to lock.\n    → crucible lock", args.study, "\n")
        return
    for kind, msg in issues:
        print(f"    {'✗' if kind == 'STRUCTURE' else '•'} [{kind}] {msg}")
    if any(k == "STRUCTURE" for k, _ in issues):
        print("\n    fix STRUCTURE issues before locking.\n")
        sys.exit(EXIT_USAGE)
    print("\n    advisories only — you may lock.\n    → crucible lock", args.study, "\n")


def cmd_lock(args):
    d = load_definition(args.study)
    err = validate_definition(d)
    if err:
        die(f"cannot lock an invalid definition: {err}", EXIT_USAGE)
    h = sha256_hex(canonical_json(d))
    prior_locks = ledger_events(args.study, "lock")
    if prior_locks:
        if not verify_ledger(args.study):
            gate_refuse("ledger integrity check failed — the audit trail was tampered with.")
        if prior_locks[-1]["hash"] == h:
            print(f"\n  ✓ already locked (hash {h[:12]}). Immutable.\n")
            return
        gate_refuse(
            f"study '{args.study}' is already pre-registered with a DIFFERENT design "
            f"(recorded in the ledger, hash {prior_locks[-1]['hash'][:12]}; current "
            f"{h[:12]}). A pre-registration is immutable — deleting study.lock does not "
            "undo it. Changing the design means a NEW study_id.",
            nxt=f"crucible new {args.study}-v2   (and copy over what you want to keep)")
    lock = {"hash": h, "locked_ts": now_iso(args.ts), "definition": d}
    atomic_write_json(os.path.join(study_dir(args.study), "study.lock"), lock)
    ledger_append(args.study, "lock", ts=args.ts, hash=h)
    print(f"\n  ✓ GATE 0 armed — pre-registration LOCKED")
    print(f"    hash {h[:12]} · {now_iso(args.ts)}")
    print(f"    the definition is now immutable; data collection is unblocked.")
    print(f"    → crucible power {args.study}\n")


def cmd_power(args):
    d = locked_definition(args.study) or load_definition(args.study)
    if "primary_metric" not in d or "decision_rule" not in d or "sample_plan" not in d:
        die("definition is incomplete (need primary_metric, decision_rule, sample_plan). "
            "Run `crucible frame` to see what's missing.", EXIT_USAGE)
    pm = d["primary_metric"]
    scale = pm.get("scale")
    if scale not in ("binary", "continuous"):
        die("primary_metric.scale must be 'binary' or 'continuous'", EXIT_USAGE)
    dr = d["decision_rule"]
    sp = d["sample_plan"]
    delta = float(dr.get("delta", 0.0))
    alpha = float(dr.get("alpha", 0.05))
    power = float(dr.get("power", 0.80))
    planned = int(sp.get("planned_n_per_arm", 0))
    if delta <= 0:
        die("decision_rule.delta must be > 0 to compute power", EXIT_USAGE)
    result = {"scale": scale, "alpha": alpha, "power": power, "delta": delta,
              "planned_n_per_arm": planned}

    if scale == "binary":
        p1 = sp.get("baseline_rate")
        if p1 is None:
            die("sample_plan.baseline_rate required to compute n for a binary metric", EXIT_USAGE)
        direction = pm.get("direction", "higher")
        p2 = min(0.999, max(0.001, p1 + delta if direction != "lower" else p1 - delta))
        need = power_n_proportions(p1, p2, alpha, power)
        mde = mde_proportions(planned, p1, alpha, power) if planned else None
        result.update({"baseline_rate": p1, "target_rate": p2})
    else:
        sd_ = sp.get("baseline_sd")
        if sd_ is None:
            die("sample_plan.baseline_sd required to compute n for a continuous metric", EXIT_USAGE)
        dcohen = delta / float(sd_)
        need = power_n_means(dcohen, alpha, power)
        mde = mde_means(planned, alpha, power) * float(sd_) if planned else None
        result.update({"baseline_sd": sd_, "cohen_d": round(dcohen, 4)})

    result["required_n_per_arm"] = None if need == math.inf else int(need)
    result["mde"] = None if mde is None else round(mde, 4)
    atomic_write_json(os.path.join(study_dir(args.study), "power.json"), result)

    print(f"\n  GATE 1 — power / sample size ({scale})")
    print(f"    target effect (delta): {delta}   α={alpha}   power={power}")
    print(f"    required n / arm:      {result['required_n_per_arm']}")
    print(f"    planned  n / arm:      {planned}")
    if result["mde"] is not None:
        print(f"    min detectable effect at planned n: {result['mde']}"
              + ("   ⚠ larger than your delta — underpowered" if result["mde"] > delta else ""))
    if result["required_n_per_arm"] and planned < result["required_n_per_arm"]:
        print(f"\n    ⚠ planned n is BELOW required n. `run` will refuse a CONFIRMATORY result.")
        print(f"      add samples, or accept EXPLORATORY: crucible run {args.study} --exploratory")
    else:
        print(f"\n    ✓ planned n meets the requirement.")
    print(f"    → crucible run {args.study}\n")


def _run_one(command, cwd, input_text, input_file, timeout):
    cmd = command.replace("{input_file}", shlex.quote(input_file)) \
                 .replace("{sample_id}", shlex.quote(os.path.basename(input_file)))
    try:
        proc = subprocess.run(cmd, shell=True, cwd=cwd, input=input_text,
                              capture_output=True, text=True, timeout=timeout)
        return proc.stdout, proc.returncode
    except subprocess.TimeoutExpired:
        return "", -1


def cmd_run(args):
    lock = load_lock(args.study)          # self-authenticates
    if not lock:
        gate_refuse("GATE 0 — no pre-registration lock. Data collection is blocked.",
                    nxt=f"crucible lock {args.study}")
    d = lock["definition"]
    cur = load_definition(args.study)
    if sha256_hex(canonical_json(cur)) != lock["hash"]:
        sys.stderr.write("  ⚠ definition.json diverges from the lock; the LOCKED definition is authoritative.\n")

    samples = load_samples(args.study, d)
    n_have = len(samples)
    need = compute_required_n(d)          # Gate 1: RE-DERIVED from the locked def
    confirmatory, reasons = True, []
    if need is None:
        confirmatory = False
        reasons.append("not powered (missing baseline_rate/baseline_sd or delta) — "
                       "run `crucible power` inputs for a confirmatory result")
    elif n_have < need:
        if not args.exploratory:
            gate_refuse(
                f"GATE 1 — underpowered: {n_have} samples/arm but {need} are required "
                f"for delta={d['decision_rule'].get('delta')} at "
                f"power={d['decision_rule'].get('power')}.",
                nxt=f"add samples to cases.jsonl, OR: crucible run {args.study} --exploratory")
        confirmatory = False
        reasons.append(f"explicit --exploratory waiver (n={n_have} < required {need})")

    sd = study_dir(args.study)
    seed = d.get("sample_plan", {}).get("seed", 0)
    order = list(range(len(samples)))
    random.Random(seed).shuffle(order)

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
                                  in_path, args.timeout)
            write_text(out_path, stdout)
            ran += 1
    ledger_append(args.study, "run", ts=args.ts, n_per_arm=n_have,
                  required_n=need, confirmatory=confirmatory, reasons=reasons,
                  ran=ran, resumed=done)
    atomic_write_json(os.path.join(sd, "run.json"),
                      {"n_per_arm": n_have, "required_n": need,
                       "confirmatory": confirmatory, "reasons": reasons, "seed": seed})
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
    if oracle.get("kind") not in ("exact", "contains", "regex"):
        die(f"oracle.kind must be exact|contains|regex (got {oracle.get('kind')!r})", EXIT_USAGE)
    if oracle["kind"] == "regex" and "pattern" not in oracle:
        die("regex oracle requires a 'pattern' field", EXIT_USAGE)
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
    write_scores(sd, scores)
    ledger_append(args.study, "extract", ts=args.ts, n=len(scores),
                  oracle=oracle.get("kind"))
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
    n_gold = sum(1 for v in token_map.values() if v["kind"] == "gold")
    print(f"\n  ✓ blind payload written: {args.out}  ({len(items)} items, {n_gold} gold, shuffled)")
    print("    the payload contains ONLY {item_id, input, output} — no arm, no hypothesis.")
    print(f"    1. dispatch the crucible-judge agent on {args.out}")
    print("    2. save its JSON verdicts to receipts.json")
    print(f"    3. crucible judge-apply {args.study} --receipts receipts.json\n")


def _kappa(pairs):
    """Cohen's kappa for binary agreement (math convention; None only if empty).
    Single-class-GOLD guarding for qualification lives in cmd_judge_apply."""
    n = len(pairs)
    if n == 0:
        return None
    agree = sum(1 for a, b in pairs if a == b) / n
    pj1 = sum(1 for a, _ in pairs if a == 1) / n
    pg1 = sum(1 for _, b in pairs if b == 1) / n
    pe = pj1 * pg1 + (1 - pj1) * (1 - pg1)
    return 1.0 if pe == 1 else (agree - pe) / (1 - pe)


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
            scores.append({"sample_id": meta["sample_id"], "arm": meta["arm"], "score": val})
        elif meta["kind"] == "gold" and meta.get("label") is not None:
            gold_pairs.append((1 if val >= 1.0 else 0, int(meta["label"])))

    floor = args.kappa_floor if args.kappa_floor is not None \
        else d.get("judge", {}).get("kappa_floor", 0.6)
    kappa = _kappa(gold_pairs)
    # A single-class gold set can't measure discrimination, so it must never
    # QUALIFY (this closes the "all-pass judge on all-pass gold → κ=1.0" hole);
    # a 2-class gold with a constant judge correctly yields κ≈0 → BLOCKED.
    single_class_gold = len({b for _, b in gold_pairs}) < 2
    if kappa is None or single_class_gold:
        status = "UNQUALIFIED-ADVISORY"
    elif kappa >= floor:
        status = "QUALIFIED"
    else:
        status = "UNQUALIFIED-BLOCKED"
    card = {"status": status, "kappa": None if kappa is None else _num(kappa),
            "kappa_floor": floor, "n_gold": len(gold_pairs), "ts": now_iso(args.ts)}
    atomic_write_json(os.path.join(sd, "judge-card.json"), card)
    write_scores(sd, scores)
    ledger_append(args.study, "judge-apply", ts=args.ts, status=status,
                  kappa=card["kappa"], n_gold=len(gold_pairs), n=len(scores))
    print(f"\n  ✓ judge applied — {len(scores)} scores")
    print(f"    judge card: {status}"
          + (f" (κ={card['kappa']} vs floor {floor}, n_gold={len(gold_pairs)})"
             if kappa is not None else " (no usable gold set — not qualified)"))
    if status == "UNQUALIFIED-BLOCKED":
        print("    ⚠ GATE 2 will REFUSE the conclusion: the judge disagrees with humans.")
    print(f"    → crucible analyze {args.study}\n")


def _load_scores(sd):
    by_arm = {}
    for row in read_jsonl(os.path.join(sd, "scores.jsonl")):
        by_arm.setdefault(row["arm"], []).append(row["score"])
    return by_arm


def _compare(a, b, scale, alpha, seed):
    """Baseline b vs treatment a → (effect, [lo, hi], p, test)."""
    if scale == "binary":
        k1, n1 = int(round(sum(a))), len(a)
        k2, n2 = int(round(sum(b))), len(b)
        diff, lo, hi = newcombe_diff_ci(k1, n1, k2, n2, alpha)
        _, p = two_proportion_z(k1, n1, k2, n2)
        return (diff, [lo, hi], p, "two_proportion")
    diff, lo, hi = bootstrap_diff_ci(a, b, alpha, seed=seed)
    p = permutation_p(a, b, seed=seed)
    return (diff, [lo, hi], p, "bootstrap_diff")


def _significant(effect, ci, direction, kind, delta):
    lo, hi = ci
    if direction == "neq":
        return lo > 0 or hi < 0
    oriented_lo = lo if direction != "lower" else -hi
    if kind == "noninferiority":
        return oriented_lo > -delta
    return oriented_lo > 0        # superiority / threshold


def cmd_analyze(args):
    d = locked_definition(args.study)
    if not d:
        gate_refuse("no lock.", nxt=f"crucible lock {args.study}")
    sd = study_dir(args.study)
    by_arm = _load_scores(sd)
    if not by_arm:
        die("no scores.jsonl; run extract or judge-apply first", EXIT_USAGE)

    prior = ledger_count(args.study, "analyze")
    optional_stopping = prior >= 1 and \
        d.get("analysis_plan", {}).get("alpha_spending") is None

    pm = d["primary_metric"]
    dr = d["decision_rule"]
    scale = pm["scale"]
    alpha = float(dr.get("alpha", 0.05))
    delta = float(dr.get("delta", 0.0))
    direction = pm.get("direction", "higher")
    kind = dr.get("kind")
    seed = d.get("sample_plan", {}).get("seed", 0)
    base = baseline_arm(d)["name"]
    treats = [a["name"] for a in treatment_arms(d)]
    primary = treats[0]

    def arm_value(name):
        xs = by_arm.get(name, [])
        return (sum(xs) / len(xs)) if xs else 0.0

    a_scores = by_arm.get(primary, [])
    b_scores = by_arm.get(base, [])
    effect, ci, p, test = _compare(a_scores, b_scores, scale, alpha, seed)
    significant = _significant(effect, ci, direction, kind, delta) and not optional_stopping

    # secondary treatment arms — never silently dropped; BH-corrected family
    secondary = []
    if len(treats) > 1:
        fam_p = [p]
        for t in treats[1:]:
            e2, ci2, p2, _ = _compare(by_arm.get(t, []), b_scores, scale, alpha, seed)
            secondary.append({"arm": t, "effect": _num(e2),
                              "ci": [_num(ci2[0]), _num(ci2[1])], "p": _num(p2)})
            fam_p.append(p2)
        q = benjamini_hochberg(fam_p)
        for i, s in enumerate(secondary):
            s["q_bh"] = _num(q[i + 1])

    planned_test = d.get("analysis_plan", {}).get("test")
    spec_deviation = planned_test not in COMPATIBLE_TESTS.get(scale, set())

    res = {
        "metric": pm["name"], "scale": scale, "kind": kind, "direction": direction,
        "alpha": alpha, "delta": delta, "baseline": base, "treatment": primary,
        "n_baseline": len(b_scores), "n_treatment": len(a_scores),
        "baseline_value": _num(arm_value(base)), "treatment_value": _num(arm_value(primary)),
        "effect": _num(effect), "ci": [_num(ci[0]), _num(ci[1])], "p": _num(p),
        "test": test, "significant": bool(significant),
        "meets_delta": bool(abs(effect) >= delta),
        "optional_stopping": optional_stopping, "spec_deviation": bool(spec_deviation),
        "secondary": secondary,
        "grim": {"baseline_ok": grim_consistent(arm_value(base), len(b_scores) or 1, 6),
                 "treatment_ok": grim_consistent(arm_value(primary), len(a_scores) or 1, 6)},
        "statcheck": "n/a — the core computes all statistics; no reported triple to recheck",
    }
    if secondary:
        res["family_p"] = "benjamini-hochberg applied across treatment arms (see secondary[].q_bh)"

    atomic_write_json(os.path.join(sd, "analysis.json"), res)
    ledger_append(args.study, "analyze", ts=args.ts, test=test,
                  effect=res["effect"], ci=res["ci"], p=res["p"],
                  significant=res["significant"], meets_delta=res["meets_delta"],
                  optional_stopping=optional_stopping, spec_deviation=bool(spec_deviation),
                  baseline_value=res["baseline_value"], treatment_value=res["treatment_value"],
                  n_baseline=len(b_scores), n_treatment=len(a_scores),
                  baseline=base, treatment=primary)

    arrow = {"higher": "↑", "lower": "↓", "neq": "≠"}.get(direction, "")
    print(f"\n  analysis — {pm['name']} ({test})")
    print(f"    baseline  {base}:  {res['baseline_value']:.4f}")
    print(f"    treatment {primary}: {res['treatment_value']:.4f}  {arrow}")
    print(f"    effect: {res['effect']:+.4f}   95% CI [{res['ci'][0]:+.4f}, {res['ci'][1]:+.4f}]   p={res['p']:.4f}")
    for s in secondary:
        print(f"    +arm {s['arm']}: effect {s['effect']:+.4f} CI [{s['ci'][0]:+.4f},{s['ci'][1]:+.4f}] q(BH)={s['q_bh']:.4f}")
    if optional_stopping:
        print("    ⚠ optional stopping detected (analyze run >1×, no α-spending) — 'significant' withheld")
    print(f"    verdict: {'SIGNIFICANT' if res['significant'] else 'not significant'}"
          f" (decision={kind}, delta={delta})")
    print(f"    → crucible conclude {args.study}\n")


def cmd_conclude(args):
    lock = load_lock(args.study)          # self-authenticates the frozen def
    if not lock:
        gate_refuse("no lock.", nxt=f"crucible lock {args.study}")
    sd = study_dir(args.study)
    d = lock["definition"]

    # integrity: the audit trail must be intact and the lock must match its ledger entry
    if not verify_ledger(args.study):
        gate_refuse("ledger integrity check FAILED — the tamper-evident audit trail was "
                    "altered (an entry was edited, deleted, or reordered). The study is void.")
    lock_events = ledger_events(args.study, "lock")
    if not lock_events or lock_events[-1]["hash"] != lock["hash"]:
        gate_refuse("the lock does not match the ledger's pre-registration record.")

    run_ev = latest_event(args.study, "run")
    ana = latest_event(args.study, "analyze")
    if not run_ev:
        gate_refuse("no run recorded — you can't conclude a study you didn't run.",
                    nxt=f"crucible run {args.study}")
    if not ana:
        gate_refuse("no analysis recorded.", nxt=f"crucible analyze {args.study}")

    # GATE 2 — judge qualification, read from the tamper-evident ledger (not judge-card.json)
    is_judge = d["primary_metric"]["extractor"]["kind"] == "judge"
    japply = latest_event(args.study, "judge-apply") if is_judge else None
    if is_judge:
        if not japply:
            gate_refuse("GATE 2 — judge metric but no judge verdict recorded.",
                        nxt=f"crucible judge-apply {args.study} --receipts receipts.json")
        if japply["status"] == "UNQUALIFIED-BLOCKED":
            gate_refuse(
                f"GATE 2 — the blind judge FAILED qualification (κ={japply.get('kappa')} < "
                f"floor). Its verdicts disagree with human labels; the conclusion is not trustworthy.",
                nxt="improve the rubric or the judge, then re-run judge-apply")

    if "effect" not in ana or "ci" not in ana:
        gate_refuse("refusing to conclude without an effect size and CI.")

    dr = d["decision_rule"]
    delta = float(dr.get("delta", 0.0))
    kind = dr.get("kind")
    significant = ana["significant"]
    meets_delta = ana["meets_delta"]

    reasons = []
    if not run_ev.get("confirmatory", False):
        reasons += run_ev.get("reasons", ["run was not confirmatory"])
    if ana.get("spec_deviation"):
        reasons.append(f"analysis deviated from the pre-registered plan "
                       f"({d.get('analysis_plan', {}).get('test')} is not valid for a "
                       f"{d['primary_metric']['scale']} metric)")
    if ana.get("optional_stopping"):
        reasons.append("optional stopping (multiple analyses without α-spending)")
    if is_judge and japply and japply["status"] == "UNQUALIFIED-ADVISORY":
        reasons.append("judge ran without a usable gold set (unqualified — advisory)")
    status = "CONFIRMATORY" if not reasons else "EXPLORATORY"

    if status == "EXPLORATORY":
        verdict = "INCONCLUSIVE (exploratory — generates a hypothesis to test, does not confirm one)"
    elif kind == "noninferiority":
        verdict = ("NON-INFERIORITY ESTABLISHED (treatment is not meaningfully worse than baseline)"
                   if significant else "NON-INFERIORITY NOT ESTABLISHED")
    elif significant and meets_delta:
        verdict = "HYPOTHESIS SUPPORTED"
    elif significant:
        verdict = "EFFECT DETECTED but below the pre-registered delta (not practically decisive)"
    else:
        verdict = "HYPOTHESIS NOT SUPPORTED"

    report = _render_report(d, ana, japply, status, verdict, reasons, lock, run_ev, args.ts)
    write_text(os.path.join(sd, "report.md"), report)
    receipt = {"study": args.study, "status": status, "verdict": verdict,
               "effect": ana["effect"], "ci": ana["ci"], "p": ana["p"],
               "significant": significant, "lock_hash": lock["hash"],
               "reasons": reasons, "ts": now_iso(args.ts)}
    atomic_write_json(os.path.join(sd, "receipts",
                      f"conclude-{now_iso(args.ts).replace(':', '')}.json"), receipt)
    ledger_append(args.study, "conclude", ts=args.ts, status=status, verdict=verdict)

    print(f"\n  ✓ concluded — {status}")
    print(f"    {verdict}")
    print(f"    effect {ana['effect']:+.4f}  CI [{ana['ci'][0]:+.4f}, {ana['ci'][1]:+.4f}]  p={ana['p']:.4f}")
    if reasons:
        print(f"    exploratory because: {'; '.join(reasons)}")
    print(f"    report: {os.path.join(sd, 'report.md')}\n")


def _render_report(d, a, japply, status, verdict, reasons, lock, run_ev, ts):
    L = [f"# {d['title']}\n",
         f"**Verdict: {verdict}**  \n**Result class: {status}**\n",
         f"> Hypothesis: {d['hypothesis']}\n",
         "## Pre-registration",
         f"- Lock hash: `{lock['hash']}`",
         f"- Locked: {lock['locked_ts']}",
         f"- Design: {d['design']} · decision rule: {d['decision_rule']['kind']} "
         f"· delta {d['decision_rule']['delta']} · α {d['decision_rule']['alpha']} "
         f"· power {d['decision_rule']['power']}\n",
         "## Result",
         f"- Baseline ({a['baseline']}): {a['baseline_value']:.4f}  (n={a['n_baseline']})",
         f"- Treatment ({a['treatment']}): {a['treatment_value']:.4f}  (n={a['n_treatment']})",
         f"- **Effect: {a['effect']:+.4f}**, 95% CI [{a['ci'][0]:+.4f}, {a['ci'][1]:+.4f}], "
         f"p={a['p']:.4f} ({a['test']})",
         f"- Significant: {a['significant']} · meets delta: {a['meets_delta']}\n"]
    if japply:
        L += ["## Judge card (blind independent grader)",
              f"- Status: {japply['status']}",
              f"- Cohen's κ vs human gold: {japply.get('kappa')} (n_gold={japply.get('n_gold')})\n"]
    L.append("## Limitations")
    if reasons:
        L += [f"- {r}" for r in reasons]
    else:
        L.append("- Pre-registered, powered, and (where judged) qualified. Standard "
                 "external-validity caveats apply — results hold for the tested samples and arms.")
    L += ["", "## Reproducibility",
          f"- Seed: {run_ev.get('seed', d.get('sample_plan', {}).get('seed'))}",
          f"- Samples/arm: {run_ev.get('n_per_arm')}  (required: {run_ev.get('required_n')})",
          f"- Definition frozen in `study.lock` (hash above); ledger is hash-chained.",
          "- Re-run `crucible run` to regenerate outputs from scratch.\n",
          f"_Generated by crucible at {now_iso(ts)}._"]
    return "\n".join(L)


def cmd_status(args):
    sd = study_dir(args.study)
    lock = read_json(os.path.join(sd, "study.lock"))
    power = read_json(os.path.join(sd, "power.json"))
    run_ev = latest_event(args.study, "run")
    scores = os.path.exists(os.path.join(sd, "scores.jsonl"))
    japply = latest_event(args.study, "judge-apply")
    ana = latest_event(args.study, "analyze")
    concluded = ledger_count(args.study, "conclude") > 0
    chain_ok = verify_ledger(args.study)

    def mark(ok):
        return "✓" if ok else "○"

    print(f"\n  study: {args.study}")
    if not chain_ok:
        print("    ⚠ LEDGER INTEGRITY CHECK FAILED — audit trail tampered; conclude will refuse")
    print(f"    {mark(lock)} GATE 0  locked" + (f"  [{lock['hash'][:12]}]" if lock else ""))
    if power:
        need, plan = power.get("required_n_per_arm"), power.get("planned_n_per_arm")
        ok = need is None or (plan and plan >= need)
        print(f"    {mark(True)} GATE 1  power  (need {need}/arm, planned {plan})"
              + ("" if ok else "  ⚠ underpowered"))
    else:
        print("    ○ GATE 1  power not computed")
    if run_ev:
        print(f"    {mark(True)} run    n={run_ev.get('n_per_arm')}/arm, "
              f"{'CONFIRMATORY' if run_ev.get('confirmatory') else 'EXPLORATORY'}")
    else:
        print("    ○ run    not run")
    print(f"    {mark(scores)} scored")
    if japply:
        print(f"    {mark(japply['status'] != 'UNQUALIFIED-BLOCKED')} GATE 2  judge {japply['status']}")
    if ana:
        print(f"    {mark(True)} analyzed  effect {ana['effect']:+.4f} "
              f"CI [{ana['ci'][0]:+.4f},{ana['ci'][1]:+.4f}] p={ana['p']:.4f}")
    print(f"    {mark(concluded)} concluded")
    print()


def cmd_ledger(args):
    ok = verify_ledger(args.study)
    for r in read_jsonl(ledger_path(args.study)):
        print(json.dumps(r, ensure_ascii=False))
    if not ok:
        sys.stderr.write("crucible: ⚠ ledger hash chain is BROKEN — audit trail tampered\n")
        sys.exit(EXIT_GATE)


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
        analyzed = latest_event(sid, "analyze") is not None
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


VERSION = "0.1.0"

OVERVIEW = """
  crucible — hard gates for the scientific method

  You give the goal; crucible makes the study SOLID by refusing to let you skip
  the three things that make homegrown studies lie:

    Gate 0  pre-registration   lock the hypothesis + metric BEFORE any data
    Gate 1  sample size         refuse an underpowered "confirmatory" result
    Gate 2  blind judge         a separate grader, blind to the arms, must pass

  Pipeline — each verb refuses out of order:

    crucible new <id>          scaffold a study (edit definition.json + cases.jsonl)
    crucible frame <id>        lint the design
    crucible lock <id>         · Gate 0  freeze + hash the pre-registration
    crucible power <id>        · Gate 1  required n / minimum detectable effect
    crucible run <id>          execute arms × samples (refuses unlocked/underpowered)
    crucible extract <id>      score via an oracle rule            (oracle metrics)
    crucible judge-payload <id> --out P    emit a blind payload    (judge metrics)
    crucible judge-apply <id> --receipts R · Gate 2  qualify + apply the judge
    crucible analyze <id>      effect size + CI + test
    crucible conclude <id>     verdict scoped to the evidence → report.md

    crucible status <id>       gate dashboard        crucible studies   list all

  Studies live under ~/crucible-studies/  (override with CRUCIBLE_HOME).
  Guided flow: run the `crucible` skill. Design & rationale: docs/ in the repo.
"""


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("help",):
        print(OVERVIEW)
        return
    if argv[0] in ("--version", "-V", "version"):
        print(f"crucible {VERSION}")
        return
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
