#!/usr/bin/env bash
# First-time pipeline, steps 1 + 2.
#  Step 1: targets from step-0 coverage only (no earlier-run data).
#  Step 2: GPT-4o hints validated by GCC -- same procedure as the earlier
#          target sets: plain hints, then option-aware hints for the targets
#          the plain pass did not validate; gated targets option-aware only.
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
D=experiments/first_time
INFO=experiments/gap_analysis/cov_step0_gcc.info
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
