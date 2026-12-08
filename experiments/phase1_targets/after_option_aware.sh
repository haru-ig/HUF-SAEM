#!/bin/bash
# Option-aware arm: coverage with each program's own options and at plain -O2,
# then compare against the v2 control. The two collects share the gcda
# counters, so they run sequentially.
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
G=experiments/gap_analysis
bash $G/collect.sh $PWD/outputs/option_aware_run1 optaware
COLLECT_IGNORE_OPTIONS=1 bash $G/collect.sh $PWD/outputs/option_aware_run1 optaware_O2
for arm in optaware optaware_O2; do
  echo "=== $arm: rules vs v2 control ==="
  python3 experiments/phase1_targets/compare_pilot.py $G/cov_${arm}_gcc.info $G/cov_v2control_gcc.info $G/cov_phase2_10k_gcc.info /dev/null 2>/dev/null | sed -n 1,7p
done
echo "=== areas ==="
python3 $G/analyze_gaps.py v2control=$G/cov_v2control_gcc.info optaware=$G/cov_optaware_gcc.info optaware_O2=$G/cov_optaware_O2_gcc.info | sed -n 3,24p
echo "OPTION-AWARE ANALYSIS DONE"
