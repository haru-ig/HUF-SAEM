#!/usr/bin/env bash
# Results of one final-experiment run folder -> stdout (run_one.sh writes it to results.txt).
# Needs coverage/{arm}_gcc.info (curve, own options), coverage/{arm}_O2_gcc.info,
# coverage/{arm}_curve.csv, logs/arm_times.txt.
set -uo pipefail
F="${1:?run folder}"; cd /home/ec2-user/HUF-SAEM; source /opt/pytorch/bin/activate
G=experiments/gap_analysis; C=$F/coverage
LCOV_OPTS="--ignore-errors gcov,source,mismatch,unused,empty,negative,unsupported --rc branch_coverage=1"
echo "FINAL EXPERIMENT — $(basename $F)   (generated $(date -u '+%F %T') UTC)"
echo
printf "%-28s %14s %14s\n" "" hufsaem control
row() { printf "%-28s %14s %14s\n" "$1" "$2" "$3"; }
for arm in hufsaem control; do
  t0=$(awk -v a=$arm '$1==a && $2=="start"{print $3}' $F/logs/arm_times.txt)
  t1=$(awk -v a=$arm '$1==a && $2=="end"{print $3}' $F/logs/arm_times.txt)
  eval "IN_$arm=$(ls $F/arms/$arm/*.fuzz | wc -l)"
  eval "H_$arm=$(python -c "print(round(($t1-$t0)/3600,1))")"
  for k in "" _O2; do
    S=$(lcov $LCOV_OPTS --summary $C/${arm}${k}_gcc.info 2>&1)
    eval "L${k}_$arm='$(echo "$S" | grep 'lines\.' | sed -E 's/.*: ([0-9.]+%).*/\1/')'"
    eval "B${k}_$arm='$(echo "$S" | grep 'branches\.' | sed -E 's/.*: ([0-9.]+%).*/\1/')'"
  done
  eval "W_$arm=$(ls $F/arms/$arm/bugs_found/wrong_code 2>/dev/null | wc -l)"
  eval "O_$arm=$(find $F/arms/$arm/bugs_found -mindepth 1 -maxdepth 1 -type d ! -name wrong_code 2>/dev/null | xargs -r -n1 basename | tr '\n' ' ')"
done
row "inputs" $IN_hufsaem $IN_control
row "hours" $H_hufsaem $H_control
row "lines, own options" $L_hufsaem $L_control
row "branches, own options" $B_hufsaem $B_control
row "lines, plain -O2" $L_O2_hufsaem $L_O2_control
row "branches, plain -O2" $B_O2_hufsaem $B_O2_control
row "wrong_code reports" $W_hufsaem $W_control
echo "other bug classes: hufsaem [${O_hufsaem:-none}] control [${O_control:-none}]"
echo
echo "match.pd transform rules applied:"
python -m Fuzz4All.huf_saem.phase1_matchpd_targets --info $C/hufsaem_gcc.info --out /tmp/summ_targets.jsonl \
  --compare hufsaem=$C/hufsaem_gcc.info control=$C/control_gcc.info \
            hufsaem_O2=$C/hufsaem_O2_gcc.info control_O2=$C/control_O2_gcc.info 2>/dev/null | tail -4
echo
python $G/analyze_gaps.py hufsaem=$C/hufsaem_gcc.info control=$C/control_gcc.info 2>/dev/null | sed -n '1,25p'
