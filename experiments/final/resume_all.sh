#!/usr/bin/env bash
# FINAL EXPERIMENT resume driver (after run 3 crashed at stage 5 on 2026-12-20):
# run 3 from stage 5 (seed sets), then runs 4 and 5 in full. Stops at the first
# failure. Log: experiments/final/resume_all.log (tmux session `final`).
set -uo pipefail
REPO=/home/ec2-user/HUF-SAEM; cd $REPO
ts() { date -u '+%F %T'; }
START_STAGE=5 bash experiments/final/run_one.sh config/final_experiment/run_3.yaml \
  || { echo "[$(ts)] STOP after run 3 failed"; exit 1; }
for k in 4 5; do
  bash experiments/final/run_one.sh config/final_experiment/run_$k.yaml || { echo "[$(ts)] STOP after run $k failed"; exit 1; }
done
echo "[$(ts)] ALL RUNS DONE"
