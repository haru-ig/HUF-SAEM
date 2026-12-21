#!/usr/bin/env bash
# FINAL EXPERIMENT: one complete run of the first-time pipeline v2, everything in
# <output_dir> of the run file (final_experiment_<k>/, same layout as run 1).
#
#   1. step 0 + breadth: 1500 plain programs (diverse generation)
#   2. step-0 coverage (collect.sh)        -> coverage/cov_step0_gcc.info
#   3. steps 1-4: targets, GPT-4o hints (plain, then option-aware), DeepSeek seeds
#   4. control extras: N = accepted targeted seeds, dedup vs the 1500
#   5. seed sets (1500 + N per arm)
#   6. HUF-SAEM arm, then control arm (sequential: one GPU, own time axis)
#   7. coverage curves (own options; last point = final) + plain -O2 coverage
#   8. results.txt: coverage, match.pd rules, areas, wrong_code counts
#
# usage: [START_STAGE=5] run_one.sh config/final_experiment/run_<k>.yaml
#   START_STAGE=5 resumes a run whose stages 1-4 finished (arms/ must be empty)
set -uo pipefail
REPO=/home/ec2-user/HUF-SAEM; cd $REPO
source /opt/pytorch/bin/activate
RUNF="${1:?run file}"
val() { python -c "import yaml,sys; d=yaml.safe_load(open('$RUNF')); print(eval('d'+sys.argv[1]))" "$1"; }
K=$(val "['run']"); F=$REPO/$(val "['output_dir']"); SB=$(val "['seeds']['target_seed_base']")
G=$REPO/experiments/gap_analysis; M="python experiments/final/materialize.py $RUNF"
GEN="--batch_size 5 --model_name ollama/deepseek-coder-v2 --target g++"
ts() { date -u '+%F %T'; }
die() { echo "[$(ts)] RUN $K FAILED: $*"; exit 1; }
START=${START_STAGE:-1}
if [ "$START" -le 1 ]; then [ -e "$F/arms" ] && die "$F/arms already exists"
else [ -n "$(ls -A $F/arms 2>/dev/null)" ] && die "$F/arms not empty"; fi
mkdir -p $F/{configs,logs,coverage,step0_breadth,control_extras,steps1_4,seed_sets,arms}
cp -a $RUNF $F/configs/run.yaml
if [ "$START" -le 1 ]; then git -C $REPO rev-parse --short HEAD > $F/configs/code_commit.txt
else echo "stages $START-8: $(git -C $REPO rev-parse --short HEAD)" >> $F/configs/code_commit.txt; fi
echo "[$(ts)] RUN $K start (stage $START) -> $F"

if [ "$START" -le 4 ]; then

# 1. step 0 + breadth -------------------------------------------------------- #
C=$($M step0_breadth)
echo "[$(ts)] step 0 + breadth: generate 1500"
python Fuzz4All/fuzz.py --config $C main_with_config --folder $F/step0_breadth/corpus_1500 $GEN \
  > $F/logs/step0_breadth.log 2>&1
n=$(ls $F/step0_breadth/corpus_1500/*.fuzz | wc -l); echo "[$(ts)]   generated $n"
[ "$n" -ge 1500 ] || die "step 0 + breadth incomplete ($n)"
mkdir -p $F/step0_breadth/step0 $F/step0_breadth/breadth
for i in $(seq 0 499); do ln -sfn ../corpus_1500/$i.fuzz $F/step0_breadth/step0/$i.fuzz; done
for i in $(seq 0 999); do ln -sfn ../corpus_1500/$((500+i)).fuzz $F/step0_breadth/breadth/$i.fuzz; done
python experiments/step0_diverse/pilot_metrics.py step0=$F/step0_breadth/step0 breadth=$F/step0_breadth/breadth \
  > $F/logs/metrics_step0_breadth.txt 2>&1

# 2. step-0 coverage --------------------------------------------------------- #
echo "[$(ts)] step-0 coverage"
bash $G/collect.sh $F/step0_breadth/step0 fe${K}_step0 > $F/logs/coverage_step0.log 2>&1
for x in gcc raw; do cp $G/cov_fe${K}_step0_$x.info $F/coverage/cov_step0_$x.info; done
grep -E "lines|branches" $F/logs/coverage_step0.log | sed 's/^/  /'

# 3. steps 1-4 ---------------------------------------------------------------- #
D=$F/steps1_4; INFO=$F/coverage/cov_step0_gcc.info
echo "[$(ts)] step 1: targets"
python -m Fuzz4All.huf_saem.phase1_matchpd_targets --info $INFO --out $D/matchpd_targets.jsonl > $F/logs/step1.log 2>&1
python -m Fuzz4All.huf_saem.phase1_function_targets --info $INFO --out $D/function_targets.jsonl >> $F/logs/step1.log 2>&1
python -m Fuzz4All.huf_saem.phase1_function_targets --info $INFO --out $D/gated_targets.jsonl --kinds gated >> $F/logs/step1.log 2>&1
wc -l $D/*_targets.jsonl | sed 's/^/  /'
H="python -m Fuzz4All.huf_saem.phase1_target_hints"
echo "[$(ts)] steps 2-3: hints"
( $H --targets $D/matchpd_targets.jsonl --out $D/matchpd_hints.jsonl > $F/logs/hints_matchpd.log 2>&1
  $H --targets $D/matchpd_targets.jsonl --out $D/matchpd_hints_opt.jsonl --option-aware \
     --only-failed $D/matchpd_hints.jsonl > $F/logs/opthints_matchpd.log 2>&1 ) &
( $H --targets $D/function_targets.jsonl --out $D/function_hints.jsonl > $F/logs/hints_function.log 2>&1
  $H --targets $D/function_targets.jsonl --out $D/function_hints_opt.jsonl --option-aware \
     --only-failed $D/function_hints.jsonl > $F/logs/opthints_function.log 2>&1 ) &
( $H --targets $D/gated_targets.jsonl --out $D/gated_hints_opt.jsonl --option-aware \
     > $F/logs/opthints_gated.log 2>&1 ) &
wait
for f in $D/*_hints*.jsonl; do
  python -c "
import json,sys; h=[json.loads(l) for l in open(sys.argv[1]) if l.strip()]
print(f'  {sys.argv[1].split(\"/\")[-1]}: {len(h)} hints, triggerable {sum(x.get(\"triggerable\",False) for x in h)}, validated {sum(x.get(\"validated\",False) for x in h)}, errors {sum(\"error\" in x for x in h)}')" $f
done
echo "[$(ts)] step 4: seeds (seed base $SB)"
python experiments/phase1_targets/build_target_seeds.py \
  --targets $D/matchpd_targets.jsonl $D/function_targets.jsonl $D/gated_targets.jsonl \
  --hints $D/matchpd_hints.jsonl $D/matchpd_hints_opt.jsonl $D/function_hints.jsonl \
          $D/function_hints_opt.jsonl $D/gated_hints_opt.jsonl \
  --out $D/target_seeds --combined /tmp/fe${K}_combined_unused --seed-base $SB > $F/logs/step4.log 2>&1 \
  || die "step 4"
N=$(python -c "import json;print(sum(1 for l in open('$D/target_seeds/manifest.jsonl') if json.loads(l).get('accepted')))")
python -c "
import json,collections; r=[json.loads(l) for l in open('$D/target_seeds/manifest.jsonl')]
print('  accepted by kind:', dict(collections.Counter(x['src'].split('/')[0] for x in r if x.get('accepted'))))"
echo "[$(ts)]   accepted targeted seeds: $N"
[ "$N" -gt 0 ] || die "no targeted seeds"

# 4. control extras ----------------------------------------------------------- #
C=$($M control_extra $N)
echo "[$(ts)] control extras: generate $N"
python Fuzz4All/fuzz.py --config $C main_with_config --folder $F/control_extras/corpus $GEN \
  > $F/logs/control_extras.log 2>&1
n=$(ls $F/control_extras/corpus/*.fuzz | wc -l); echo "[$(ts)]   generated $n"
[ "$n" -ge "$N" ] || die "control extras incomplete ($n of $N)"
grep -h "preloaded" $F/control_extras/corpus/log.txt | sed 's/^/  /'
python experiments/step0_diverse/pilot_metrics.py ctlextra=$F/control_extras/corpus > $F/logs/metrics_control_extras.txt 2>&1

fi  # stages 1-4

# 5. seed sets ------------------------------------------------------------------ #
python experiments/first_time/build_seed_sets.py --run-dir $F | sed 's/^/  /' || die "seed sets"

# 6. arms ------------------------------------------------------------------------ #
for arm in hufsaem control; do
  C=$($M $arm)
  t0=$(date +%s); echo "$arm start $t0" >> $F/logs/arm_times.txt
  echo "[$(ts)] ARM $arm start"
  python Fuzz4All/fuzz.py --config $C main_with_config --folder $F/arms/$arm $GEN > $F/logs/arm_$arm.log 2>&1
  rc=$?; t1=$(date +%s); echo "$arm end $t1" >> $F/logs/arm_times.txt
  echo "[$(ts)] ARM $arm exit=$rc inputs=$(ls $F/arms/$arm/*.fuzz 2>/dev/null | wc -l) hours=$(python -c "print(round(($t1-$t0)/3600,1))")"
done

# 7. coverage --------------------------------------------------------------------- #
for arm in hufsaem control; do
  t0=$(awk -v a=$arm '$1==a && $2=="start"{print $3}' $F/logs/arm_times.txt)
  echo "[$(ts)] coverage curve $arm (own options)"
  bash experiments/final/coverage_curve.sh $F/arms/$arm $F/coverage/$arm $t0 > $F/logs/curve_$arm.log 2>&1
  tail -2 $F/logs/curve_$arm.log | head -1 | sed 's/^/  /'
  echo "[$(ts)] coverage $arm (plain -O2)"
  COLLECT_IGNORE_OPTIONS=1 bash $G/collect.sh $F/arms/$arm fe${K}_${arm}_O2 > $F/logs/coverage_${arm}_O2.log 2>&1
  for x in gcc raw; do cp $G/cov_fe${K}_${arm}_O2_$x.info $F/coverage/${arm}_O2_$x.info; done
done

# 8. results ---------------------------------------------------------------------- #
bash experiments/final/summarize_run.sh $F > $F/results.txt 2>&1
cat $F/results.txt
echo "[$(ts)] RUN $K DONE"
