#!/bin/bash
# After the no-option-mutation ablation: measure it (own options and plain -O2)
# and compare with the option-aware arm and the v2 control.
cd /home/ec2-user/HUF-SAEM
while tmux has-session -t =nomutrun 2>/dev/null; do sleep 60; done
source /opt/pytorch/bin/activate
G=experiments/gap_analysis
bash $G/collect.sh $PWD/outputs/option_nomut_run1 optnomut
COLLECT_IGNORE_OPTIONS=1 bash $G/collect.sh $PWD/outputs/option_nomut_run1 optnomut_O2
for arm in optnomut optnomut_O2 optaware; do
  echo "=== $arm: rules vs v2 control ==="
  python3 experiments/phase1_targets/compare_pilot.py $G/cov_${arm}_gcc.info $G/cov_v2control_gcc.info $G/cov_phase2_10k_gcc.info /dev/null 2>/dev/null | sed -n 1,7p
done
echo "=== optaware vs optnomut (rules) ==="
python3 experiments/phase1_targets/compare_pilot.py $G/cov_optaware_gcc.info $G/cov_optnomut_gcc.info $G/cov_phase2_10k_gcc.info /dev/null 2>/dev/null | sed -n 1,7p
echo "=== areas ==="
python3 $G/analyze_gaps.py v2control=$G/cov_v2control_gcc.info nomut_O2=$G/cov_optnomut_O2_gcc.info nomut=$G/cov_optnomut_gcc.info optaware=$G/cov_optaware_gcc.info | sed -n 3,24p
echo "NOMUT ANALYSIS DONE"
