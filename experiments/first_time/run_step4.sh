#!/usr/bin/env bash
# First-time pipeline, step 4: DeepSeek wraps every GCC-validated hint into a
# full program; accepted only if it compiles+links, runs rc0 with output, and
# the target still fires. NO regression seeds: --combined goes to a throwaway dir.
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
D=experiments/first_time
echo "[$(date -u '+%F %T')] STEP 4: seeds"
python experiments/phase1_targets/build_target_seeds.py \
  --targets $D/matchpd_targets.jsonl $D/function_targets.jsonl $D/gated_targets.jsonl \
  --hints $D/matchpd_hints.jsonl $D/matchpd_hints_opt.jsonl $D/function_hints.jsonl \
          $D/function_hints_opt.jsonl $D/gated_hints_opt.jsonl \
  --out $D/target_seeds --combined /tmp/ft_combined_unused
python - <<'PY'
import json, collections
rows = [json.loads(l) for l in open("experiments/first_time/target_seeds/manifest.jsonl")]
c = collections.Counter((r["src"].split("/")[0], r["status"]) for r in rows)
for (k, s), n in sorted(c.items()): print(f"  {k:14s} {s:10s} {n}")
print("accepted by kind:", dict(collections.Counter(r["src"].split("/")[0] for r in rows if r.get("accepted"))))
PY
echo "[$(date -u '+%F %T')] STEP 4 DONE"
