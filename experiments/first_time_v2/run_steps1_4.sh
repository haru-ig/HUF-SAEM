#!/usr/bin/env bash
# First-time pipeline v2 (diverse step 0), steps 1-4: targets from the new step-0
# coverage, GPT-4o hints (plain, then option-aware), DeepSeek seeds.
#  Step 1: targets from step-0 coverage only (no earlier-run data).
#  Step 2: GPT-4o hints validated by GCC -- same procedure as the earlier
#          target sets: plain hints, then option-aware hints for the targets
#          the plain pass did not validate; gated targets option-aware only.
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
D=experiments/first_time_v2
INFO=experiments/gap_analysis/cov_step0div_gcc.info
ts() { date -u '+%F %T'; }
[ -s "$INFO" ] || { echo "missing $INFO"; exit 1; }

echo "[$(ts)] STEP 1: targets from $INFO"
python -m Fuzz4All.huf_saem.phase1_matchpd_targets --info "$INFO" --out $D/matchpd_targets.jsonl
python -m Fuzz4All.huf_saem.phase1_function_targets --info "$INFO" --out $D/function_targets.jsonl
python -m Fuzz4All.huf_saem.phase1_function_targets --info "$INFO" --out $D/gated_targets.jsonl --kinds gated
wc -l $D/*_targets.jsonl
echo "[$(ts)] STEP 1 DONE"

H="python -m Fuzz4All.huf_saem.phase1_target_hints"
echo "[$(ts)] STEP 2: hints (3 chains in parallel)"
( $H --targets $D/matchpd_targets.jsonl --out $D/matchpd_hints.jsonl > $D/hints_matchpd.log 2>&1
  $H --targets $D/matchpd_targets.jsonl --out $D/matchpd_hints_opt.jsonl --option-aware \
     --only-failed $D/matchpd_hints.jsonl > $D/opthints_matchpd.log 2>&1 ) &
( $H --targets $D/function_targets.jsonl --out $D/function_hints.jsonl > $D/hints_function.log 2>&1
  $H --targets $D/function_targets.jsonl --out $D/function_hints_opt.jsonl --option-aware \
     --only-failed $D/function_hints.jsonl > $D/opthints_function.log 2>&1 ) &
( $H --targets $D/gated_targets.jsonl --out $D/gated_hints_opt.jsonl --option-aware \
     > $D/opthints_gated.log 2>&1 ) &
wait
for f in $D/*_hints*.jsonl; do
  python - "$f" <<'PY'
import json, sys
h = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
print(f"{sys.argv[1]}: {len(h)} hints, triggerable {sum(x.get('triggerable', False) for x in h)}, "
      f"validated {sum(x.get('validated', False) for x in h)}, errors {sum('error' in x for x in h)}")
PY
done
echo "[$(ts)] STEP 2 DONE"
echo "[$(date -u '+%F %T')] STEP 4: seeds"
python experiments/phase1_targets/build_target_seeds.py \
  --targets $D/matchpd_targets.jsonl $D/function_targets.jsonl $D/gated_targets.jsonl \
  --hints $D/matchpd_hints.jsonl $D/matchpd_hints_opt.jsonl $D/function_hints.jsonl \
          $D/function_hints_opt.jsonl $D/gated_hints_opt.jsonl \
  --out $D/target_seeds --combined /tmp/ftv2_combined_unused
python - <<'PY'
import json, collections
rows = [json.loads(l) for l in open("experiments/first_time_v2/target_seeds/manifest.jsonl")]
c = collections.Counter((r["src"].split("/")[0], r["status"]) for r in rows)
for (k, s), n in sorted(c.items()): print(f"  {k:14s} {s:10s} {n}")
print("accepted by kind:", dict(collections.Counter(r["src"].split("/")[0] for r in rows if r.get("accepted"))))
PY
echo "[$(date -u '+%F %T')] STEP 4 DONE"
