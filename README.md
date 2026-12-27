# HUF-SAEM: Hybrid Universal Fuzzing with Source-Aware Autoprompting and LLM-Synthesized Evolutionary Mutators

HUF-SAEM is an LLM-based compiler fuzzer built on top of
[Fuzz4All](https://github.com/fuzz4all/fuzz4all). Fuzz4All generates test programs
from documentation alone, so it is a black-box fuzzer. HUF-SAEM adds a white-box
step: it measures which parts of the compiler a first corpus never reached, reads the
compiler's own source for those parts, and makes the LLMs write seed programs (and
compiler options) aimed at them. A mutation stage then evolves the seeds, and a
differential oracle checks every program for miscompilations.

The current evaluation targets **GCC (C++)**.

**Current status (2026-12):**
- The final experiment (5 independent runs) is complete. HUF-SAEM beats an
  otherwise-identical control in every run, on every coverage metric.
- The fuzzer found **2 GCC wrong-code bugs**. Both still reproduce on trunk.

See [Final experiment](#final-experiment).

---

## How it works

One run is a pipeline of six steps. The control arm in the final experiment runs the
same pipeline without steps 1–4.

```
 step 0  diverse generation ──► 1500 plain programs ──┬─► coverage of the first 500
                                                      │        (instrumented GCC)
 step 1  targets  ◄───────────────────────────────────┘        │
         never-applied match.pd rules, uncovered optimiser /   ◄┘
         C++ front-end regions, option-gated code
 step 2-3 hints   GPT-4o: "what C++ (and which options) triggers this?"
                  → each example is checked against the instrumented GCC
 step 4  seeds    DeepSeek wraps each validated example into a complete,
                  deterministic program; kept only if GCC still hits the target
 step 5  fuzzing  1500 plain + ~490 targeted seeds → LLM mutation (+ option
                  mutation) → differential oracle, until 10,000 inputs
```

**Step 0: diverse generation.** DeepSeek-Coder-V2, running locally through Ollama,
generates 1,500 plain C++ programs:
- **Prompt:** no documentation is used. The prompt asks for deterministic, UB-free
  programs that print their results, and rotates a language-level "focus"
  (data structures × control flow × language features).
- **Generation strategies:** writing a new program (60%), a directed rewrite of an
  earlier program (25%), or combining two earlier programs (15%).
- **Deduplication:** a gate rejects near-duplicates (normalised 5-gram similarity).

Unlike Fuzz4All's original loop, this does not keep re-showing the previous program.
In a pilot, Fuzz4All's original loop gave 187 distinct programs out of 500; this
gives 500 out of 500.

Implementation: `Fuzz4All/huf_saem/diverse_generation.py` (`fuzzing.diverse_generation`).

**Step 1: targets (white-box).** The first 500 programs are compiled with a
coverage-instrumented GCC. Three kinds of target are extracted from the result:
- **match.pd rules that never fired.** match.pd is GCC's algebraic simplifier. Each
  rule is mapped to its logging site in the generated code. Rules C++ on x86-64
  cannot trigger are dropped. (`phase1_matchpd_targets.py`)
- **Uncovered regions in the optimiser and the C++ front end.** These are `if`/`case`
  bodies that never ran inside functions that did run, plus functions that were never
  entered. tree-sitter slices out the chain of enclosing conditions.
  (`phase1_function_targets.py`)
- **Option-gated code** that only runs with particular flags, such as OpenMP, the
  sanitizers, LTO and Graphite.

**Steps 2–3: hints (GPT-4o, validated by GCC).** For each target, GPT-4o is asked
whether C++ can trigger it, for a one-sentence hint, and for a small example.
- **Validation:** every example is compiled with the instrumented GCC. match.pd
  targets are checked with `-fdump-tree-all-folding` ("Applying pattern
  match.pd:LINE"), and code regions with per-program gcov.
- **Retry:** failures get one retry with the compiler's feedback.
- **Option-aware pass:** a second pass also proposes GCC options when the target is
  gated behind a flag.

Only validated hints go on to step 4. (`phase1_target_hints.py`)

**Step 4: targeted seeds.** DeepSeek wraps each validated example into a full program:
its `main()` passes values only known at run time and prints the results. A program
is kept only if all of these hold:
- it compiles and links
- it exits 0 within 5 s and prints output
- GCC still applies the target rule or reaches the target region

Seeds can carry options in a `// huf-options:` header.
(`experiments/phase1_targets/build_target_seeds.py`)

**Step 5: fuzzing.** This uses the Phase 2 engine, `mode: regression_seeds`.
- **Seeds:** the seeds are run first, in manifest order.
- **Program mutation:** DeepSeek then mutates seeds and earlier compiling mutants with
  five operators: `retype`, `deepen`, `loops`, `merge` and `compute`. Mutants that
  are near-copies of their parent are dropped.
- **Option mutation:** 30% of mutants also get mutated GCC options. HUF-SAEM draws
  these from the option-aware hints.
- **Stopping rule:** the run stops at 10,000 inputs.

### Bug oracle

Every generated program also goes through a differential oracle
(`Fuzz4All/huf_saem/oracle.py`, configured in the `oracle:` block):
- **Differential check:** each program is compiled at `gcc14-g++ -O0/-O1/-O2/-O3`,
  every binary is run, and stdout and exit status are compared. A divergence is a
  wrong-code candidate.
- **Filters:** candidates are dropped if any of these explains them:
  - a determinism re-run (the binaries are PIE)
  - a static check for nondeterministic sources (seeded RNGs; timing lines are
    masked)
  - compiler warnings that mean the program is broken
  - an ASan+UBSan+float-cast-overflow+pointer-subtract run at -O0 and -O1
  - an uninitialised-read check (`-ftrivial-auto-var-init`)

  These were tightened after the final experiment's triage. On its 138 reports, all
  18 real-bug reports are still reported, while false positives fall from 120 to 17.
- **Crash detection:** compiler crashes (ICE, signal, compile hang) are always
  detected.

`tools/run_oracle.py` replays an existing corpus through the oracle without
re-fuzzing.

---

## Final experiment

**Question:** does the white-box targeting (steps 1–4) improve coverage of GCC over
the same fuzzer without it?

**Design:**

| | HUF-SAEM arm | Control arm |
|---|---|---|
| Plain seeds (step 0, shared) | 1,500 | the same 1,500 |
| Arm-specific seeds | 469–493 **targeted** seeds | the same number of extra **plain** programs (diverse generation, deduplicated against the 1,500) |
| Option-mutation pool | GCC-validated option hints | default pool, nothing from steps 1–4 |
| Everything else | same LLM (DeepSeek-Coder-V2), mutation engine, oracle and budget (10,000 inputs) | same |

- **Runs:** 5 independent runs. Each re-runs the whole pipeline from step 0 with
  different random seeds.
- **Coverage measurement:** coverage was measured with a `--coverage` build of GCC
  14.3.1 (cc1plus + driver, 1,123,441 lines). Each program was compiled twice: with
  its own options, and at plain `-O2`.
- **Statistics:** Mann–Whitney U (exact) and Vargha–Delaney A12, n = 5 per arm.

**Results** (median over 5 runs; `final_experiment_summary/summary.txt`):

| Metric | HUF-SAEM | Control | Diff | A12 | p |
|---|---|---|---|---|---|
| GCC line coverage (own options) | **42.12%** [41.92–42.38] | 37.78% [37.68–38.04] | +4.34 pt | 1.00 | 0.0079 |
| GCC branch coverage (own options) | **28.42%** | 25.75% | +2.67 pt | 1.00 | 0.0079 |
| GCC line coverage (plain -O2) | **36.90%** | 34.60% | +2.30 pt | 1.00 | 0.0079 |
| match.pd rules applied (own options, of 788) | **568** | 262 | +306 | 1.00 | 0.0079 |
| Hours to reach 10,000 inputs | **14.7** | 17.5 | −2.8 h | | 0.0079 |

- **Separation:** every HUF-SAEM run beat every control run. p = 0.0079 is the
  smallest p-value possible with 5 runs per arm.
- **Run-to-run spread:** the gain per run ranged from +4.0 to +4.6 points of line
  coverage.
- **Coverage curves:** see `final_experiment_summary/coverage_vs_time.png` and
  `coverage_vs_inputs.png`. The curves are identical for the first 1,500 inputs (the
  shared plain seeds). HUF-SAEM jumps when its targeted seeds run (about 1.8 h in)
  and keeps the lead to the end.

![coverage vs time](final_experiment_summary/coverage_vs_time.png)

**What to keep in mind:**
- **Options account for part of the gain.** Programs measured with their own options
  gain +4.3 points, but at plain -O2 the gain is +2.3. Part of the difference comes
  from options carried by the targeted seeds. They open code the control never
  reaches, such as Graphite (68% vs 0.4% of its lines), the sanitizers (65–69% vs
  2%), OpenMP and LTO.
- **Extra cost:** HUF-SAEM additionally uses GPT-4o for the hints. It also needs an
  instrumented GCC build.
- **Scope:** only GCC with C++ on x86-64 has been evaluated.

**Bugs found.** The oracle produced 138 reports over the 5 runs. All were triaged
(`final_experiment_summary/triage/SUMMARY.txt`, `experiments/first_time_v2/triage/`).
Two are distinct GCC wrong-code bugs, each with a reduced reproducer and a draft bug
report in `final_experiment_summary/triage/`:

| Bug | Affected versions | Found by |
|---|---|---|
| SCCP final value replacement drops the sign extension of `r \|= 1 << i` into a 64-bit `r` (wrong at -O1+) | regression since **GCC 13.1**, still in 16.2 and trunk | both arms (a shared plain seed) |
| Graphite loses a reduction's live-out value when the inner loop runs zero times (`-fgraphite-identity` / `-floop-nest-optimize`) | 11.5 through trunk | **HUF-SAEM only**: a targeted seed for `gimple-loop-jam.cc` whose option hint added `-floop-nest-optimize` |

The other reports came from the generated programs themselves, not from GCC: UB
(mostly float→int overflow), cross-object pointer arithmetic, libm versus
compile-time math folding, and nondeterministic output. The oracle has since been
updated to filter most of these (see the bug oracle section above and
`how_to_run.md`).

---

## Repository layout

| Path | Contents |
|---|---|
| `Fuzz4All/` | fuzzing engine (from Fuzz4All) with the HUF-SAEM extensions |
| `Fuzz4All/huf_saem/` | diverse generation, Phase 1 targeting (`phase1_*`), Phase 2 mutation engine, option handling, oracle, Phases 3–4 |
| `config/` | run configs; the final experiment uses `cpp_step0_breadth_diverse.yaml`, `cpp_step5_control_extra_diverse.yaml` and `cpp_first_time_v2_{hufsaem,control}.yaml` as templates |
| `config/final_experiment/run_{1..5}.yaml` | one file per final-experiment run (seeds, budget, templates) |
| `experiments/final/` | final-experiment driver (`run_one.sh`), coverage curves, `combine_runs.py`, `triage.py` |
| `experiments/phase1_targets/`, `experiments/first_time*/` | targeted-seed builder, seed-set builder, earlier pipeline runs |
| `experiments/gap_analysis/` | coverage collection (`collect.sh`) and area breakdowns |
| `final_experiment_summary/` | combined results, plots and triage of the 5 runs |
| `final_experiment_{1..5}/` | full per-run outputs (local only; large) |

---

## Setup

The fuzzer runs on an AWS EC2 **g5.2xlarge** (1× A10G 24 GB, 8 vCPU, 32 GB RAM) with
the *Deep Learning OSS Nvidia Driver AMI GPU PyTorch (Amazon Linux 2023)*.
`CLAUDE.md` has the step-by-step setup. In short:

```bash
git clone https://github.com/haru-ig/HUF-SAEM.git && cd HUF-SAEM
source /opt/pytorch/bin/activate              # pre-installed Python env on the AMI
pip install -r requirements.txt && pip install -e .
sudo dnf install -y gcc gcc-c++ gcc14 gcc14-c++ clang lcov   # oracle uses gcc14-g++
curl -fsSL https://ollama.com/install.sh | sh && ollama pull deepseek-coder-v2
export OPENAI_API_KEY=sk-...                  # GPT-4o, for steps 2-3
```

Steps 0–4 and all coverage measurements also need a **coverage-instrumented GCC**:

```bash
git clone --depth 1 -b releases/gcc-14 https://github.com/gcc-mirror/gcc ~/gcc-cov-src
mkdir ~/gcc-cov-build && cd ~/gcc-cov-build
~/gcc-cov-src/configure --prefix=$HOME/gcc-cov --enable-languages=c,c++ \
    --disable-bootstrap --disable-multilib --enable-coverage=opt
make -j8 && make install
```

The scripts currently expect it at `/home/ec2-user/gcc-cov{,-build,-src}`.

---

## Running

A single fuzzing campaign with any config:

```bash
python Fuzz4All/fuzz.py --config config/cpp_first_time_v2_hufsaem.yaml main_with_config \
    --folder outputs/my_run --batch_size 5 \
    --model_name ollama/deepseek-coder-v2 --target g++
```

The whole pipeline (steps 0–5, both arms, coverage curves and results) for one
final-experiment run. Use tmux, because a run takes about 45 h:

```bash
bash experiments/final/run_one.sh config/final_experiment/run_2.yaml
#   START_STAGE=5 bash experiments/final/run_one.sh ...   resumes after steps 1-4
python experiments/final/combine_runs.py --out final_experiment_summary   # statistics + plots
python experiments/final/triage.py                                        # triage oracle reports
```

`how_to_run.md` documents the individual config options and per-phase settings.

---

## Other phases (available, not part of the evaluated configuration)

The original HUF-SAEM design had four opt-in phases. The final experiment uses the
redesigned Phase 1 (targeting, steps 1–4) and the Phase 2 mutation engine. The
remaining modes are still in the code and can be turned on in the `huf_saem:` block:

- **Phase 1, `prompt_specs` mode:** the original tree-sitter scan that injects
  source-derived constraints into the autoprompt. In our experiments it narrowed
  coverage, which led to the targeting redesign.
- **Phase 2, other seed sources:** GCC regression tests as seeds (`g++.dg`,
  `torture/`), and `mode: bug_report_mutators`, which synthesises mutators from
  historical bug reports.
- **Phase 3:** cloze-masked seed preservation with evolutionary islands (ChromaDB).
- **Phase 4:** a gcov-driven constraint-solving loop for branches that are reached
  but never taken.

---

## Based on

HUF-SAEM is built on [Fuzz4All](https://github.com/fuzz4all/fuzz4all) (ICSE 2024):

```bibtex
@inproceedings{fuzz4all,
  title = {Fuzz4All: Universal Fuzzing with Large Language Models},
  author = {Xia, Chunqiu Steven and Paltenghi, Matteo and Tian, Jia Le and Pradel, Michael and Zhang, Lingming},
  booktitle = {Proceedings of the 46th International Conference on Software Engineering},
  series = {ICSE '24},
  year = {2024},
}
```
