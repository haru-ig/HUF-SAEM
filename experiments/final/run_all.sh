#!/usr/bin/env bash
# FINAL EXPERIMENT driver: run 1's curves + results (run 1 = v2, already fuzzed and
# copied to final_experiment_1/), then runs 2..5 back to back. Stops at the first
# failed run. Log: experiments/final/run_all.log (tmux session `final`).
set -uo pipefail
REPO=/home/ec2-user/HUF-SAEM; cd $REPO
source /opt/pytorch/bin/activate
ts() { date -u '+%F %T'; }
F1=$REPO/final_experiment_1
echo "[$(ts)] RUN 1: curves + results"
cp -a config/final_experiment/run_1.yaml $F1/configs/run.yaml
echo 07ecb89 > $F1/configs/code_commit.txt
if [ ! -s $F1/logs/arm_times.txt ]; then   # from the v2 step-5 log
  h0=$(date -d "$(grep 'ARM hufsaem start' $F1/logs/step5.log | cut -c2-20) UTC" +%s)
  h1=$(date -d "$(grep 'ARM hufsaem exit' $F1/logs/step5.log | cut -c2-20) UTC" +%s)
  c1=$(date -d "$(grep 'ARM control exit' $F1/logs/step5.log | cut -c2-20) UTC" +%s)
  printf "hufsaem start %s\nhufsaem end %s\ncontrol start %s\ncontrol end %s\n" $h0 $h1 $h1 $c1 > $F1/logs/arm_times.txt
fi
for arm in hufsaem control; do
  for x in gcc raw; do cp -a $F1/coverage/cov_ftv2_${arm}_O2_$x.info $F1/coverage/${arm}_O2_$x.info; done
  t0=$(awk -v a=$arm '$1==a && $2=="start"{print $3}' $F1/logs/arm_times.txt)
  echo "[$(ts)]   curve $arm"
  bash experiments/final/coverage_curve.sh $F1/arms/$arm $F1/coverage/$arm $t0 > $F1/logs/curve_$arm.log 2>&1
  tail -2 $F1/logs/curve_$arm.log | head -1
done
bash experiments/final/summarize_run.sh $F1 > $F1/results.txt 2>&1; head -12 $F1/results.txt
for k in 2 3 4 5; do
  bash experiments/final/run_one.sh config/final_experiment/run_$k.yaml || { echo "[$(ts)] STOP after run $k failed"; exit 1; }
done
echo "[$(ts)] ALL RUNS DONE"
