"""Phase 2 (regression_seeds mode): seed the fuzzer with the compiler's own
regression tests, then LLM-mutate them.

Why this replaced the bug-report regex mutators (see
experiments/phase2_regression_seeds/ for the pilot):

  * The old mutators rarely fired and ~90% of what they produced no longer
    compiled; Phase 1+2 ended slightly *below* Phase 1 alone.
  * 2074 screened GCC g++.dg regression tests, replayed unmutated, reach 34.6%
    GCC line coverage -- every LLM-generation arm plateaued near 29%.
  * 3000 DeepSeek mutants of those seeds add another +1.2 points (to 35.8%)
    that no seed reaches. Seeds are finite, so mutation is what keeps the
    stream going once they are used up.

Schedule:
  1. seeds-first: emit every seed once, in batches, before any generation.
  2. afterwards, each batch is (with probability ``mutate_ratio``) an LLM
     mutation of a parent drawn from the seeds or from earlier mutants that
     compiled; otherwise the caller falls back to ordinary generation.

Seeds come from ``experiments/phase2_regression_seeds/extract_seeds.py``
(manifest.jsonl + seeds/<id>.cpp).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import random
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from Fuzz4All.huf_saem.options import (
    canonical_level,
    effective_options,
    level_of,
    parse_options,
    runs_on_host,
    sanitize,
    set_options,
    strip_options,
    without_level,
)

OPERATORS: Dict[str, str] = {
    "retype": (
        "Change the types and constants involved: use different integer widths, "
        "signedness, floating point, enums, or class/struct wrappers, and different "
        "literal values (including boundary values such as 0, -1, INT_MAX)."
    ),
    # Reworded after the pilot: the original wording had the lowest validity
    # (66% vs ~79% for the rest), mostly from use-before-declaration and
    # half-finished template machinery.
    "deepen": (
        "Increase structural depth around the core construct: wrap it in one or two "
        "extra layers of templates, lambdas, inheritance or constexpr/inline functions, "
        "so the compiler must see through more abstraction. Keep every template "
        "complete and declare everything before it is used."
    ),
    "loops": (
        "Restructure the control flow: change loop shapes, bounds, strides and nesting, "
        "add early exits, switch statements or extra conditions, so the optimizer's "
        "loop and branch transformations behave differently."
    ),
    "merge": (
        "Combine it with the SECOND program below into one program that exercises the "
        "core constructs of both, with data flowing between them."
    ),
    "compute": (
        "Embed the core construct in a larger computation: call it many times with "
        "varying arguments, feed results into each other, aggregate them (sums, "
        "checksums), and use the results in later conditions."
    ),
}

PROMPT = """\
You are helping test the GCC C++ optimizer. Below is a C++ program derived from \
GCC's regression test suite; programs like it once triggered compiler bugs. Write a \
NEW, substantially different C++ program that keeps the kind of construct that made \
this program interesting for the compiler, but varies it as follows:

{instruction}

Requirements for the new program:
- One complete, self-contained C++23 translation unit with int main(). Standard headers only.
- Valid, well-defined C++: no undefined behaviour (no signed overflow, no out-of-bounds \
access, no uninitialised reads, no use of objects after their lifetime ends, no data races).
- Deterministic: no input, no randomness, no time, no threads, no printing of addresses.
- It MUST print its computed results with printf or std::cout, so that a wrong \
optimization changes the output. Do not just call abort() on mismatch.
- It must terminate quickly (well under one second).
- Change most of the code: do not reuse the original's lines verbatim, and do not \
write comments explaining the test.

Original program:
```cpp
{parent}
```
{partner}
Reply with only the new program in a single ```cpp code block."""

PARTNER = """
SECOND program:
```cpp
{code}
```
"""

# --- prompt version 2 ---------------------------------------------------------
# v1 told the model every parent came from GCC's regression suite, which is
# false for LLM-written seeds and for mutant parents. v2 is provenance-neutral
# and asks for larger changes: in the runs so far 19-75% of samples per
# operator were near-copies of the parent (retype worst), mostly because
# "change the types and constants" invites a handful of textual edits.

PROMPT_V2 = """\
You are helping test the GCC C++ optimizer. Below is a C++ program used as a \
starting point. Write a NEW C++ program that keeps the kind of construct this \
program exercises, but transforms it substantially as follows:

{instruction}

Requirements for the new program:
- One complete, self-contained C++23 translation unit with int main(). Standard headers only.
- Valid, well-defined C++: no undefined behaviour (no signed overflow, no out-of-bounds \
access, no uninitialised reads, no use of objects after their lifetime ends, no data races).
- Deterministic: no input, no randomness, no time, no threads, no printing of addresses.
- It MUST print its computed results with printf or std::cout, so that a wrong \
optimization changes the output. Do not just call abort() on mismatch.
- It must terminate quickly (well under one second).
- It must differ substantially from the original: rename the identifiers, restructure \
the functions and statements, and rewrite most lines. A program that only edits a \
few tokens of the original is not acceptable. No comments explaining the test.

Original program:
```cpp
{parent}
```
{partner}
Reply with only the new program in a single ```cpp code block."""

OPERATORS_V2: Dict[str, str] = dict(
    OPERATORS,
    retype=(
        "Rebuild the program around different data types: change the type of most "
        "variables, parameters and return values (different integer widths, signedness, "
        "floating point, enums, small structs or classes wrapping the values), change every "
        "literal (include boundary values such as 0, -1, INT_MAX), and rewrite the "
        "expressions and helper functions so they work naturally with the new types."
    ),
    loops=(
        "Rebuild the control flow: replace the loop structure with a different one "
        "(for/while/do-while, nested or flattened, different bounds, strides and directions), "
        "add early exits, switch statements and extra conditions, and move work between "
        "loops and helper functions, so the optimizer's loop and branch transformations "
        "behave differently."
    ),
)

RETRY_FEEDBACK = """

IMPORTANT: a previous answer to this request was rejected because it was almost \
identical to the original program. Make much larger changes this time: different \
names, different structure, different helper functions, rewritten expressions."""

_CODE_BLOCK = re.compile(r"```(?:c\+\+|cpp|cc|C)?\s*\n(.*?)```", re.S)
_HAS_MAIN = re.compile(r"\bmain\s*\(")
_PROVENANCE_HEADER = re.compile(r"\A// seed \S+ from [^\n]*\n")


def extract_code(text: str) -> str:
    """Largest fenced code block, or the whole text when there is none."""
    blocks = _CODE_BLOCK.findall(text or "")
    if blocks:
        return max(blocks, key=len).strip() + "\n"
    return (text or "").strip() + "\n"


def _normalise(code: str) -> str:
    code = re.sub(r"//[^\n]*|/\*.*?\*/", "", code, flags=re.S)
    return re.sub(r"\s+", " ", code).strip()


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _normalise(a), _normalise(b), autojunk=False).ratio()


# --------------------------------------------------------------------------- #
# Seeds
# --------------------------------------------------------------------------- #


@dataclass
class Seed:
    id: str
    src: str          # path relative to gcc/testsuite/g++.dg
    code: str
    cls: str          # "run" | "compile"


def load_seeds(
    manifest: str,
    seed_dir: str,
    classes: Sequence[str] = ("run", "compile"),
    exclude_known_bugs: bool = True,
    max_bytes: int = 4096,
    rng: Optional[random.Random] = None,
    order: str = "shuffle",
) -> List[Seed]:
    """Accepted seeds from an extract_seeds.py manifest, torture/ first.

    order="manifest" keeps the manifest's own order instead (no torture-first,
    no shuffle), so a run emits its seeds in a fixed, chosen sequence -- e.g.
    plain programs first, so the run's first inputs equal a plain Fuzz4All run.

    Known-bug seeds (ones that already crash or miscompile under the screening
    compiler) are excluded by default: they would only re-report bugs fixed
    upstream, and their mutants' identical crashes would look like new finds.
    """
    rng = rng or random.Random(0)
    seeds: List[Seed] = []
    with open(manifest, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if not r.get("accepted"):
                continue
            if r.get("class") not in classes:
                continue
            if exclude_known_bugs and r.get("known_bug"):
                continue
            if r.get("bytes", 0) > max_bytes:
                continue
            path = os.path.join(seed_dir, f"{r['id']}.cpp")
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as sf:
                code = _PROVENANCE_HEADER.sub("", sf.read())
            # Option-aware fuzzing: a seed may carry the compiler options it
            # should be compiled with (allowlisted), as a `// huf-options:` header.
            opts, _ = sanitize(r.get("options") or [])
            if opts:
                code = set_options(code, opts)
            seeds.append(Seed(r["id"], r["src"], code, r["class"]))
    if order == "manifest":
        return seeds
    if order != "shuffle":
        raise ValueError(f"seed order must be 'shuffle' or 'manifest', got {order!r}")
    torture = sorted((s for s in seeds if s.src.startswith("torture/")), key=lambda s: s.src)
    other = sorted((s for s in seeds if not s.src.startswith("torture/")), key=lambda s: s.src)
    rng.shuffle(other)
    return torture + other


# --------------------------------------------------------------------------- #
# Targets (supplied by Phase 1 in `targets` mode)
# --------------------------------------------------------------------------- #


@dataclass
class Target:
    """A piece of GCC to aim mutations at, with a validated C++ hint."""
    id: str
    hint: str
    example: str
    span: Tuple[int, int]                  # match.pd lines of the rule
    related_dirs: List[str] = field(default_factory=list)
    tries: int = 0
    hits: int = 0

    @property
    def weight(self) -> float:
        # Unhit targets dominate; a target already hit keeps a small chance
        # (hitting it in a new context can still reach new code around it).
        return (1.0 if self.hits == 0 else 0.1) / (1.0 + 0.05 * self.tries)


TARGET_INSTRUCTION = """Keep the kind of construct this program exercises and transform it, and ALSO make the \
new program contain the following, so that a specific GCC optimization is exercised:

{hint}

Example of code that does this (do not copy it verbatim; adapt it to the program):
```cpp
{example}
```
Compute it from values that are not compile-time constants (e.g. function parameters \
or loop variables), and make its result affect the printed output."""


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #

# One output's provenance. origin: "seed" | "mutant".
Meta = Dict[str, object]
GenerateFn = Callable[[str, int], List[str]]


@dataclass
class _OpStats:
    attempts: int = 0
    valid: int = 0
    near_copies: int = 0

    @property
    def weight(self) -> float:
        # Laplace-smoothed validity rate: every operator keeps a chance, and
        # one that keeps producing non-compiling code is picked less often.
        return (self.valid + 1) / (self.attempts + 2)


@dataclass
class _Parent:
    id: str
    code: str
    root_seed: str


class RegressionSeedEngine:
    """Seeds-first scheduler plus LLM mutation of seeds and valid mutants."""

    def __init__(
        self,
        seeds: List[Seed],
        generate_fn: GenerateFn,
        batch_size: int = 5,
        mutate_ratio: float = 0.5,
        parent_mutant_ratio: float = 0.5,
        max_similarity: float = 0.9,
        operators: Optional[Sequence[str]] = None,
        max_pool: int = 5000,
        rng: Optional[random.Random] = None,
        prompt_version: int = 1,
        retry_near_copies: bool = False,
        dedupe: bool = False,
        on_reject: Optional[Callable[[str, Meta], None]] = None,
        targets: Optional[List[Target]] = None,
        p_targeted: float = 0.0,
        option_pool: Optional[Sequence[Tuple[str, float]]] = None,
        p_options: float = 0.0,
        max_options: int = 6,
    ) -> None:
        if not seeds:
            raise ValueError("phase2 regression_seeds: no seeds loaded (check seed_manifest / seed_dir)")
        unknown = [o for o in (operators or []) if o not in OPERATORS]
        if unknown:
            raise ValueError(f"phase2 regression_seeds: unknown operators {unknown}; known: {list(OPERATORS)}")
        self.seeds = seeds
        self.generate_fn = generate_fn
        self.batch_size = max(1, batch_size)
        self.mutate_ratio = mutate_ratio
        self.parent_mutant_ratio = parent_mutant_ratio
        self.max_similarity = max_similarity
        self.operators = list(operators or OPERATORS)
        self.max_pool = max_pool
        self.rng = rng or random.Random(0)

        self.cursor = 0                      # next seed to emit
        self.mutant_pool: List[_Parent] = []  # mutants that compiled
        self.op_stats: Dict[str, _OpStats] = {o: _OpStats() for o in self.operators}
        if prompt_version not in (1, 2):
            raise ValueError(f"phase2 regression_seeds: prompt_version must be 1 or 2, got {prompt_version}")
        self.prompt_version = prompt_version
        self.retry_near_copies = retry_near_copies
        self.dedupe = dedupe
        self.on_reject = on_reject
        self._seen_hashes: set = set()
        self.targets: Dict[str, Target] = {t.id: t for t in (targets or [])}
        # Option mutation: same program, different compiler options.
        self.option_pool = [(o, w) for o, w in (option_pool or []) if w > 0]
        self.p_options = p_options if self.option_pool else 0.0
        self.max_options = max_options
        self.p_targeted = p_targeted if self.targets else 0.0
        self._calls = 0
        # Does generate_fn take a per-call sampling seed? (tests pass 2-arg stubs)
        try:
            import inspect
            self._gen_takes_seed = "seed" in inspect.signature(generate_fn).parameters
        except (TypeError, ValueError):
            self._gen_takes_seed = False

        self.counts: Dict[str, int] = {"seed": 0, "mutant": 0, "near_copy": 0, "no_main": 0,
                                       "duplicate": 0, "retry_calls": 0,
                                       "targeted_batches": 0, "target_hits": 0, "target_checks": 0,
                                       "option_batches": 0, "option_mutants": 0}
        self._next_mutant_id = 0

    # -- scheduling ---------------------------------------------------------

    @property
    def seeds_exhausted(self) -> bool:
        return self.cursor >= len(self.seeds)

    def next_batch(self) -> Optional[List[Tuple[str, Meta]]]:
        """Programs for this iteration, or None to let the caller generate.

        An empty list never escapes: a batch whose every mutant was rejected
        returns None so the fuzz loop falls back to ordinary generation instead
        of spinning.
        """
        if not self.seeds_exhausted:
            batch = self.seeds[self.cursor : self.cursor + self.batch_size]
            self.cursor += len(batch)
            self.counts["seed"] += len(batch)
            return [
                (s.code, {"origin": "seed", "seed_id": s.id, "seed_src": s.src, "root_seed": s.id})
                for s in batch
            ]
        if self.rng.random() >= self.mutate_ratio:
            return None
        return self._mutate_batch() or None

    def _pick_op(self) -> str:
        weights = [self.op_stats[o].weight for o in self.operators]
        return self.rng.choices(self.operators, weights=weights, k=1)[0]

    def _pick_parent(self) -> _Parent:
        if self.mutant_pool and self.rng.random() < self.parent_mutant_ratio:
            return self.rng.choice(self.mutant_pool)
        s = self.rng.choice(self.seeds)
        return _Parent(s.id, s.code, s.id)

    def build_prompt(self, op: str, parent: _Parent, partner: Optional[Seed]) -> str:
        template, ops = (PROMPT, OPERATORS) if self.prompt_version == 1 else (PROMPT_V2, OPERATORS_V2)
        return template.format(
            instruction=ops[op],
            parent=strip_options(parent.code).strip(),
            partner=PARTNER.format(code=strip_options(partner.code).strip()) if partner else "",
        )

    def _generate(self, prompt: str, n: int) -> List[str]:
        self._calls += 1
        try:
            if self._gen_takes_seed:
                # A distinct sampling seed per call: identical prompts sent with
                # Ollama's default seed came back as exact duplicates (2.5-5.5%
                # of kept mutants).
                return self.generate_fn(prompt, n, seed=self.rng.randrange(2**31)) or []
            return self.generate_fn(prompt, n) or []
        except Exception:
            return []

    def _reject(self, code: str, meta: Meta, reason: str) -> None:
        self.counts[reason] += 1
        if reason == "near_copy" and meta.get("op") in self.op_stats:
            self.op_stats[str(meta["op"])].near_copies += 1
        if self.on_reject is not None:
            try:
                self.on_reject(code, dict(meta, reason=reason))
            except Exception:
                pass

    def _filter(self, texts: List[str], base: Meta, parent: _Parent) -> Tuple[List[Tuple[str, Meta]], int]:
        kept: List[Tuple[str, Meta]] = []
        near = 0
        parent_opts = parse_options(parent.code)
        parent_body = strip_options(parent.code)
        for text in texts:
            # Mutants inherit the parent's compiler options; whatever header
            # the model may have written is discarded.
            code = strip_options(extract_code(text))
            if not _HAS_MAIN.search(code):
                self._reject(code, base, "no_main")
                continue
            sim = similarity(parent_body, code)
            if parent_opts:
                code = set_options(code, parent_opts)
            meta = dict(base, sim_parent=round(sim, 3))
            if sim >= self.max_similarity:
                # Near-verbatim regurgitation of the parent: costs a compile
                # and (we assume) adds nothing, so it is dropped unwritten.
                near += 1
                self._reject(code, meta, "near_copy")
                continue
            if self.dedupe:
                # _normalise drops comments, so add the options explicitly: the
                # same program under different options is a different input.
                h = hashlib.sha1((_normalise(code) + "\0" + " ".join(parse_options(code))).encode()).hexdigest()
                if h in self._seen_hashes:
                    self._reject(code, meta, "duplicate")
                    continue
                self._seen_hashes.add(h)
            self.counts["mutant"] += 1
            kept.append((code, meta))
        return kept, near

    def _pick_target(self) -> Target:
        ts = list(self.targets.values())
        return self.rng.choices(ts, weights=[t.weight for t in ts], k=1)[0]

    def _related_parent(self, target: Target) -> _Parent:
        dirs = tuple(d.rstrip("/") + "/" for d in target.related_dirs)
        pool = [s for s in self.seeds if dirs and s.src.startswith(dirs)] or self.seeds
        s = self.rng.choice(pool)
        return _Parent(s.id, s.code, s.id)

    def build_targeted_prompt(self, target: Target, parent: _Parent) -> str:
        instruction = TARGET_INSTRUCTION.format(hint=target.hint.strip(), example=target.example.strip())
        return PROMPT_V2.format(instruction=instruction, parent=strip_options(parent.code).strip(), partner="")

    def _targeted_batch(self) -> List[Tuple[str, Meta]]:
        target = self._pick_target()
        target.tries += 1
        self.counts["targeted_batches"] += 1
        parent = self._related_parent(target)
        prompt = self.build_targeted_prompt(target, parent)
        base: Meta = {"origin": "mutant", "op": "target", "target": target.id, "parent": parent.id,
                      "root_seed": parent.root_seed, "partner": None, "retry": False}
        out, near = self._filter(self._generate(prompt, self.batch_size), base, parent)
        missing = self.batch_size - len(out)
        if self.retry_near_copies and missing > 0 and near * 2 >= self.batch_size:
            self.counts["retry_calls"] += 1
            more, _ = self._filter(self._generate(prompt + RETRY_FEEDBACK, missing),
                                   dict(base, retry=True), parent)
            out += more
        return out

    def target_feedback(self, target_id: str, hit: bool) -> None:
        t = self.targets.get(target_id)
        if t is None:
            return
        self.counts["target_checks"] += 1
        if hit:
            t.hits += 1
            self.counts["target_hits"] += 1

    _LEVELS = ("-O1", "-O2", "-O3", "-Os", "-Og")

    def _mutate_options(self, opts: Sequence[str]) -> Optional[Tuple[List[str], str]]:
        """One option-mutation step: change the -O level, drop an option, or
        add one from the pool. Returns (new options, description) or None."""
        cur = list(opts)
        level = canonical_level(level_of(cur) or "-O2")
        names = [o for o, _ in self.option_pool]
        weights = [w for _, w in self.option_pool]
        for _ in range(12):
            r = self.rng.random()
            rest = without_level(cur)
            if r < 0.25:
                new_level = self.rng.choice([lv for lv in self._LEVELS if lv != level])
                new, what = rest + [new_level], f"{level}->{new_level}"
            elif r < 0.45 and rest:
                gone = self.rng.choice(rest)
                new, what = [o for o in cur if o != gone], f"-{gone}"
            else:
                add = self.rng.choices(names, weights=weights, k=1)[0]
                if add in cur:
                    continue
                if level_of([add]):
                    if canonical_level(add) == level:
                        continue              # e.g. -O on a program already at -O1
                    new, what = rest + [add], f"{level}->{add}"
                else:
                    new, what = cur + [add], f"+{add}"
            new, _ = sanitize(new)
            if new == ["-O2"]:
                new = []                      # identical to having no options
            if effective_options(new) == effective_options(opts) or len(new) > self.max_options:
                continue
            if not runs_on_host(new):
                continue                      # keep outputs comparable on this host
            return new, what
        return None

    def _options_batch(self) -> List[Tuple[str, Meta]]:
        parent = self._pick_parent()
        self.counts["option_batches"] += 1
        opts = parse_options(parent.code)
        body = strip_options(parent.code)
        out: List[Tuple[str, Meta]] = []
        seen = set()
        for _ in range(self.batch_size):
            m = self._mutate_options(opts)
            if m is None:
                continue
            new, what = m
            key = tuple(effective_options(new))
            if key in seen:
                continue
            seen.add(key)
            code = set_options(body, new)
            if self.dedupe:
                h = hashlib.sha1((_normalise(code) + "\0" + " ".join(effective_options(new))).encode()).hexdigest()
                if h in self._seen_hashes:
                    self.counts["duplicate"] += 1
                    continue
                self._seen_hashes.add(h)
            self.counts["mutant"] += 1
            self.counts["option_mutants"] += 1
            out.append((code, {"origin": "mutant", "op": "options", "parent": parent.id,
                               "root_seed": parent.root_seed, "partner": None, "retry": False,
                               "options_change": what, "options": new}))
        return out

    def _mutate_batch(self) -> List[Tuple[str, Meta]]:
        if self.p_targeted > 0 and self.rng.random() < self.p_targeted:
            return self._targeted_batch()
        if self.p_options > 0 and self.rng.random() < self.p_options:
            return self._options_batch()
        op = self._pick_op()
        parent = self._pick_parent()
        partner = None
        if op == "merge":
            candidates = [s for s in self.seeds if s.id != parent.root_seed] or self.seeds
            partner = self.rng.choice(candidates)
        prompt = self.build_prompt(op, parent, partner)
        base: Meta = {"origin": "mutant", "op": op, "parent": parent.id, "root_seed": parent.root_seed,
                      "partner": partner.id if partner else None, "retry": False}
        out, near = self._filter(self._generate(prompt, self.batch_size), base, parent)
        # One retry when most of the batch came back as near-copies.
        missing = self.batch_size - len(out)
        if self.retry_near_copies and missing > 0 and near * 2 >= self.batch_size:
            self.counts["retry_calls"] += 1
            more, _ = self._filter(self._generate(prompt + RETRY_FEEDBACK, missing),
                                   dict(base, retry=True), parent)
            out += more
        return out

    # -- feedback -----------------------------------------------------------

    def record(self, code: str, meta: Meta, valid: Optional[bool]) -> Meta:
        """Feed back whether an emitted program compiled; returns the meta,
        completed with a mutant id, for the provenance log."""
        if meta.get("origin") != "mutant":
            return meta
        mid = f"m{self._next_mutant_id:06d}"
        self._next_mutant_id += 1
        meta = dict(meta, mutant_id=mid)
        op = str(meta["op"])
        if valid is not None and op in self.op_stats:
            self.op_stats[op].attempts += 1
            if valid:
                self.op_stats[op].valid += 1
        if valid:
            self._add_to_pool(_Parent(mid, code, str(meta["root_seed"])))
        return meta

    def _add_to_pool(self, p: _Parent) -> None:
        if len(self.mutant_pool) < self.max_pool:
            self.mutant_pool.append(p)
        else:  # reservoir-style replacement keeps the pool bounded but fresh
            self.mutant_pool[self.rng.randrange(self.max_pool)] = p

    def restore(self, provenance: Sequence[Meta], read_file: Callable[[str], Optional[str]]) -> None:
        """Rebuild scheduler state from a provenance log when resuming a run."""
        seen_seeds = {m.get("seed_id") for m in provenance if m.get("origin") == "seed"}
        self.cursor = sum(1 for s in self.seeds if s.id in seen_seeds)
        # Seeds were emitted in order, so the first `cursor` seeds are the
        # ones already used; anything else means the seed set changed.
        self.seeds = [s for s in self.seeds if s.id in seen_seeds] + \
                     [s for s in self.seeds if s.id not in seen_seeds]
        for m in provenance:
            if m.get("origin") != "mutant":
                continue
            self._next_mutant_id += 1
            op = str(m.get("op"))
            if m.get("valid") is not None and op in self.op_stats:
                self.op_stats[op].attempts += 1
                self.op_stats[op].valid += int(bool(m.get("valid")))
            if m.get("valid"):
                code = read_file(str(m.get("file")))
                if code:
                    self._add_to_pool(_Parent(str(m.get("mutant_id")), code, str(m.get("root_seed"))))

    def stats(self) -> Dict[str, object]:
        return {
            **self.counts,
            "seeds_total": len(self.seeds),
            "seeds_emitted": self.cursor,
            "mutant_pool": len(self.mutant_pool),
            "targets": len(self.targets),
            "targets_hit": sum(1 for t in self.targets.values() if t.hits),
            "ops": {o: vars(s) | {"weight": round(s.weight, 3)} for o, s in self.op_stats.items()},
        }
