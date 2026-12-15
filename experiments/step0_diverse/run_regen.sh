#!/usr/bin/env bash
# First-time pipeline v2, part 1: regenerate step 0 (500) + breadth (1000) with
# diverse generation in one run, split them, and measure step 0 against the
# original step 0 (outputs/step0_reference). Log: experiments/step0_diverse/regen.log
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
D=experiments/step0_diverse; G=experiments/gap_analysis; ALL=outputs/step0_breadth_diverse_1500
ts() { date -u '+%F %T'; }
echo "[$(ts)] generate 1500 (config/cpp_step0_breadth_diverse.yaml)"
python Fuzz4All/fuzz.py --config config/cpp_step0_breadth_diverse.yaml main_with_config \
  --folder $ALL --batch_size 5 --model_name ollama/deepseek-coder-v2 --target g++ > $ALL.log 2>&1
n=$(ls $ALL/*.fuzz | wc -l); echo "[$(ts)] generated $n"
[ "$n" -ge 1500 ] || { echo "generation incomplete"; exit 1; }
python - <<'P'
import json, collections
rows = [json.loads(l) for l in open("outputs/step0_breadth_diverse_1500/diverse_log.jsonl")]
print("  strategy:", dict(collections.Counter(r["strategy"] for r in rows)))
print("  retries :", dict(collections.Counter(r["attempt"] for r in rows)), " still-dup after retries:",
      sum(1 for r in rows if r["dup"]))
P
echo "[$(ts)] split: 0..499 -> outputs/step0_diverse, 500..1499 -> outputs/step5_breadth_diverse"
rm -rf outputs/step0_diverse outputs/step5_breadth_diverse
mkdir -p outputs/step0_diverse outputs/step5_breadth_diverse
for i in $(seq 0 499); do ln -s $PWD/$ALL/$i.fuzz outputs/step0_diverse/$i.fuzz; done
for i in $(seq 0 999); do ln -s $PWD/$ALL/$((500+i)).fuzz outputs/step5_breadth_diverse/$i.fuzz; done
echo "[$(ts)] diversity / validity / determinism"
python $D/pilot_metrics.py step0_old=outputs/step0_reference step0_new=outputs/step0_diverse \
  breadth_new=outputs/step5_breadth_diverse
echo "[$(ts)] coverage step 0 (new)"
bash $G/collect.sh $PWD/outputs/step0_diverse step0div
echo "[$(ts)] match.pd rules"
python -m Fuzz4All.huf_saem.phase1_matchpd_targets --info $G/cov_step0div_gcc.info --out /tmp/s0div_targets.jsonl \
  --compare step0_old=$G/cov_step0_gcc.info step0_new=$G/cov_step0div_gcc.info | tail -2
echo "[$(ts)] areas"
python $G/analyze_gaps.py step0_old=$G/cov_step0_gcc.info step0_new=$G/cov_step0div_gcc.info | sed -n '1,25p'
echo "[$(ts)] REGEN DONE"
