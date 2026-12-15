#!/usr/bin/env bash
# Step-0 diverse-generation pilot: 100 new programs vs the first 100 of the
# current step 0 (outputs/step0_reference). Log: experiments/step0_diverse/pilot.log
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
D=experiments/step0_diverse; G=experiments/gap_analysis
ts() { date -u '+%F %T'; }
echo "[$(ts)] generate 100 (config/cpp_step0_diverse_pilot.yaml)"
python Fuzz4All/fuzz.py --config config/cpp_step0_diverse_pilot.yaml main_with_config \
  --folder outputs/step0_diverse_pilot --batch_size 5 --model_name ollama/deepseek-coder-v2 \
  --target g++ > outputs/step0_diverse_pilot.log 2>&1
echo "[$(ts)] generated $(ls outputs/step0_diverse_pilot/*.fuzz | wc -l)"
echo "[$(ts)] strategies / dedup:"
python - <<'P'
import json, collections
rows = [json.loads(l) for l in open("outputs/step0_diverse_pilot/diverse_log.jsonl")]
print("  strategy:", dict(collections.Counter(r["strategy"] for r in rows)))
print("  retries :", dict(collections.Counter(r["attempt"] for r in rows)), " still-dup after retries:",
      sum(1 for r in rows if r["dup"]))
P
rm -rf $D/ref100; mkdir -p $D/ref100
for i in $(seq 0 99); do ln -s $PWD/outputs/step0_reference/$i.fuzz $D/ref100/$i.fuzz; done
echo "[$(ts)] diversity / validity / determinism"
python $D/pilot_metrics.py step0_100=$D/ref100 diverse_100=outputs/step0_diverse_pilot step0_500=outputs/step0_reference
for c in ref100:s0ref100 pilot:s0div100; do
  dir=${c%%:*}; lab=${c##*:}; [ $dir = pilot ] && dir=$PWD/outputs/step0_diverse_pilot || dir=$PWD/$D/$dir
  echo "[$(ts)] coverage $lab"; bash $G/collect.sh $dir $lab
done
echo "[$(ts)] match.pd rules"
python -m Fuzz4All.huf_saem.phase1_matchpd_targets --info $G/cov_s0ref100_gcc.info --out /tmp/s0p_targets.jsonl \
  --compare step0_100=$G/cov_s0ref100_gcc.info diverse_100=$G/cov_s0div100_gcc.info step0_500=$G/cov_step0_gcc.info | tail -3
echo "[$(ts)] areas"
python $G/analyze_gaps.py step0_100=$G/cov_s0ref100_gcc.info diverse_100=$G/cov_s0div100_gcc.info \
  step0_500=$G/cov_step0_gcc.info | sed -n '1,25p'
echo "[$(ts)] PILOT DONE"
