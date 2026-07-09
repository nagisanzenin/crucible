#!/usr/bin/env python3
"""Unit tests for the crucible statistics kernel (scripts/crucible.py).

Codifies the CORRECT numeric behavior of the deterministic core: the power
formulas against hand-computed / textbook n, Wilson & Newcombe intervals at the
0/n and n/n extremes, bootstrap/permutation determinism, Cohen's kappa, GRIM,
and the divide-by-zero guards.

These are pure-function tests (import, no subprocess). Every check asserts the
behavior the contract in docs/01-architecture.md promises, so a green run is a
regression guard on the math. Runnable standalone: `python3 tests/test_stats.py`.
"""
import importlib.util
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(HERE, "..", "scripts", "crucible.py")
_spec = importlib.util.spec_from_file_location("crucible_core", CORE)
C = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(C)

FAILS = []


def check(name, cond, detail=""):
    ok = bool(cond)
    print(f"[{'OK ' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def approx(a, b, tol=1e-4):
    return abs(a - b) <= tol


# ── power: two-sample means ───────────────────────────────────────────────────
def test_power_means():
    # d=0.5 → normal-approx n = 2·(z.975+z.80)²/d² = 15.698/0.25 = 62.8 → 63.
    # (G*Power's noncentral-t answer is 64; the doc's own 15.70/d² formula gives 63.)
    check("power_means d=0.5 -> 63", C.power_n_means(0.5) == 63, C.power_n_means(0.5))
    check("power_means d=0.2 -> 393", C.power_n_means(0.2) == 393, C.power_n_means(0.2))
    check("power_means d=0.8 -> 25", C.power_n_means(0.8) == 25, C.power_n_means(0.8))
    check("power_means d=0 -> inf", C.power_n_means(0.0) == math.inf)
    check("power_means d<0 -> inf", C.power_n_means(-0.3) == math.inf)
    # monotonic: smaller effect needs more samples
    check("power_means monotone", C.power_n_means(0.3) > C.power_n_means(0.6))


# ── power: two proportions ────────────────────────────────────────────────────
def test_power_proportions():
    # p=.5 vs .8 → 39/group (matches docs/01 §4 worked example)
    check("power_prop .5/.8 -> 39", C.power_n_proportions(0.5, 0.8) == 39, C.power_n_proportions(0.5, 0.8))
    check("power_prop .1/.2 -> 199", C.power_n_proportions(0.1, 0.2) == 199, C.power_n_proportions(0.1, 0.2))
    check("power_prop .5/.6 ~388", abs(C.power_n_proportions(0.5, 0.6) - 388) <= 25,
          C.power_n_proportions(0.5, 0.6))
    check("power_prop equal -> inf", C.power_n_proportions(0.5, 0.5) == math.inf)
    check("power_prop symmetric", C.power_n_proportions(0.5, 0.8) == C.power_n_proportions(0.8, 0.5))


# ── z-values (Acklam inverse-normal) ──────────────────────────────────────────
def test_norm_ppf():
    check("norm_ppf(.975)=1.959964", approx(C.norm_ppf(0.975), 1.959964))
    check("norm_ppf(.80)=0.841621", approx(C.norm_ppf(0.80), 0.841621))
    check("norm_ppf(.5)=0", approx(C.norm_ppf(0.5), 0.0))
    check("norm_ppf(.025)=-1.959964", approx(C.norm_ppf(0.025), -1.959964))
    check("norm_ppf(0)=-inf", C.norm_ppf(0.0) == -math.inf)
    check("norm_ppf(1)=+inf", C.norm_ppf(1.0) == math.inf)
    check("norm_cdf round-trip", approx(C.norm_cdf(C.norm_ppf(0.9)), 0.9, 1e-3))


# ── Wilson interval at the boundaries ─────────────────────────────────────────
def test_wilson_extremes():
    p, lo, hi = C.wilson_interval(0, 10)
    check("wilson(0,10) point=0", p == 0.0)
    check("wilson(0,10) lower clamped to 0", lo == 0.0)
    check("wilson(0,10) upper in (0,1)", 0 < hi < 1 and approx(hi, 0.2775, 1e-3), hi)
    p, lo, hi = C.wilson_interval(10, 10)
    check("wilson(10,10) point=1", p == 1.0)
    check("wilson(10,10) upper clamped to 1", hi == 1.0)
    check("wilson(10,10) lower in (0,1)", 0 < lo < 1 and approx(lo, 0.7225, 1e-3), lo)
    # symmetry of the n/n and 0/n tails
    check("wilson tails mirror", approx(C.wilson_interval(0, 10)[2], 1 - C.wilson_interval(10, 10)[1], 1e-9))
    # n=0 degenerate → widest possible, no crash
    check("wilson(0,0) = (0,0,1)", C.wilson_interval(0, 0) == (0.0, 0.0, 1.0))
    # midpoint is centered
    p, lo, hi = C.wilson_interval(5, 10)
    check("wilson(5,10) centered", approx(p, 0.5) and approx(lo, 1 - hi, 1e-9))


# ── Newcombe difference CI at the boundaries ──────────────────────────────────
def test_newcombe_extremes():
    diff, lo, hi = C.newcombe_diff_ci(0, 10, 10, 10)   # 0% vs 100%
    check("newcombe(0,10,10,10) diff=-1", diff == -1.0)
    check("newcombe lower clamped >= -1", lo >= -1.0 and lo == -1.0)
    check("newcombe upper below 0", hi < 0)
    diff, lo, hi = C.newcombe_diff_ci(10, 10, 0, 10)   # 100% vs 0%
    check("newcombe(10,10,0,10) diff=+1", diff == 1.0)
    check("newcombe upper clamped <= 1", hi == 1.0)
    check("newcombe lower above 0", lo > 0)
    diff, lo, hi = C.newcombe_diff_ci(10, 10, 10, 10)  # ties
    check("newcombe ties diff=0", diff == 0.0)
    check("newcombe ties CI straddles 0", lo < 0 < hi and approx(lo, -hi, 1e-9))
    check("newcombe(0,0,0,0) safe", C.newcombe_diff_ci(0, 0, 0, 0) == (0.0, -1.0, 1.0))


# ── mean/sd ───────────────────────────────────────────────────────────────────
def test_mean_sd():
    check("mean_sd([]) = (0,0)", C.mean_sd([]) == (0.0, 0.0))
    check("mean_sd([5]) = (5,0)", C.mean_sd([5.0]) == (5.0, 0.0))     # n=1 → sd 0, no crash
    m, s = C.mean_sd([1.0, 2.0, 3.0])
    check("mean_sd([1,2,3]) mean=2", approx(m, 2.0))
    check("mean_sd([1,2,3]) sd=1 (sample)", approx(s, 1.0))           # (n-1) denominator


# ── bootstrap & permutation determinism ───────────────────────────────────────
def test_bootstrap_permutation():
    a = [1.0] * 15 + [0.0] * 15
    b = [1.0] * 8 + [0.0] * 22
    r1 = C.bootstrap_diff_ci(a, b, seed=5)
    r2 = C.bootstrap_diff_ci(a, b, seed=5)
    check("bootstrap deterministic (same seed)", r1 == r2)
    check("bootstrap point = mean diff", approx(r1[0], sum(a) / len(a) - sum(b) / len(b)))
    check("bootstrap CI ordered", r1[1] <= r1[2])
    check("bootstrap empty arm safe", C.bootstrap_diff_ci([], [1.0], seed=0) == (0.0, 0.0, 0.0))
    p1 = C.permutation_p(a, b, seed=5)
    p2 = C.permutation_p(a, b, seed=5)
    check("permutation deterministic (same seed)", p1 == p2)
    check("permutation identical arms ~1", C.permutation_p([1.0, 0.0] * 10, [1.0, 0.0] * 10, seed=1) > 0.9)
    check("permutation separated arms = floor", approx(C.permutation_p([1.0] * 20, [0.0] * 20, seed=1),
                                                       1 / 10001, 1e-6))
    check("permutation p in (0,1]", 0 < p1 <= 1.0)
    check("permutation empty arm -> 1.0", C.permutation_p([], [1.0], seed=0) == 1.0)


# ── Cohen's kappa (judge qualification) ───────────────────────────────────────
def test_kappa():
    check("kappa perfect agreement = 1", C._kappa([(1, 1), (0, 0), (1, 1), (0, 0)]) == 1.0)
    check("kappa total disagreement < 0", C._kappa([(1, 0), (0, 1), (1, 0), (0, 1)]) < 0)
    check("kappa empty -> None", C._kappa([]) is None)
    check("kappa degenerate (all same label) = 1", C._kappa([(1, 1), (1, 1)]) == 1.0)
    # chance agreement -> ~0
    pairs = [(1, 1), (1, 0), (0, 1), (0, 0)] * 5
    check("kappa at chance ~ 0", abs(C._kappa(pairs)) < 0.2, C._kappa(pairs))


# ── GRIM granularity ──────────────────────────────────────────────────────────
def test_grim():
    check("grim 0.5 of n=2 consistent", C.grim_consistent(0.5, 2, 1) is True)
    check("grim 0.33 of n=3 consistent", C.grim_consistent(0.33, 3, 2) is True)
    check("grim 0.50 of n=3 IMPOSSIBLE", C.grim_consistent(0.50, 3, 2) is False)
    check("grim n=0 guard", C.grim_consistent(0.5, 0, 1) is True)


# ── two-proportion z divide-by-zero guards ────────────────────────────────────
def test_two_prop_z_guards():
    check("z equal rates -> (0,1)", C.two_proportion_z(10, 20, 10, 20) == (0.0, 1.0))
    check("z all-pass both -> (0,1)", C.two_proportion_z(20, 20, 20, 20) == (0.0, 1.0))
    check("z all-fail both -> (0,1)", C.two_proportion_z(0, 20, 0, 20) == (0.0, 1.0))
    check("z n=0 guard -> (0,1)", C.two_proportion_z(0, 0, 5, 20) == (0.0, 1.0))
    z, p = C.two_proportion_z(18, 20, 2, 20)
    check("z big separation -> small p", p < 0.01 and z > 0)


# ── MDE inverts power ─────────────────────────────────────────────────────────
def test_mde():
    # at the n power says you need, the MDE should ~equal the target effect
    n = C.power_n_means(0.5)
    check("mde_means at required n ~ 0.5", approx(C.mde_means(n), 0.5, 0.02), C.mde_means(n))
    n = C.power_n_proportions(0.5, 0.8)
    check("mde_prop at required n ~ 0.3", abs(C.mde_proportions(n, 0.5) - 0.3) < 0.03,
          C.mde_proportions(n, 0.5))
    check("mde n=0 -> inf", C.mde_means(0) == math.inf)


def main():
    for fn in (test_power_means, test_power_proportions, test_norm_ppf,
               test_wilson_extremes, test_newcombe_extremes, test_mean_sd,
               test_bootstrap_permutation, test_kappa, test_grim,
               test_two_prop_z_guards, test_mde):
        fn()
    print("\nRESULT:", "PASS" if not FAILS else f"FAIL {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
