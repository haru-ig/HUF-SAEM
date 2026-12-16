"""Diverse plain generation for the step-0 / breadth corpora (opt-in).

Fuzz4All's update loop shows the model the previous program in every prompt
(strategies 0-3), so with DeepSeek-Coder over Ollama the corpus collapses into
near-copies (step 0: 187 distinct of 500). This module replaces that loop when
`fuzzing.diverse_generation.enabled` is true:

  * prompt = fixed validity/determinism requirements + a rotating language-level
    Focus (data x control x feature, drawn without replacement) + the usual
    separator / `#include <bits/stdc++.h>` scaffold;
  * strategies: fresh (no previous program), directed rewrite of a random
    accepted program towards a different Focus, combine two random accepted
    programs; Fuzz4All's "semantically equivalent" strategy is dropped;
  * dedup gate: a generation whose normalised token stream equals, or whose
    shingle Jaccard similarity reaches `near_dup_threshold` with, an earlier
    generation is regenerated (up to `max_retries`);
  * real sampling options (temperature, num_predict) for the Ollama call;
  * dedup_preload: earlier corpora a separate run must not repeat.

Hints are C++ language features only -- no GCC internals -- so the corpus stays
"first-time, no knowledge of the compiler".
"""

from __future__ import annotations

import glob
import hashlib
import itertools
import os
import random
import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

from Fuzz4All.util.util import comment_remover

REQUIREMENTS = (
    "Requirements:\n"
    "   - Self-contained C++17 program with a main function; it reads no input.\n"
    "   - Deterministic: no rand/random_device, time, clock or threads; never print addresses.\n"
    "   - No undefined behaviour: initialise every variable, no signed overflow,\n"
    "     no out-of-bounds access; use unsigned types for wrap-around arithmetic.\n"
    "   - Print the computed results so that all computation is observable.\n"
    "   - Terminates within one second; at most about 80 lines."
)

DATA = [
    "unsigned integer types",
    "signed integer types of mixed widths (char, short, int, long long)",
    "floating-point arithmetic (float and double)",
    "std::string and string operations",
    "user-defined structs or classes with member variables",
    "C-style arrays or std::array",
    "standard containers (std::vector, std::map, std::set, std::deque)",
]
CONTROL = [
    "nested loops (for, while, do-while)",
    "recursion",
    "switch statements over many cases",
    "chains of early returns and break/continue",
    "the ternary operator and short-circuit logical expressions",
    "lambdas, including ones that capture local variables",
]
FEATURE = [
    "templates (function or class templates)",
    "constexpr functions and compile-time computation",
    "inheritance with virtual functions",
    "operator overloading",
    "bit manipulation (&, |, ^, ~, <<, >>)",
    "pointers and references (address-of, dereference, pointer arithmetic within bounds)",
    "exceptions (throw / try / catch)",
    "standard algorithms (std::sort, std::accumulate, std::transform, ...)",
    "iterators and range-based for loops",
    "<cmath> math functions",
]

STRATEGIES = ("fresh", "directed", "combine")

_CPP_KEYWORDS = set("""
alignas alignof and and_eq asm auto bitand bitor bool break case catch char char8_t char16_t
char32_t class compl concept const consteval constexpr constinit const_cast continue co_await
co_return co_yield decltype default delete do double dynamic_cast else enum explicit export extern
false float for friend goto if inline int long mutable namespace new noexcept not not_eq nullptr
operator or or_eq private protected public register reinterpret_cast requires return short signed
sizeof static static_assert static_cast struct switch template this thread_local throw true try
typedef typeid typename union unsigned using virtual void volatile wchar_t while xor xor_eq
include define main std
""".split())

_TOKEN = re.compile(r"[A-Za-z_]\w*|\d[\w.]*|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|\S")


def normalise_tokens(code: str) -> List[str]:
    """Token stream with comments removed, user identifiers -> ID, literals -> NUM/STR.

    Names after `std::` are kept (library choice is real variety); renaming
    variables or changing constants is not."""
    try:
        code = comment_remover(code)
    except Exception:
        pass
    toks = _TOKEN.findall(code)
    out: List[str] = []
    for i, t in enumerate(toks):
        if t[0].isalpha() or t[0] == "_":
            after_std = i >= 2 and toks[i - 1] == ":" and toks[i - 2] == ":" and i >= 3 and toks[i - 3] == "std"
            out.append(t if t in _CPP_KEYWORDS or after_std else "ID")
        elif t[0].isdigit():
            out.append("NUM")
        elif t[0] in "\"'":
            out.append("STR")
        else:
            out.append(t)
    return out


def signature(tokens: Sequence[str]) -> str:
    return hashlib.sha1(" ".join(tokens).encode()).hexdigest()


def shingles(tokens: Sequence[str], k: int = 5) -> Set[int]:
    if len(tokens) < k:
        return {hash(tuple(tokens))}
    return {hash(tuple(tokens[i:i + k])) for i in range(len(tokens) - k + 1)}


def jaccard(a: Set[int], b: Set[int]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class DedupIndex:
    """Exact (normalised) and near-duplicate detection over earlier programs."""

    def __init__(self, threshold: float = 0.8):
        self.threshold = threshold
        self.sigs: Set[str] = set()
        self.shingle_sets: List[Set[int]] = []

    def check(self, code: str) -> Tuple[bool, str, float]:
        """(is_duplicate, reason, best_similarity) without recording."""
        toks = normalise_tokens(code)
        if signature(toks) in self.sigs:
            return True, "exact", 1.0
        sh = shingles(toks)
        best = max((jaccard(sh, s) for s in self.shingle_sets), default=0.0)
        if best >= self.threshold:
            return True, "near", best
        return False, "", best

    def add(self, code: str) -> None:
        toks = normalise_tokens(code)
        self.sigs.add(signature(toks))
        self.shingle_sets.append(shingles(toks))


class DiverseGenerator:
    def __init__(self, cfg: Dict, separator: str, begin: str, wrap_in_comment, seed: Optional[int] = None):
        self.cfg = cfg
        self.separator = separator
        self.begin = begin
        self.wrap = wrap_in_comment
        self.rng = random.Random(seed if seed is not None else cfg.get("seed"))
        w = cfg.get("strategy_weights", {"fresh": 0.6, "directed": 0.25, "combine": 0.15})
        self.weights = [float(w.get(s, 0.0)) for s in STRATEGIES]
        self.min_pool = int(cfg.get("min_pool", 5))
        self.max_retries = int(cfg.get("max_retries", 3))
        self.options = {k: cfg[k] for k in ("temperature", "num_predict", "top_p") if k in cfg}
        self.dedup = DedupIndex(float(cfg.get("near_dup_threshold", 0.8)))
        # dedup_preload: folders of earlier programs (e.g. step 0 + breadth) a
        # separate run must not repeat. They only enter the dedup index, not
        # the pool shown in directed/combine prompts.
        self.preloaded = 0
        for folder in cfg.get("dedup_preload") or []:
            for path in sorted(glob.glob(os.path.join(folder, "*.fuzz"))):
                with open(path, errors="replace") as f:
                    self.dedup.add(f.read())
                self.preloaded += 1
        self.pool: List[str] = []           # accepted (compiling, non-duplicate) programs
        self._focus_bag: List[str] = []
        self.stats = {s: 0 for s in STRATEGIES}
        self.stats.update(rejected_exact=0, rejected_near=0, accepted_after_retries=0)
        self.last: Dict = {}

    # -- focus ---------------------------------------------------------------- #
    def next_focus(self) -> str:
        if not self._focus_bag:
            combos = [f"{d}; {c}; {f}" for d, c, f in itertools.product(DATA, CONTROL, FEATURE)]
            self.rng.shuffle(combos)
            self._focus_bag = combos
        return self._focus_bag.pop()

    # -- prompts -------------------------------------------------------------- #
    def _scaffold(self) -> str:
        return f"{self.separator}\n{self.begin}"

    def choose_strategy(self) -> str:
        s = self.rng.choices(STRATEGIES, weights=self.weights)[0]
        if s == "directed" and len(self.pool) < self.min_pool:
            s = "fresh"
        if s == "combine" and len(self.pool) < max(2, self.min_pool):
            s = "fresh"
        return s

    def build_prompt(self, strategy: Optional[str] = None) -> Tuple[str, str, str]:
        """(prompt, strategy, focus)."""
        s = strategy or self.choose_strategy()
        focus = self.next_focus()
        if s == "fresh":
            prompt = self.wrap(f"{REQUIREMENTS}\n   Focus: {focus}") + "\n" + self._scaffold()
        elif s == "directed":
            prev = self.rng.choice(self.pool)
            prompt = (self.wrap(REQUIREMENTS) + "\n" + self._scaffold() + "\n" + prev + "\n"
                      + self.wrap("Please create a mutated program that rewrites the previous generation "
                                  f"to use: {focus}. Keep the requirements above.")
                      + "\n" + self.begin + "\n")
        else:  # combine
            a, b = self.rng.sample(self.pool, 2)
            prompt = (self.wrap(REQUIREMENTS) + "\n" + self._scaffold() + "\n" + a + "\n"
                      + self._scaffold() + "\n" + b + "\n"
                      + self.wrap("Please combine the two previous programs into a single program. "
                                  "Keep the requirements above.")
                      + "\n" + self.begin + "\n")
        return prompt, s, focus

    # -- generation loop hooks -------------------------------------------------- #
    def generate(self, call_llm) -> Tuple[str, Dict]:
        """call_llm(prompt, options) -> code. Regenerates duplicates up to max_retries."""
        code, info = "", {}
        for attempt in range(self.max_retries + 1):
            prompt, s, focus = self.build_prompt()
            code = call_llm(prompt, self.options)
            dup, reason, sim = self.dedup.check(self.begin + "\n" + code)
            info = {"strategy": s, "focus": focus, "attempt": attempt, "dup": reason, "sim": round(sim, 3),
                    "prompt": prompt}
            if not dup:
                break
            self.stats["rejected_" + reason] += 1
        else:
            self.stats["accepted_after_retries"] += 1
        self.stats[info["strategy"]] += 1
        self.dedup.add(self.begin + "\n" + code)
        self.last = info
        return code, info

    def accept(self, clean_code: str) -> None:
        """A generated program compiled: it may now be shown in later prompts."""
        if clean_code and clean_code not in self.pool:
            self.pool.append(clean_code)
