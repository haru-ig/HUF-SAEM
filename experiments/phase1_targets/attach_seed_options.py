#!/usr/bin/env python3
"""Option-aware step 2a: give every regression seed the GCC options its test
file declares (dg-options / dg-additional-options), allowlisted.

Re-reads the options from the original test files, because extract_seeds.py
stripped some that are now wanted (-g, -flto, -fopenmp, -fsanitize, --param).
Writes a copy of the manifest with an "options" field; the original manifest
and the seed files are not modified, so earlier runs stay reproducible.
"""
import collections, json, os, shlex, sys

REPO = "/home/ec2-user/HUF-SAEM"
sys.path.insert(0, REPO)
sys.path.insert(0, f"{REPO}/experiments/phase2_regression_seeds")
from extract_seeds import _DG_OPTIONS  # noqa: E402
from Fuzz4All.huf_saem.options import sanitize  # noqa: E402

G = "/home/ec2-user/gcc/gcc/testsuite/g++.dg/"
src_manifest = f"{REPO}/experiments/phase2_regression_seeds/manifest.jsonl"
out_manifest = f"{REPO}/experiments/phase2_regression_seeds/manifest_options.jsonl"

rows = [json.loads(l) for l in open(src_manifest)]
dropped = collections.Counter()
n = 0
for r in rows:
    if not r.get("accepted"):
        continue
    text = open(G + r["src"], errors="replace").read()
    toks = []
    for m in _DG_OPTIONS.finditer(text):
        t = m.group(1) if m.group(1) is not None else m.group(2)
        try:
            toks += shlex.split(t)
        except ValueError:
            toks += t.split()
    kept, drop = sanitize(toks)
    dropped.update(drop)
    # -O2 alone is what every program gets anyway
    if kept and kept != ["-O2"]:
        r["options"] = kept
        n += 1
with open(out_manifest, "w") as f:
    f.writelines(json.dumps(r) + "\n" for r in rows)
print(f"{n} of {sum(1 for r in rows if r.get('accepted'))} seeds carry options -> {out_manifest}")
print("most-dropped options:", dropped.most_common(12))
