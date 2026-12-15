"""Step-0 pilot: diversity, validity and determinism of a plain corpus.

usage: pilot_metrics.py label=<corpus_dir> [label=<corpus_dir> ...]

Per corpus:
  distinct   exact-distinct after identifier/literal normalisation, and clusters
             under 5-gram Jaccard >= 0.8 (greedy, in file order)
  size       mean bytes
  static     programs mentioning rand / random_device / time / clock / chrono
  run        gcc14-g++ -O0 and -O2 binaries, each run twice (2 s timeout, stdin /dev/null):
             links, terminates rc 0, deterministic (4 identical stdouts),
             -O0 vs -O2 output mismatch
  ubsan      -O0 -fsanitize=address,undefined: programs with a runtime report
"""

from __future__ import annotations

import concurrent.futures as cf
import glob
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from Fuzz4All.huf_saem.diverse_generation import jaccard, normalise_tokens, shingles, signature  # noqa: E402

GXX = "/usr/bin/gcc14-g++"
NONDET = re.compile(r"\b(rand|srand|random_device|time|clock|chrono|mt19937|this_thread|thread)\b")


def run(cmd, timeout):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return "timeout", b"", b""


def check_program(path: str) -> dict:
    src = open(path, errors="replace").read()
    r = {"main": bool(re.search(r"\bmain\s*\(", src))}
    if not r["main"]:
        return r
    with tempfile.TemporaryDirectory() as d:
        cpp = os.path.join(d, "p.cpp")
        open(cpp, "w").write(src)
        outs = {}
        for lvl in ("-O0", "-O2"):
            exe = os.path.join(d, "p" + lvl)
            rc, _, _ = run([GXX, "-std=c++23", lvl, "-w", cpp, "-o", exe], 120)
            if rc != 0:
                r["link"] = False
                return r
            outs[lvl] = [run([exe], 2) for _ in range(2)]
        r["link"] = True
        allruns = outs["-O0"] + outs["-O2"]
        r["ok"] = all(x[0] == 0 for x in allruns)
        r["timeout"] = any(x[0] == "timeout" for x in allruns)
        r["det_within"] = all(o[0][:2] == o[1][:2] for o in outs.values())
        r["o0_o2_mismatch"] = outs["-O0"][0][:2] != outs["-O2"][0][:2]
        r["deterministic"] = r["ok"] and r["det_within"] and not r["o0_o2_mismatch"]
        exe = os.path.join(d, "pubsan")
        rc, _, _ = run([GXX, "-std=c++23", "-O0", "-g", "-w", "-fsanitize=address,undefined", cpp, "-o", exe], 120)
        if rc == 0:
            env_rc, _, err = run(["env", "ASAN_OPTIONS=detect_leaks=0", exe], 5)
            r["ubsan"] = b"runtime error" in err or b"AddressSanitizer" in err
    return r


def corpus(label: str, d: str) -> dict:
    files = sorted(glob.glob(os.path.join(d, "*.fuzz")), key=lambda p: int(os.path.basename(p).split(".")[0]))
    srcs = [open(f, errors="replace").read() for f in files]
    toks = [normalise_tokens(s) for s in srcs]
    sigs = {signature(t) for t in toks}
    reps = []                       # greedy near-dup clustering
    for t in toks:
        sh = shingles(t)
        if not any(jaccard(sh, r) >= 0.8 for r in reps):
            reps.append(sh)
    raw = {re.sub(r"\s+", "", s) for s in srcs}
    with cf.ThreadPoolExecutor(6) as ex:
        res = list(ex.map(check_program, files))
    n = len(files)
    cnt = lambda k: sum(1 for x in res if x.get(k))
    return {
        "label": label, "n": n,
        "distinct_whitespace": len(raw), "distinct_normalised": len(sigs), "near_dup_clusters": len(reps),
        "mean_bytes": round(sum(map(len, srcs)) / max(n, 1)),
        "static_nondet": sum(1 for s in srcs if NONDET.search(s)),
        "has_main": cnt("main"), "links": cnt("link"), "runs_ok": cnt("ok"), "timeouts": cnt("timeout"),
        "deterministic": cnt("deterministic"),
        "nondet_within_level": sum(1 for x in res if x.get("link") and not x.get("det_within")),
        "o0_o2_mismatch": cnt("o0_o2_mismatch"), "ubsan_report": cnt("ubsan"),
    }


def main():
    rows = [corpus(*a.split("=", 1)) for a in sys.argv[1:]]
    keys = [k for k in rows[0] if k != "label"]
    print(f"{'metric':22s}" + "".join(f"{r['label']:>16s}" for r in rows))
    for k in keys:
        print(f"{k:22s}" + "".join(f"{r[k]:>16}" for r in rows))


if __name__ == "__main__":
    main()
