"""Combine the final-experiment runs: per-run table, statistics, coverage curves.

usage: combine_runs.py [--runs 1 2 3 4 5] [--out final_experiment_summary] [--root DIR]

Reads every final_experiment_<k>/ whose two arms have a finished coverage curve
(coverage/{arm}_curve.csv) and plain -O2 coverage (coverage/{arm}_O2_gcc.info);
runs not finished yet are skipped and listed.

Writes to --out:
  per_run.csv        one row per (run, arm): inputs, hours, coverage, rules, reports
  summary.txt        per metric: median [min-max] per arm, difference of medians,
                     Vargha-Delaney A12 (P(HUF-SAEM > control)), Mann-Whitney U
                     two-sided exact p
  coverage_vs_inputs.png, coverage_vs_time.png
                     median over runs (line) and min-max over runs (band), lines and
                     branches as two panels. The time axis ends at the shortest arm
                     duration of all runs, so both arms are still fuzzing throughout;
                     between checkpoints coverage is interpolated linearly.
  coverage_at_common_time in summary: coverage of each arm at that same time.
"""

from __future__ import annotations

import argparse
import csv
import os
import statistics as st
import sys
from typing import Dict, List

import numpy as np

REPO = "/home/ec2-user/HUF-SAEM"
sys.path.insert(0, REPO)
ARMS = ("hufsaem", "control")
NAMES = {"hufsaem": "HUF-SAEM", "control": "Control"}
# reference palette (dataviz skill), light mode, categorical slots 1 and 2
COLOR = {"hufsaem": "#257de0", "control": "#f47230"}
TEXT, TEXT2, GRID, SURFACE = "#191919", "#666666", "#e5e5e5", "#ffffff"


# --------------------------------------------------------------------------- #
# reading one run
# --------------------------------------------------------------------------- #

def info_totals(path: str) -> Dict[str, int]:
    """Line / branch totals of an lcov .info (sum over records, as lcov --summary)."""
    t = {"LH": 0, "LF": 0, "BRH": 0, "BRF": 0}
    with open(path, errors="replace") as f:
        for ln in f:
            k = ln.split(":", 1)[0]
            if k in t:
                t[k] += int(ln.split(":", 1)[1])
    return t


def read_curve(path: str) -> Dict[str, np.ndarray]:
    rows = list(csv.DictReader(open(path)))
    return {k: np.array([float(r[k]) for r in rows]) for k in rows[0]}


_RULES = None


def matchpd_rules(info: str) -> int:
    global _RULES
    from Fuzz4All.huf_saem import phase1_matchpd_targets as m
    if _RULES is None:
        text = open("/home/ec2-user/gcc-cov-src/gcc/match.pd", errors="replace").read()
        idx = m.rule_index(m.extract_rules(text))
        sites = [s for s in m.load_sites("/home/ec2-user/gcc-cov-build/gcc") if s.simplify]
        trace = {idx[s.pd_line].start for s in sites if s.pd_line in idx}
        _RULES = (m, sites, idx, trace)
    m, sites, idx, trace = _RULES
    return len(m.applied_rules(sites, idx, [info]) & trace)


def arm_times(run_dir: str) -> Dict[str, float]:
    t = {}
    for ln in open(os.path.join(run_dir, "logs", "arm_times.txt")):
        arm, what, ep = ln.split()
        t[f"{arm}_{what}"] = float(ep)
    return t


def load_run(k: int, root: str = REPO):
    d = os.path.join(root, f"final_experiment_{k}")
    cov = os.path.join(d, "coverage")
    need = [os.path.join(cov, f"{a}_{x}") for a in ARMS for x in ("curve.csv", "gcc.info", "O2_gcc.info")]
    if not all(os.path.exists(p) for p in need):
        return None, None
    times = arm_times(d)
    rows, curves = [], {}
    for arm in ARMS:
        curve = read_curve(os.path.join(cov, f"{arm}_curve.csv"))
        own = info_totals(os.path.join(cov, f"{arm}_gcc.info"))
        o2 = info_totals(os.path.join(cov, f"{arm}_O2_gcc.info"))
        bugs = os.path.join(d, "arms", arm, "bugs_found")
        rows.append({
            "run": k, "arm": arm,
            "inputs": len([f for f in os.listdir(os.path.join(d, "arms", arm)) if f.endswith(".fuzz")]),
            "hours": round((times[f"{arm}_end"] - times[f"{arm}_start"]) / 3600, 2),
            "lines_own": round(100 * own["LH"] / own["LF"], 2),
            "branches_own": round(100 * own["BRH"] / own["BRF"], 2),
            "lines_O2": round(100 * o2["LH"] / o2["LF"], 2),
            "branches_O2": round(100 * o2["BRH"] / o2["BRF"], 2),
            "lines_hit_own": own["LH"],
            "matchpd_rules_own": matchpd_rules(os.path.join(cov, f"{arm}_gcc.info")),
            "matchpd_rules_O2": matchpd_rules(os.path.join(cov, f"{arm}_O2_gcc.info")),
            "wrong_code_reports": len(os.listdir(os.path.join(bugs, "wrong_code")))
            if os.path.isdir(os.path.join(bugs, "wrong_code")) else 0,
        })
        curves[arm] = curve
    return rows, curves


# --------------------------------------------------------------------------- #
# statistics
# --------------------------------------------------------------------------- #

def a12(x: List[float], y: List[float]) -> float:
    """Vargha-Delaney A12: probability that a value from x beats one from y (ties 1/2)."""
    gt = sum(1 for a in x for b in y if a > b)
    eq = sum(1 for a in x for b in y if a == b)
    return (gt + 0.5 * eq) / (len(x) * len(y))


def mann_whitney_p(x: List[float], y: List[float]) -> float:
    from scipy.stats import mannwhitneyu
    from scipy.stats import PermutationMethod
    # exact permutation distribution of U (all C(10,5)=252 splits for n=5): exact
    # also with ties, where method="exact" does not apply and "asymptotic" is poor
    return float(mannwhitneyu(x, y, alternative="two-sided",
                              method=PermutationMethod(n_resamples=10**6)).pvalue)


def fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


# --------------------------------------------------------------------------- #
# curves
# --------------------------------------------------------------------------- #

def band(curves: List[Dict[str, np.ndarray]], xkey: str, ykey: str, grid: np.ndarray):
    ys = np.array([np.interp(grid, c[xkey], c[ykey], left=np.nan) for c in curves])
    return np.nanmedian(ys, axis=0), np.nanmin(ys, axis=0), np.nanmax(ys, axis=0)


def plot(all_curves, xkey, grid, xlabel, xscale, title, path, n_runs, note=""):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.4), facecolor=SURFACE)
    for ax, (ykey, ylabel) in zip(axes, (("lines_pct", "GCC line coverage (%)"),
                                         ("branches_pct", "GCC branch coverage (%)"))):
        ends = {}
        for arm in ARMS:
            med, lo, hi = band([c[arm] for c in all_curves], xkey, ykey, grid)
            x = grid / xscale
            ax.fill_between(x, lo, hi, color=COLOR[arm], alpha=0.16, linewidth=0)
            ax.plot(x, med, color=COLOR[arm], linewidth=2, solid_capstyle="round",
                    solid_joinstyle="round", label=f"{NAMES[arm]} (median)")
            ends[arm] = (x[-1], med[-1])
        # direct labels at the line ends, text ink (not series color), with value
        (xh, yh), (xc, yc) = ends["hufsaem"], ends["control"]
        gap = max(abs(yh - yc), 0.0)
        span = ax.get_ylim()[1] - ax.get_ylim()[0]
        off = 0 if gap > 0.06 * span else 0.03 * span
        for arm, (xe, ye), dy in (("hufsaem", ends["hufsaem"], off), ("control", ends["control"], -off)):
            ax.plot([xe], [ye], marker="o", markersize=5, color=COLOR[arm],
                    markeredgecolor=SURFACE, markeredgewidth=1.5, clip_on=False, zorder=5)
            ax.annotate(f"{NAMES[arm]} {ye:.1f}%", (xe, ye + dy), xytext=(8, 0), textcoords="offset points",
                        va="center", ha="left", fontsize=9, color=TEXT)
        ax.set_xlabel(xlabel, color=TEXT2, fontsize=9)
        ax.set_ylabel(ylabel, color=TEXT2, fontsize=9)
        ax.set_xlim(0, grid[-1] / xscale)
        ax.grid(True, color=GRID, linewidth=0.8, linestyle="-")
        ax.set_axisbelow(True)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
        for s in ("left", "bottom"):
            ax.spines[s].set_color(GRID)
        ax.tick_params(colors=TEXT2, labelsize=8, length=0)
        ax.margins(x=0)
    axes[0].legend(loc="lower right", frameon=False, fontsize=8, labelcolor=TEXT)
    fig.suptitle(title, x=0.01, ha="left", fontsize=11, color=TEXT)
    fig.text(0.01, 0.915, f"Median of {n_runs} run{'s' if n_runs != 1 else ''}; shaded band = min-max over runs. {note}",
             fontsize=8, color=TEXT2, ha="left")
    fig.tight_layout(rect=(0, 0, 0.93, 0.905))
    fig.savefig(path, dpi=160, facecolor=SURFACE)
    plt.close(fig)


# --------------------------------------------------------------------------- #

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="+", type=int, default=[1, 2, 3, 4, 5])
    ap.add_argument("--out", default=os.path.join(REPO, "final_experiment_summary"))
    ap.add_argument("--root", default=REPO, help="folder holding final_experiment_<k>/ (testing)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    rows, curves, used, missing = [], [], [], []
    for k in a.runs:
        r, c = load_run(k, a.root)
        if r is None:
            missing.append(k)
            continue
        rows += r
        curves.append(c)
        used.append(k)
    if not used:
        sys.exit(f"no finished runs among {a.runs}")

    # common time: shortest arm duration over all runs (both arms still fuzzing)
    t_common = min(float(c[arm]["elapsed_sec"][-1]) for c in curves for arm in ARMS)
    for r, c in zip([rr for rr in rows], [cc for cc in curves for _ in ARMS]):
        cv = c[r["arm"]]
        r["lines_at_common_time"] = round(float(np.interp(t_common, cv["elapsed_sec"], cv["lines_pct"])), 2)
        r["branches_at_common_time"] = round(float(np.interp(t_common, cv["elapsed_sec"], cv["branches_pct"])), 2)

    with open(os.path.join(a.out, "per_run.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    metrics = [("lines_own", "lines, own options (%)"), ("branches_own", "branches, own options (%)"),
               ("lines_O2", "lines, plain -O2 (%)"), ("branches_O2", "branches, plain -O2 (%)"),
               ("lines_at_common_time", f"lines at {t_common / 3600:.1f} h (%)"),
               ("branches_at_common_time", f"branches at {t_common / 3600:.1f} h (%)"),
               ("matchpd_rules_own", "match.pd rules, own options"), ("matchpd_rules_O2", "match.pd rules, -O2"),
               ("inputs", "inputs"), ("hours", "hours to finish"), ("wrong_code_reports", "wrong_code reports")]
    out = [f"FINAL EXPERIMENT SUMMARY — runs used: {used}" + (f"; not finished / skipped: {missing}" if missing else ""),
           f"n = {len(used)} per arm. A12 = P(HUF-SAEM > control), 0.5 = no difference; "
           "p = Mann-Whitney U, two-sided" + (" (needs >= 2 runs)" if len(used) < 2 else ""), ""]
    hdr = f"{'metric':32s} {'HUF-SAEM median [min-max]':28s} {'Control median [min-max]':28s} {'diff':>8s} {'A12':>6s} {'p':>8s}"
    out += [hdr, "-" * len(hdr)]
    for key, label in metrics:
        h = [r[key] for r in rows if r["arm"] == "hufsaem"]
        c = [r[key] for r in rows if r["arm"] == "control"]
        cell = lambda v: f"{fmt(st.median(v))} [{fmt(min(v))}-{fmt(max(v))}]"
        diff = st.median(h) - st.median(c)
        stats = (f"{a12(h, c):6.2f} {mann_whitney_p(h, c):8.4f}" if len(used) >= 2 else f"{'-':>6s} {'-':>8s}")
        out.append(f"{label:32s} {cell(h):28s} {cell(c):28s} {diff:+8.2f} {stats}")
    out += ["", "Note: with n = 5 per arm the smallest possible two-sided exact p is 0.0079 "
            "(every HUF-SAEM run above every control run, A12 = 1.0).", "",
            "per run (own-options lines %):"]
    for k in used:
        rr = {r["arm"]: r for r in rows if r["run"] == k}
        out.append(f"  run {k}: HUF-SAEM {rr['hufsaem']['lines_own']}  control {rr['control']['lines_own']}"
                   f"  diff {rr['hufsaem']['lines_own'] - rr['control']['lines_own']:+.2f}")
    text = "\n".join(out)
    open(os.path.join(a.out, "summary.txt"), "w").write(text + "\n")
    print(text)

    n_max = int(min(c[arm]["index"][-1] for c in curves for arm in ARMS))
    plot(curves, "index", np.linspace(10, n_max, 400), "inputs generated", 1,
         "GCC coverage vs inputs: HUF-SAEM vs Control", os.path.join(a.out, "coverage_vs_inputs.png"), len(used),
         "Coverage measured with each input's own options.")
    plot(curves, "elapsed_sec", np.linspace(60, t_common, 400), "hours since the arm started", 3600,
         "GCC coverage vs time: HUF-SAEM vs Control", os.path.join(a.out, "coverage_vs_time.png"), len(used),
         f"Axis ends at {t_common / 3600:.1f} h, the shortest arm of all runs.")
    print(f"\nwrote {a.out}/summary.txt, per_run.csv, coverage_vs_inputs.png, coverage_vs_time.png")


if __name__ == "__main__":
    main()
