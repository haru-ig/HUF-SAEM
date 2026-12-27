"""Triage the oracle's wrong_code + hang_divergence reports of final-experiment
runs 2..5 (run 1 = first-time v2, already triaged in experiments/first_time_v2/triage/).

Per report the same checks as experiments/first_time_v2/triage/triage.py
(repro at -O0..-O3, 3x reruns, ASan+UBSan+float-cast-overflow at -O0/-O2,
_GLIBCXX_DEBUG, latitude flags, clang) plus the oracle's own sanitizer
configuration (-O1, address,undefined) to see why its UB gate let it through.

usage: triage.py [--runs 2 3 4 5] [--jobs 6]
  -> final_experiment_summary/triage/triage.jsonl + triage_table.txt
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import glob
import json
import os
import sys
import tempfile

REPO = "/home/ec2-user/HUF-SAEM"
sys.path.insert(0, os.path.join(REPO, "experiments/first_time_v2/triage"))
import triage as t1  # noqa: E402

OUT = os.path.join(REPO, "final_experiment_summary/triage")


def oracle_san(src_fuzz: str) -> str:
    """The oracle's UB gate as configured: -O1 -fsanitize=address,undefined."""
    opts, _ = t1.sanitize(t1.read_options(src_fuzz))
    gcc_opts = [o for o in opts if not o.startswith("-O")]
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "p.cpp")
        open(src, "w").write(open(src_fuzz, errors="replace").read())
        outs, err = t1.build_run(d, t1.GCC, ["-O1", *gcc_opts, "-g", "-fsanitize=address,undefined"], src, "osan",
                                 env={"ASAN_OPTIONS": "detect_leaks=0"}, timeout=30)
        if outs is None:
            return "build failed: " + err[-150:]
        rc, _, e = outs[0]
        hit = [ln for ln in e.splitlines() if "runtime error" in ln or "ERROR: AddressSanitizer" in ln]
        return hit[0][-200:] if hit else ("timeout" if rc == "timeout" else "")


def one(meta):
    r = t1.triage(meta["src"])
    r["oracle_san_O1"] = oracle_san(meta["src"])
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, nargs="+", default=[2, 3, 4, 5])
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    reports = []
    for k in a.runs:
        for arm in ("hufsaem", "control"):
            base = f"{REPO}/final_experiment_{k}/arms/{arm}"
            prov = {}
            for line in open(f"{base}/phase2_provenance.jsonl"):
                p = json.loads(line)
                prov[os.path.basename(p["file"])] = p
            for kind in ("wrong_code", "hang_divergence"):
                for d in sorted(glob.glob(f"{base}/bugs_found/{kind}/*")):
                    rep = json.load(open(os.path.join(d, "report.json")))
                    src = rep["source"]
                    p = prov.get(os.path.basename(src), {})
                    reports.append({"run": k, "arm": arm, "kind": kind, "id": os.path.basename(d),
                                    "input": os.path.basename(src), "root_seed": p.get("root_seed"),
                                    "origin": p.get("origin"), "op": p.get("op"), "src": src,
                                    "oracle_summary": rep.get("summary", "")})
    print(f"{len(reports)} reports", flush=True)
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        res = list(ex.map(one, reports))
    with open(os.path.join(OUT, "triage.jsonl"), "w") as f:
        for meta, r in zip(reports, res):
            f.write(json.dumps({**meta, **r}) + "\n")
    lines = [f"{'run':3s} {'arm':8s} {'kind':5s} {'input':10s} {'root_seed':14s} {'div':3s} {'groups':26s} "
             f"{'nondet':7s} {'san O0/O2/dbg/orc':18s} {'agree with':30s} clang O0/O2"]
    for meta, r in zip(reports, res):
        if "build_error" in r:
            lines.append(f"{meta['run']:<3d} {meta['arm']:8s} {meta['kind'][:5]:5s} {meta['input']:10s} build error")
            continue
        s = r["sanitizers"]
        flag = lambda v: "Y" if v and not v.startswith(("build", "timeout")) else ("t" if v == "timeout" else ("b" if v else "-"))
        san = "/".join(flag(s[k]) for k in ("-O0", "-O2", "glibcxx_debug")) + "/" + flag(r["oracle_san_O1"])
        g = " | ".join(",".join(x) for x in r["groups"])
        lines.append(f"{meta['run']:<3d} {meta['arm']:8s} {meta['kind'][:5]:5s} {meta['input']:10s} "
                     f"{str(meta['root_seed']):14s} {str(r['divergent'])[0]:3s} {g:26s} "
                     f"{','.join(r.get('nondet', [])) or '-':7s} {san:18s} "
                     f"{','.join(r['agree_with_flag']) or '-':30s} "
                     f"{r['clang_matches'].get('-O0')}/{r['clang_matches'].get('-O2')}")
    open(os.path.join(OUT, "triage_table.txt"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
