#!/usr/bin/env bash
# Step 5: build seed sets, then HUF-SAEM arm, then control arm (sequential:
# one GPU, and the time axis must not be shared), then coverage of both.
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
ts() { date -u '+%F %T'; }
run_arm() {  # name config
  echo "[$(ts)] ARM $1 start"
  python Fuzz4All/fuzz.py --config "$2" main_with_config --folder outputs/first_time_$1 \
    --batch_size 5 --model_name ollama/deepseek-coder-v2 --target g++ > outputs/first_time_$1.log 2>&1
  echo "[$(ts)] ARM $1 exit=$? files=$(ls outputs/first_time_$1/*.fuzz 2>/dev/null | wc -l)"
}
echo "[$(ts)] build seed sets"
python experiments/first_time/build_seed_sets.py || { echo "seed sets FAILED"; exit 1; }
run_arm hufsaem config/cpp_first_time_hufsaem.yaml
run_arm control config/cpp_first_time_control.yaml
for a in hufsaem control; do
  echo "[$(ts)] coverage $a (own options)"
  bash experiments/gap_analysis/collect.sh $PWD/outputs/first_time_$a ft_$a
  echo "[$(ts)] coverage $a (plain -O2)"
  COLLECT_IGNORE_OPTIONS=1 bash experiments/gap_analysis/collect.sh $PWD/outputs/first_time_$a ft_${a}_O2
done
echo "[$(ts)] STEP 5 DONE"
