#!/usr/bin/env bash
# After the Fuzz4All-only arm: does autoprompting change coverage of the plain
# prefix? Compare, at equal input counts, Fuzz4All-only (autoprompted) vs the
# bare-prompt plain programs used as breadth seeds in HUF-SAEM / control.
#   500 : F4A 0..499   vs step-0 (already measured: cov_step0)
#  1500 : F4A 0..1499  vs step-0 + breadth (500 + 1000)
# Coverage at -O2 with collect.sh (neither corpus carries options).
set -uo pipefail
cd /home/ec2-user/HUF-SAEM
source /opt/pytorch/bin/activate
D=experiments/first_time/prefix_cmp; G=experiments/gap_analysis
ts() { date -u '+%F %T'; }
rm -rf $D; mkdir -p $D/f4a_500 $D/f4a_1500 $D/bare_1500
for i in $(seq 0 1499); do
  [ $i -lt 500 ] && ln -s $PWD/outputs/first_time_fuzz4all/$i.fuzz $D/f4a_500/$i.fuzz
  ln -s $PWD/outputs/first_time_fuzz4all/$i.fuzz $D/f4a_1500/$i.fuzz
done
for i in $(seq 0 499); do ln -s $PWD/outputs/step0_reference/$i.fuzz $D/bare_1500/$i.fuzz; done
for i in $(seq 0 999); do ln -s $PWD/outputs/step5_breadth/$i.fuzz $D/bare_1500/$((500+i)).fuzz; done
echo "[$(ts)] files: f4a_500=$(ls $D/f4a_500 | wc -l) f4a_1500=$(ls $D/f4a_1500 | wc -l) bare_1500=$(ls $D/bare_1500 | wc -l)"
for c in f4a_500 f4a_1500 bare_1500; do
  echo "[$(ts)] coverage $c"; bash $G/collect.sh $PWD/$D/$c pc_$c
done
echo "[$(ts)] match.pd rules"
python -m Fuzz4All.huf_saem.phase1_matchpd_targets --info $G/cov_step0_gcc.info --out /tmp/pc_targets.jsonl \
  --compare bare_500=$G/cov_step0_gcc.info f4a_500=$G/cov_pc_f4a_500_gcc.info \
            bare_1500=$G/cov_pc_bare_1500_gcc.info f4a_1500=$G/cov_pc_f4a_1500_gcc.info | tail -4
echo "[$(ts)] areas"
python $G/analyze_gaps.py bare_500=$G/cov_step0_gcc.info f4a_500=$G/cov_pc_f4a_500_gcc.info \
  bare_1500=$G/cov_pc_bare_1500_gcc.info f4a_1500=$G/cov_pc_f4a_1500_gcc.info | sed -n '1,25p'
echo "[$(ts)] Fuzz4All-only arm: $(ls outputs/first_time_fuzz4all/*.fuzz | wc -l) inputs, wrong_code=$(ls outputs/first_time_fuzz4all/bugs_found/wrong_code 2>/dev/null | wc -l)"
echo "[$(ts)] PREFIX COMPARISON DONE"
