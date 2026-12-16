#!/usr/bin/env bash
# First-time pipeline v2, step 5: control extras (N = accepted targeted seeds),
# seed sets, HUF-SAEM arm, then control arm (sequential: one GPU, and the time
# axis must not be shared), then coverage of both. Log: experiments/first_time_v2/step5.log
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
D=experiments/first_time_v2; G=experiments/gap_analysis
ts() { date -u '+%F %T'; }
N=$(python -c "import json;print(sum(1 for l in open('$D/target_seeds/manifest.jsonl') if json.loads(l).get('accepted')))")
echo "[$(ts)] accepted targeted seeds: $N"
grep -q "num: $N\$" config/cpp_step5_control_extra_diverse.yaml || { echo "extras config num != $N"; exit 1; }

echo "[$(ts)] control extras ($N, diverse generation, dedup vs the 1500)"
python Fuzz4All/fuzz.py --config config/cpp_step5_control_extra_diverse.yaml main_with_config \
  --folder outputs/step5_control_extra_diverse --batch_size 5 --model_name ollama/deepseek-coder-v2 \
  --target g++ > outputs/step5_control_extra_diverse.log 2>&1
n=$(ls outputs/step5_control_extra_diverse/*.fuzz | wc -l); echo "[$(ts)] extras generated: $n"
[ "$n" -ge "$N" ] || { echo "extras incomplete"; exit 1; }
grep -h "Diverse\|preload" outputs/step5_control_extra_diverse/log.txt | head -3
python - <<'P'
import json, collections
rows = [json.loads(l) for l in open("outputs/step5_control_extra_diverse/diverse_log.jsonl")]
print("  strategy:", dict(collections.Counter(r["strategy"] for r in rows)),
      " retries:", dict(collections.Counter(r["attempt"] for r in rows)), " dup left:", sum(1 for r in rows if r["dup"]))
P
python $D/../step0_diverse/pilot_metrics.py ctlextra_v2=outputs/step5_control_extra_diverse

echo "[$(ts)] build seed sets"
python experiments/first_time/build_seed_sets.py --v2 || { echo "seed sets FAILED"; exit 1; }

run_arm() {  # name config
  echo "[$(ts)] ARM $1 start"
  python Fuzz4All/fuzz.py --config "$2" main_with_config --folder outputs/first_time_v2_$1 \
    --batch_size 5 --model_name ollama/deepseek-coder-v2 --target g++ > outputs/first_time_v2_$1.log 2>&1
  echo "[$(ts)] ARM $1 exit=$? files=$(ls outputs/first_time_v2_$1/*.fuzz 2>/dev/null | wc -l)"
}
run_arm hufsaem config/cpp_first_time_v2_hufsaem.yaml
run_arm control config/cpp_first_time_v2_control.yaml
for a in hufsaem control; do
  echo "[$(ts)] coverage $a (own options)"
  bash $G/collect.sh $PWD/outputs/first_time_v2_$a ftv2_$a
  echo "[$(ts)] coverage $a (plain -O2)"
  COLLECT_IGNORE_OPTIONS=1 bash $G/collect.sh $PWD/outputs/first_time_v2_$a ftv2_${a}_O2
done
echo "[$(ts)] match.pd rules"
python -m Fuzz4All.huf_saem.phase1_matchpd_targets --info $G/cov_step0div_gcc.info --out /tmp/ftv2_targets.jsonl \
  --compare v2_hufsaem=$G/cov_ftv2_hufsaem_gcc.info v2_control=$G/cov_ftv2_control_gcc.info \
            v1_hufsaem=$G/cov_ft_hufsaem_gcc.info v1_control=$G/cov_ft_control_gcc.info | tail -4
echo "[$(ts)] areas"
python $G/analyze_gaps.py v2_hufsaem=$G/cov_ftv2_hufsaem_gcc.info v2_control=$G/cov_ftv2_control_gcc.info \
  v1_hufsaem=$G/cov_ft_hufsaem_gcc.info v1_control=$G/cov_ft_control_gcc.info | sed -n '1,25p'
for a in hufsaem control; do
  echo "  $a bugs: $(find outputs/first_time_v2_$a/bugs_found -type f 2>/dev/null | wc -l) files;" \
       "$(ls outputs/first_time_v2_$a/bugs_found 2>/dev/null | tr '\n' ' ')"
done
echo "[$(ts)] STEP 5 DONE"
