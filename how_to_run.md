# How to Run HUF-SAEM

This file is the command and configuration reference. `README.md` explains what the
fuzzer is, how the pipeline works, and the final-experiment results. `CLAUDE.md` has
the full environment setup.

Contents:
1. Prerequisites
2. The fuzzing command
3. Running the whole pipeline (final-experiment driver)
4. Running the steps by hand
5. Configuration reference: `diverse_generation`, Phase 2 mutation and options, oracle
6. Measuring coverage
7. Combining runs and triaging reports
8. Other phases (not part of the evaluated configuration)

---

## 1. Prerequisites

```bash
source /opt/pytorch/bin/activate                    # Python env of the AWS DL AMI
pip install -r requirements.txt && pip install -e .
sudo dnf install -y gcc gcc-c++ gcc14 gcc14-c++ clang lcov
sudo dnf install -y libasan8 libubsan               # sanitizer runtimes for gcc14-g++ (oracle UB gate)
ollama pull deepseek-coder-v2                       # generation / mutation LLM
export OPENAI_API_KEY=sk-...                        # GPT-4o: hints (steps 2-3)
```

Steps 0–4 and all coverage measurements also need the **coverage-instrumented GCC**.
`README.md` gives the build commands. The scripts expect these paths:

| Path | What |
|---|---|
| `/home/ec2-user/gcc-cov/bin/g++` | instrumented compiler (GCC 14.3.1, `--enable-coverage=opt`) |
| `/home/ec2-user/gcc-cov-build` | build tree; its `.gcda` counters are reset and read |
| `/home/ec2-user/gcc-cov-src` | source tree; match.pd and the tree-sitter targets are read from here |

`gcc14-g++` (14.2.1 on Amazon Linux 2023) is the compiler under test: the oracle and
the seed checks use it.

---

## 2. The fuzzing command

Every campaign, whether HUF-SAEM, control or vanilla Fuzz4All, uses the same
command. The config file decides what runs.

```bash
python Fuzz4All/fuzz.py --config <config.yaml> main_with_config \
    --folder outputs/<run_name> \
    --batch_size 5 \
    --model_name ollama/deepseek-coder-v2 \
    --target g++
```

- **No `huf_saem:` block:** a config without one runs as vanilla Fuzz4All.
- **`fuzzing.diverse_generation`:** replaces Fuzz4All's generation loop (section 5.1).
- **`huf_saem.phase2`:** turns on seeds plus mutation (section 5.2).
- **`oracle:`:** turns on differential testing (section 5.3).

Outputs in `<folder>`:
- `N.fuzz`: generated programs, in order. Programs can start with `// huf-options: ...`.
- `log.txt`, `log_generation.txt`, `log_validation.txt`
- `phase2_provenance.jsonl`: one entry per output: seed or mutant, operator, parent,
  root seed, similarity to the parent, validation result.
- `phase2_stats.json`
- `phase2_rejected.jsonl`
- `bugs_found/<kind>/<hash>/`: oracle findings.

Configs used by the final experiment (templates; per-run copies are generated):

| Config | Stage |
|---|---|
| `config/cpp_step0_breadth_diverse.yaml` | step 0 + breadth: 1,500 plain programs, diverse generation, everything else off |
| `config/cpp_step5_control_extra_diverse.yaml` | the control arm's extra plain programs (deduplicated against the 1,500) |
| `config/cpp_first_time_v2_hufsaem.yaml` | HUF-SAEM arm: seed set incl. targeted seeds, Phase 2 mutation, option hints, oracle |
| `config/cpp_first_time_v2_control.yaml` | control arm: identical, except plain extras instead of targeted seeds and no option hints |

---

## 3. Running the whole pipeline (final-experiment driver)

One **run file** describes one complete run. These are
`config/final_experiment/run_{1..5}.yaml`:

```yaml
run: 2
output_dir: final_experiment_2
seeds:
  step0_breadth: 20261416     # diverse_generation.seed for step 0 + breadth
  control_extra: 20261417     # diverse_generation.seed for the control extras
  target_seed_base: 2000000   # added to DeepSeek sampling seeds in step 4
  phase2_rng: 2               # huf_saem.phase2.rng_seed, both arms
budget: {num_inputs: 10000, total_hours: 48}   # stop at 10k inputs; hours = safety cap
step0_breadth: {num_programs: 1500, num_step0: 500}
control_extras: auto          # = number of accepted targeted seeds
templates: {step0_breadth: ..., control_extra: ..., hufsaem: ..., control: ...}
```

To make a new run, copy a run file and change `run`, `output_dir` and the seeds.
`experiments/final/materialize.py` turns the run file into the four stage configs in
`<output_dir>/configs/`. Edit the run file, not the generated configs.

Start a run. A run takes about 45 h, so use tmux:

```bash
tmux new -s final 'bash experiments/final/run_one.sh config/final_experiment/run_6.yaml 2>&1 | tee run6.log'
```

`run_one.sh` runs these stages and stops with `RUN k FAILED: <stage>` at the first
error:

| Stage | What | Time |
|---|---|---|
| 1 | step 0 + breadth: generate 1,500 programs; 0–499 = step 0, 500–1499 = breadth | ~3 h |
| 2 | step-0 coverage (`collect.sh`) | ~10 min |
| 3 | steps 1–4: targets, GPT-4o hints (plain, then option-aware), DeepSeek targeted seeds | ~1 h |
| 4 | control extras: as many plain programs as there are accepted targeted seeds | ~1 h |
| 5 | seed sets: 1,500 shared + N arm-specific, per arm | seconds |
| 6 | HUF-SAEM arm, then control arm (one at a time: one GPU, each arm has its own time axis) | ~15 h + ~17.5 h |
| 7 | coverage curves (own options) + plain `-O2` coverage, per arm | ~7 h |
| 8 | `results.txt`: coverage, match.pd rules, coverage per GCC area, oracle report counts | seconds |

- **Resume:** if a run fails after stage 4, restart it from the seed sets with
  `START_STAGE=5 bash experiments/final/run_one.sh <run file>`. Without
  `START_STAGE`, the script refuses to run if `<output_dir>/arms` already exists.
- **Chaining runs:** `experiments/final/run_all.sh` and `resume_all.sh` show how runs
  were run back to back. Don't edit a driver script while it is running: bash reads
  it lazily.

Output layout of `final_experiment_k/`:
- `configs/`: `run.yaml`, the generated stage configs, `code_commit.txt`
- `step0_breadth/{corpus_1500,step0,breadth}`
- `steps1_4/`: targets, hints, `target_seeds/`
- `control_extras/corpus`
- `seed_sets/seeds_{hufsaem,control}`
- `arms/{hufsaem,control}`: the fuzzing outputs
- `coverage/{arm}_curve.csv`, `{arm}_gcc.info`, `{arm}_O2_gcc.info`
- `logs/`, including `arm_times.txt`
- `results.txt`

---

## 4. Running the steps by hand

These are the same commands `run_one.sh` runs, shown with run-folder paths (`$F`).
`INFO` is the step-0 coverage file.

**Step 0 + breadth.** Generate the plain programs, then measure step-0 coverage:

```bash
python Fuzz4All/fuzz.py --config config/cpp_step0_breadth_diverse.yaml main_with_config \
    --folder $F/step0_breadth/corpus_1500 --batch_size 5 \
    --model_name ollama/deepseek-coder-v2 --target g++
# first 500 = step 0 (symlinked into $F/step0_breadth/step0), the rest = breadth
bash experiments/gap_analysis/collect.sh $F/step0_breadth/step0 my_step0
#   -> experiments/gap_analysis/cov_my_step0_gcc.info   (= INFO)
```

**Step 1: targets** from the step-0 coverage:

```bash
python -m Fuzz4All.huf_saem.phase1_matchpd_targets  --info $INFO --out $D/matchpd_targets.jsonl
python -m Fuzz4All.huf_saem.phase1_function_targets --info $INFO --out $D/function_targets.jsonl
python -m Fuzz4All.huf_saem.phase1_function_targets --info $INFO --out $D/gated_targets.jsonl --kinds gated
```

**Steps 2–3: hints.** GPT-4o proposes the hints and the instrumented GCC validates
them. Answers are cached, so a re-run costs nothing.

```bash
H="python -m Fuzz4All.huf_saem.phase1_target_hints"
$H --targets $D/matchpd_targets.jsonl  --out $D/matchpd_hints.jsonl
$H --targets $D/matchpd_targets.jsonl  --out $D/matchpd_hints_opt.jsonl  --option-aware --only-failed $D/matchpd_hints.jsonl
$H --targets $D/function_targets.jsonl --out $D/function_hints.jsonl
$H --targets $D/function_targets.jsonl --out $D/function_hints_opt.jsonl --option-aware --only-failed $D/function_hints.jsonl
$H --targets $D/gated_targets.jsonl    --out $D/gated_hints_opt.jsonl    --option-aware
```

The `--option-aware` pass asks GPT-4o for GCC options as well. It runs only on the
targets the plain pass could not trigger (`--only-failed`); gated targets always use
it.

**Step 4: targeted seeds.** A seed is kept only if it compiles, runs (exit 0, at most
5 s, prints output) and still hits its target.

```bash
python experiments/phase1_targets/build_target_seeds.py \
    --targets $D/matchpd_targets.jsonl $D/function_targets.jsonl $D/gated_targets.jsonl \
    --hints $D/matchpd_hints.jsonl $D/matchpd_hints_opt.jsonl $D/function_hints.jsonl \
            $D/function_hints_opt.jsonl $D/gated_hints_opt.jsonl \
    --out $D/target_seeds --combined /tmp/unused --seed-base 0
```

**Seed sets.** These are 1,500 shared seeds plus N arm-specific ones, written as
symlinks with a `manifest.jsonl` that Phase 2 reads in order. Byte-identical targeted
seeds are skipped.

```bash
python experiments/first_time/build_seed_sets.py --run-dir $F
```

**Arms.** Point `huf_saem.phase2.seed_manifest` / `seed_dir` at the seed sets (and,
for HUF-SAEM, `option_pool_hints` at the `*_hints_opt.jsonl` files), then run the
fuzzing command with each arm config.

---

## 5. Configuration reference

### 5.1 `fuzzing.diverse_generation` (step 0, control extras)

```yaml
fuzzing:
  no_input_prompt: true          # prompt = separator + input_hint only (no documentation); required for Ollama
  diverse_generation:
    enabled: true
    seed: 20261216               # RNG for focus rotation and strategy choice
    strategy_weights: {fresh: 0.6, directed: 0.25, combine: 0.15}
    min_pool: 5                  # directed/combine start once this many programs are accepted
    max_retries: 3               # regenerate a near-duplicate up to this many times
    near_dup_threshold: 0.8      # 5-gram Jaccard on identifier/literal-normalised tokens
    temperature: 1.0
    num_predict: 1024
    dedup_preload: [path/to/corpus]   # also reject duplicates of programs in these folders
```

Every prompt asks for a deterministic, UB-free program of at most about 80 lines that
prints its results. It also rotates a language-level focus: data structures ×
control flow × C++ features. GCC internals are never mentioned.
(`Fuzz4All/huf_saem/diverse_generation.py`)

### 5.2 `huf_saem.phase2`: seeds, mutation, options (step 5)

```yaml
huf_saem:
  phase2:
    enabled: true
    mode: regression_seeds       # seeds first, then LLM mutation (name is historical)
    seed_manifest: <seed set>/manifest.jsonl
    seed_dir: <seed set>/seeds
    seed_order: manifest         # run seeds in manifest order (default: shuffle)
    seed_classes: [run, compile]
    max_seed_bytes: 1000000
    mutate_ratio: 1.0            # after the seeds: share of outputs that are mutants
    parent_mutant_ratio: 0.5     # parent = earlier compiling mutant (vs a seed)
    operators: [retype, deepen, loops, merge, compute]
    max_similarity: 0.9          # drop mutants this similar to their parent ...
    retry_near_copies: true      # ... and retry once
    dedupe: true
    prompt_version: 2
    vary_sampling_seed: true
    rng_seed: 0
    log_rejected: true           # -> phase2_rejected.jsonl
    option_mutation_ratio: 0.3   # share of mutants that also get mutated GCC options
    max_options: 6
    option_pool_hints: [...]     # HUF-SAEM: *_hints_opt.jsonl (control: [])
    option_pool_extra: []        # extra options for the pool
```

**Option pool.** It is built from three sources, each option weighted by how often it
occurs:
- a base list: `-O1`, `-O3`, `-Os`, `-Og`, `-funroll-loops`, `-march=x86-64-v3`,
  `-mavx2`, `-g`, …
- the options the seeds carry
- for HUF-SAEM only, the options validated hints needed

Options must pass the allowlist in `Fuzz4All/huf_saem/options.py`. That means no
dump, plugin or output options and no `-std`. They must also produce binaries this
host can run.

**`// huf-options:` header.** A program's options are stored in its first line, for
example `// huf-options: -O3 -floop-nest-optimize`. Every stage reads that header:
validation, the oracle, coverage replay and the Phase 1 checks. So the options stay
with the program through copies and symlinks.

### 5.3 Bug oracle

**Crash detection is always on.** The compiler's own output is scanned for an
internal compiler error, a signal death, or a compile hang, regardless of exit status
(GCC exits 1 on a typical ICE, the same status as a syntax error). Hits are logged as
`has potential error!` in `log.txt`. This never changes what is generated.

**Differential execution is opt-in** via an `oracle:` block. This is the
final-experiment setting:

```yaml
oracle:
  enabled: true
  mode: differential          # or compile_only for crash detection alone
  compilers: [gcc14-g++]      # add clang++ for an independent reference (2x cost)
  opt_levels: ["-O0", "-O1", "-O2", "-O3"]
  std: c++23
  extra_flags: ["-w"]
  compile_timeout: 30
  hang_threshold: 20
  run_timeout: 5
  mem_limit_mb: 2048
  sanitize: true              # discard divergences caused by UB in the program
  sanitize_timeout: 20
  cross_compiler_reject_is_bug: false
  jobs: 4
  bug_dir: null               # defaults to <output_folder>/bugs_found
  pie: true                   # always build -fPIE -pie (determinism gate); default true
  warnings_gate: true         # gate 3; default true
  nondet_filter: true         # gate 2; default true
```

Each program is compiled under every (compiler, -O level) pair, using the program's
own `huf-options` too. Every binary is run against a **fixed deterministic input
stream**, and stdout and exit status are compared. With stdin closed,
`int n; std::cin >> n;` would leave `n` holding stack garbage that differs per `-O`
level, so real input matters.

A divergence must survive these gates, in order, before it is reported:

1. **Determinism.** The reference binary is run twice. Binaries are always built
   `-fPIE -pie` (`pie: true`, independent of `extra_flags`), so a printed address
   moves between runs and the program is dropped.
2. **Nondeterministic sources** (`nondet_filter: true`). This is a static check:
   - **Seeded RNG:** a program using `std::random_device`, `time()`, `getpid()` or
     `this_thread::get_id` is dropped.
   - **Timing:** for a program using clocks (`steady_clock`, `clock()`, …), lines
     that look like timings are masked and the outputs compared again. It is
     dropped only if that removes the divergence, so a real miscompile next to a
     timing print still gets reported.
3. **Compiler warnings** (`warnings_gate: true`). `-O2` with the program's options
   must not warn `-Wformat=` (printf type mismatch), `-Wreturn-local-addr`,
   `-Wdangling-pointer` or `-Wuninitialized` (including a member initialised from a
   later-declared member).
4. **UB.** The program is rebuilt with
   `-fsanitize=address,undefined,float-cast-overflow,pointer-subtract`
   (`ASAN_OPTIONS=detect_invalid_pointer_pairs=2`) at **-O0 and -O1**.
   - **Complaint:** any sanitizer report means the divergence is the program's
     fault.
   - **Timeout:** a sanitized run that times out is not evidence of a clean
     program. If every sanitized run times out, the verdict is `inconclusive`
     (not reported).
5. **Uninitialised reads.** The program is built with
   `-ftrivial-auto-var-init=zero` and `=pattern`, at -O0 and at -O1. A behaviour
   change means it read an uninitialised local. This needs GCC 12+.

Findings land in `<bug_dir>/<kind>/<hash>/` as `program.cpp`, `report.txt` and
`report.json`. Kinds: `ice`, `compiler_signal`, `compile_hang`, `wrong_code`,
`hang_divergence`, `reject_divergence`.

The oracle costs roughly 8 compiles and 5 program runs per input.

**Install the sanitizer runtimes.** GCC ships the `-fsanitize` flags but not the
runtime libraries. Without them the sanitizer build dies at load time
(`libasan.so.N` not found). The gate reads that as "no UB", so every divergence gets
reported. `libasan8` is the runtime for `gcc14-g++`.

**Validation against the final experiment.** Gates 2–5 and the PIE fix were added
after the triage (`final_experiment_summary/triage/SUMMARY.txt`). Replaying all 138
reports from the 5 runs through the updated oracle gave these results:

| | Before | After |
|---|---|---|
| Real GCC-bug reports (SCCP, Graphite) | 18 | **18** (all still `wrong_code`) |
| False positives | 120 | **17** |

The 17 that remain:
- **11:** libm vs compile-time folding (conforming; see below)
- **2:** `__builtin_object_size`
- **1 each:** struct padding bytes, a memory-dependent huge allocation, a
  strict-aliasing violation, and a pointer to a dead local VLA that
  `-Wdangling-pointer` misses

`tests/test_oracle_controls.py` pins each fixed class and both real bugs.

Note: before this change PIE was silently off in every run whose config set
`extra_flags`, which includes the final experiment. Gate counts are therefore not
directly comparable with earlier runs.

**Conforming divergences no gate can catch.** These have to be recognised during
triage:
- **Unspecified return magnitudes:** `strcmp` and `memcmp` return -15 at `-O0` but -1
  once folded.
- **libm vs compile-time MPFR folding:** `tanf`, `expl` and similar differ by about
  1 ulp.
- **Ordering:** unordered-container iteration order and `std::sort` stability.
- **`__builtin_object_size`:** returns "unknown" at `-O0` and an exact size once
  inlined.

**Re-checking an existing corpus without re-fuzzing:**

```bash
python tools/run_oracle.py outputs/<run> --opt-levels -O0 -O1 -O2 -O3 -j 6
```

- **Defaults:** the tool defaults to `gcc14-g++`.
- **Output:** artefacts go to `--out` (default `outputs/oracle_findings`). The run
  directory is never modified.
- **Exit status:** 1 when something was found.
- **Cross-compiler mode:** `--compilers g++ clang++` also catches bugs that are
  present at every `-O` level. It doubles the cost, and a divergence then no longer
  says which compiler is wrong.

---

## 6. Measuring coverage

All coverage numbers use the instrumented GCC (`cc1plus` + driver, 1,123,441 lines),
`-std=c++23 -O2 -c`, plus each program's own `huf-options`.

```bash
# final coverage of a corpus -> experiments/gap_analysis/cov_<label>_gcc.info
bash experiments/gap_analysis/collect.sh <corpus_dir> <label>
COLLECT_IGNORE_OPTIONS=1 bash experiments/gap_analysis/collect.sh <corpus_dir> <label>_O2   # every program at plain -O2

# coverage curve (vs #inputs and vs time, replayed from a saved corpus)
bash experiments/final/coverage_curve.sh <corpus_dir> <out_prefix> <t0_epoch> [checkpoints...]
#   -> <out_prefix>_curve.csv, <out_prefix>_gcc.info, <out_prefix>_compile.txt
```

- **One measurement at a time.** Both scripts reset the build tree's `.gcda`
  counters.
- **Curves:** inputs are replayed in generation order, with cumulative counters
  captured at each checkpoint. Time comes from file mtimes relative to the arm's
  start (`logs/arm_times.txt`).
- **Per-run reports:** `experiments/final/summarize_run.sh <run dir>` writes
  `results.txt`. It covers match.pd rules applied (out of 788) and coverage per GCC
  area: match.pd, x86 backend, RTL, C++ front end, the vectorizer, and the option-gated
  areas such as OpenMP, the sanitizers, LTO and Graphite.

---

## 7. Combining runs and triaging reports

```bash
python experiments/final/combine_runs.py [--runs 1 2 3 4 5] --out final_experiment_summary
python experiments/final/triage.py [--runs 2 3 4 5] [--jobs 6]
```

**`combine_runs.py`** uses only finished runs. It writes:
- `per_run.csv`
- `summary.txt`: median [min–max], difference, Vargha–Delaney A12, and the exact
  Mann–Whitney p (permutation test; exact with ties too)
- `coverage_vs_inputs.png` and `coverage_vs_time.png`: median with a min–max band

**`triage.py`** re-checks every oracle report:
- reproduction at `-O0` to `-O3`, plus 3 reruns
- ASan+UBSan+float-cast-overflow at `-O0` and `-O2`, and `_GLIBCXX_DEBUG`
- "latitude" flags: `-fwrapv`, `-fno-strict-aliasing`, `-fno-builtin`, …
- comparison with clang
- the oracle's own `-O1` sanitizer setting

It writes `final_experiment_summary/triage/triage.jsonl` and `triage_table.txt`. Anything it cannot
explain must be read by hand.

Caveat: its `_GLIBCXX_DEBUG` column flags any stderr line containing "error". A crash
such as `std::system_error` therefore shows up as a sanitizer hit, so check those by
hand.

**Confirmed bugs.** Reduced reproducers and Bugzilla drafts are in
`final_experiment_summary/triage/{sccp_bug,graphite_bug}/`.

---

## 8. Other phases (not part of the evaluated configuration)

These are still in the code and can be turned on in the `huf_saem:` block of a config
copied from `config/cpp_huf_saem.yaml`, where everything is off. The older configs
(`cpp_huf_saem_1phase_enabled.yaml`, `cpp_huf_saem_4phases_enabled.yaml`,
`cpp_huf_saem_phase2_regression_10k.yaml`, …) reproduce the earlier experiments.

```yaml
huf_saem:
  phase1:
    enabled: true          # original mode: tree-sitter scan -> constraints injected into the autoprompt
    source_dir: /home/ec2-user/gcc/gcc
  phase2:
    enabled: true
    mode: bug_report_mutators   # default when `mode` is absent: regex mutators synthesised from bug reports
  phase3:
    enabled: true          # cloze-masked seed preservation with evolutionary islands (ChromaDB)
    cloze_threshold: 0.30
  phase4:
    enabled: true          # gcov-driven constraint solving for reached-but-never-taken branches
    solver_interval: 100
```

- **Phase 1, original mode.** In our experiments it narrowed coverage. That led to the
  targeting redesign (steps 1–4), which is what the final experiment uses.
- **Phase 2 with GCC regression tests as seeds.** This uses `g++.dg` `pr*.C` and
  `torture/`. It needs the GCC source clone from setup step 5 and takes about 1 h on
  8 cores:
  ```bash
  python experiments/phase2_regression_seeds/extract_seeds.py -j 8
  # -> experiments/phase2_regression_seeds/{manifest.jsonl, seeds/, SUMMARY.txt}
  ```
  Then set `seed_manifest` / `seed_dir` to that folder. Seeds that already crash or
  miscompile the screening compiler are excluded by default (`exclude_known_bugs`).
  The final experiment deliberately uses no regression tests: it assumes a first-ever
  run.
- **Extra dependencies.** Phases 2 (GitHub ingestion) and 3 need
  `GITHUB_TOKEN=ghp_...` (optional), `chromadb` and `sentence-transformers` (all in
  `requirements.txt`).
- **Vanilla Fuzz4All.** Any config without a `huf_saem:` block (or with every phase
  `enabled: false`, as in `config/cpp_huf_saem.yaml`) runs as vanilla Fuzz4All.
