import glob, json, os, sys, collections
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, "/home/ec2-user/HUF-SAEM")
from Fuzz4All.huf_saem.oracle import DifferentialOracle
REAL = {("2", "breadth_0824"), ("3", "t3b86ea5b850")}   # SCCP, Graphite families
reps = []
for k in range(1, 6):
    for arm in ("hufsaem", "control"):
        base = f"/home/ec2-user/HUF-SAEM/final_experiment_{k}/arms/{arm}"
        prov = {}
        for line in open(f"{base}/phase2_provenance.jsonl"):
            p = json.loads(line); prov[os.path.basename(p["file"])] = p
        for d in sorted(glob.glob(f"{base}/bugs_found/*/*/report.json")):
            r = json.load(open(d)); src = r["source"]
            root = prov.get(os.path.basename(src), {}).get("root_seed")
            reps.append((k, arm, r["kind"], src, root, (str(k), root) in REAL))
orc = DifferentialOracle(compilers=["gcc14-g++"], bug_dir=None, jobs=1)
with ThreadPoolExecutor(6) as ex:
    res = list(ex.map(lambda r: orc.check(r[3]), reps))
out = open("/tmp/replay/replay.jsonl", "w")
for r, v in zip(reps, res):
    out.write(json.dumps({"run": r[0], "arm": r[1], "old": r[2], "src": r[3], "root": r[4], "real": r[5],
                          "new": v.kind, "summary": v.summary, "detail": (v.detail or "")[:300]}) + "\n")
out.close()
real = [(r, v) for r, v in zip(reps, res) if r[5]]
fp = [(r, v) for r, v in zip(reps, res) if not r[5]]
print(f"reports: {len(reps)}  real-bug reports: {len(real)}  false positives: {len(fp)}")
print("real bugs still reported:", sum(v.is_bug for _, v in real), "/", len(real),
      collections.Counter(v.kind for _, v in real))
print("false positives still reported:", sum(v.is_bug for _, v in fp), "/", len(fp))
print("new verdicts on false positives:", collections.Counter(v.kind for _, v in fp))
print("by reason:", collections.Counter(v.summary[:60] for _, v in fp).most_common(12))
