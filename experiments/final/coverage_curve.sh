#!/usr/bin/env bash
# Coverage curve of one fuzzing corpus: cumulative GCC coverage after the first k
# inputs, for k at checkpoints, plus the wall-clock time at which input k was
# produced. One pass gives both curves (vs #inputs, vs time); the last point is
# the final coverage, identical in method to collect.sh (same instrumented GCC,
# flags, per-program `// huf-options:`, lcov filtering).
#
# Inputs are compiled in generation order (N.fuzz), 6-way in parallel WITHIN a
# chunk between two checkpoints; gcov counters are reset once and accumulate.
#
# usage: coverage_curve.sh <corpus_dir> <out_prefix> <t0_epoch> [checkpoints...]
#   t0_epoch      when the arm started (elapsed_sec = mtime(input k-1) - t0)
#   checkpoints   default: 10 25 50 100 250 500 1000 1500 ... (every 500) + last
# -> <out_prefix>_curve.csv, <out_prefix>_gcc.info (final), <out_prefix>_compile.txt
set -uo pipefail
DIR="${1:?corpus}"; PFX="${2:?out_prefix}"; T0="${3:?t0_epoch}"; shift 3
PREFIX=/home/ec2-user/gcc-cov; BUILD=/home/ec2-user/gcc-cov-build; SRC=/home/ec2-user/gcc-cov-src
GXX="$PREFIX/bin/g++"; GCOV=/usr/bin/gcov
LCOV_OPTS="--ignore-errors gcov,source,mismatch,unused,empty,negative,unsupported --rc geninfo_unexecuted_blocks=1 --rc branch_coverage=1"
ts() { date -u '+%F %T'; }
TMP=$(mktemp -d /tmp/curve_XXXX)
N=$(ls "$DIR"/*.fuzz | wc -l)
# path<TAB>options, in generation order
( cd /home/ec2-user/HUF-SAEM && /opt/pytorch/bin/python -m Fuzz4All.huf_saem.options "$DIR" ) \
  | awk -F'\t' '{n=$1; sub(/.*\//,"",n); sub(/\.fuzz$/,"",n); print n"\t"$0}' | sort -n -k1,1 | cut -f2- > "$TMP/jobs.txt"
[ "$(wc -l < "$TMP/jobs.txt")" -eq "$N" ] || { echo "job list size mismatch"; exit 1; }
if [ $# -gt 0 ]; then CPS="$*"; else
  CPS="10 25 50 100 250"; for ((c=500; c<N; c+=500)); do CPS="$CPS $c"; done; fi
CPS="$CPS $N"
echo "[$(ts)] $DIR: $N inputs, checkpoints: $CPS"
( cd "$BUILD" && find . -name '*.gcda' -delete )
echo "index,elapsed_sec,lines_hit,lines_total,lines_pct,branches_hit,branches_total,branches_pct,compiled_ok" > "${PFX}_curve.csv"
: > "${PFX}_compile.txt"
prev=0
for cp in $CPS; do
  [ "$cp" -le "$prev" ] && continue; [ "$cp" -gt "$N" ] && cp=$N
  sed -n "$((prev+1)),${cp}p" "$TMP/jobs.txt" \
    | xargs -P 6 -d '\n' -I{} bash -c 'IFS=$'"'"'\t'"'"' read -r f o <<< "{}"; timeout 60 '"$GXX"' -x c++ -std=c++23 -O2 $o -c "$f" -o /tmp/curve_obj_$$.o >/dev/null 2>&1 && echo "OK $f" || echo "FAIL $f"' >> "${PFX}_compile.txt"
  rm -f /tmp/curve_obj_*.o
  lcov --gcov-tool "$GCOV" --capture --directory "$BUILD" $LCOV_OPTS --output-file "$TMP/raw.info" >/dev/null 2>&1
  lcov $LCOV_OPTS --extract "$TMP/raw.info" "$SRC/gcc/*" "$BUILD/gcc/*" --output-file "$TMP/gcc.info" >/dev/null 2>&1
  S=$(lcov $LCOV_OPTS --summary "$TMP/gcc.info" 2>&1)
  L=$(echo "$S" | grep 'lines\.' | sed -E 's/.*: ([0-9.]+)% \(([0-9]+) of ([0-9]+).*/\2,\3,\1/')
  B=$(echo "$S" | grep 'branches\.' | sed -E 's/.*: ([0-9.]+)% \(([0-9]+) of ([0-9]+).*/\2,\3,\1/')
  last=$(sed -n "${cp}p" "$TMP/jobs.txt" | cut -f1)
  el=$(( $(stat -c %Y "$last") - T0 ))
  ok=$(grep -c '^OK' "${PFX}_compile.txt")
  echo "$cp,$el,$L,$B,$ok" >> "${PFX}_curve.csv"
  echo "[$(ts)]   k=$cp  t=${el}s  lines $L  branches $B"
  prev=$cp
done
cp "$TMP/gcc.info" "${PFX}_gcc.info"
rm -rf "$TMP"
echo "[$(ts)] CURVE DONE ${PFX}_curve.csv"
