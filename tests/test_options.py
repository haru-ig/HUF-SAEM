"""Per-program compiler options: header, allowlist, classification, and their
plumbing through Phase 2, the seed loader, the corpus table and the oracle."""

from __future__ import annotations

import json
import os
import random
import shutil

import pytest

from Fuzz4All.huf_saem import options as o
from Fuzz4All.huf_saem.phase2_regression_seeds import RegressionSeedEngine, Seed, load_seeds

BODY = "int main() { return 0; }\n"
DIFFERENT = """#include <cstdio>
int g(int a, int b) { int r = 0; for (int i = 0; i < b; ++i) r ^= a * i; return r; }
int main() { printf("%d\\n", g(7, 9)); }
"""


# -- header ------------------------------------------------------------------


def test_header_roundtrip():
    c = o.set_options(BODY, ["-O3", "-mavx2"])
    assert c.startswith("// huf-options: -O3 -mavx2\n")
    assert o.parse_options(c) == ["-O3", "-mavx2"]
    assert o.strip_options(c) == BODY
    assert o.set_options(c, ["-Os"]) == "// huf-options: -Os\n" + BODY      # replaced, not stacked
    assert o.set_options(c, []) == BODY
    assert o.parse_options(BODY) == []
    assert o.parse_options("int x;\n// huf-options: -O3\n") == [], "only the first line counts"


def test_read_options_from_file(tmp_path):
    p = tmp_path / "1.fuzz"
    p.write_text(o.set_options(BODY, ["-O1", "-fno-inline"]))
    assert o.read_options(str(p)) == ["-O1", "-fno-inline"]
    assert o.read_options(str(tmp_path / "missing.fuzz")) == []


# -- allowlist -----------------------------------------------------------------


@pytest.mark.parametrize("opt", [
    "-O", "-O0", "-O3", "-Os", "-Og", "-Ofast", "-ffast-math", "-fno-tree-forwprop", "-fipa-cp-clone",
    "-funroll-loops", "-fchecking", "-fcf-protection", "-fsanitize=undefined", "-fsanitize=address,undefined",
    "-march=x86-64-v3", "-march=skylake-avx512", "-march=core-avx2", "-mtune=i686", "-mavx2", "-mno-avx",
    "-mfma", "-mprefer-vector-width=512", "-mcmodel=medium", "-g", "-g3", "-gdwarf-5", "-DFOO", "-DN=3",
    "-UBAR", "-fopenmp", "-flto",
])
def test_allowed(opt):
    assert o.is_allowed(opt)


@pytest.mark.parametrize("opt", [
    "-fdump-tree-all", "-fplugin=x.so", "-fprofile-use", "-fsyntax-only", "-fpreprocessed", "-fstack-usage",
    "-fsanitize=thread", "-march=armv8-a", "-march=i686", "-mthumb", "-mcpu=cortex-a57", "-m32", "-std=c++17",
    "-Wall", "-Werror", "-o", "-DX='a b'", "-fsave-optimization-record", "-fmodules-ts",
])
def test_rejected(opt):
    assert not o.is_allowed(opt)


def test_sanitize_dedupes_and_reports():
    kept, dropped = o.sanitize(["-O3", "-mavx2", "-O3", "-mthumb", "-Wall"])
    assert kept == ["-O3", "-mavx2"] and dropped == ["-mthumb", "-Wall"]


def test_level_helpers_and_value_changing():
    assert o.level_of(["-O1", "-fno-inline", "-O3"]) == "-O3"
    assert o.level_of(["-fno-inline"]) is None
    assert o.without_level(["-O3", "-mavx2"]) == ["-mavx2"]
    assert o.value_changing(["-O2", "-ffast-math"]) and o.value_changing(["-Ofast"])
    assert not o.value_changing(["-O3", "-funroll-loops", "-mavx2"])


def test_oracle_mode_uses_host_cpu(monkeypatch):
    monkeypatch.setattr(o, "host_cpu_flags", lambda: frozenset({"avx", "avx2", "fma", "sse4_1", "sse4_2", "ssse3"}))
    monkeypatch.setattr(o, "_isa_needed",
                        lambda cpu, comp: frozenset({"avx512f"}) if any("avx512" in c or "v4" in c for c in cpu)
                        else frozenset({"avx2"}))
    assert o.oracle_mode(["-O3"]) == "full"
    assert o.oracle_mode(["-mavx2"]) == "full"
    assert o.oracle_mode(["-march=x86-64-v4"]) == "compile_only"
    assert o.oracle_mode(["-mavx2", "-ffast-math"]) == "crash_only"


# -- Phase 2 --------------------------------------------------------------------


def test_mutants_inherit_parent_options_and_llm_never_sees_them():
    prompts = []
    llm_out = f"```cpp\n// huf-options: -O0 -fdump-tree-all\n{DIFFERENT}```"   # model tries to set its own

    def gen(p, n):
        prompts.append(p)
        return [llm_out] * n

    seed = Seed("s", "opt/pr1.C", o.set_options(BODY, ["-O3", "-mavx2"]), "run")
    eng = RegressionSeedEngine([seed], gen, batch_size=1, mutate_ratio=1.0, rng=random.Random(0))
    assert eng.next_batch()[0][0].startswith("// huf-options: -O3 -mavx2")   # seed emitted with header
    code, meta = eng.next_batch()[0]
    assert o.parse_options(code) == ["-O3", "-mavx2"]
    assert "huf-options" not in prompts[0]
    assert "-fdump-tree-all" not in code


def test_dedupe_distinguishes_options():
    outs = iter([[f"```cpp\n{DIFFERENT}```"], [f"```cpp\n{DIFFERENT}```"]])
    a = Seed("a", "x/1.C", o.set_options(BODY, ["-O1"]), "run")
    b = Seed("b", "x/2.C", o.set_options(BODY, ["-O3"]), "run")
    eng = RegressionSeedEngine([a, b], lambda p, n: next(outs), batch_size=2, mutate_ratio=1.0,
                               dedupe=True, parent_mutant_ratio=0.0, rng=random.Random(2))
    eng.next_batch()
    got = []
    for _ in range(2):
        got += eng.next_batch() or []
    # same program text twice; kept twice only if the parents' options differed
    expect = 2 if len({o.parse_options(c)[0] for c, _ in got}) == 2 else 1
    assert len(got) == expect


def test_load_seeds_attaches_allowlisted_manifest_options(tmp_path):
    (tmp_path / "seeds").mkdir()
    (tmp_path / "seeds" / "s1.cpp").write_text("// seed s1 from x\n" + BODY)
    (tmp_path / "manifest.jsonl").write_text(json.dumps(
        {"src": "opt/pr1.C", "id": "s1", "accepted": True, "class": "run", "bytes": 20, "known_bug": [],
         "options": ["-O3", "-mthumb", "-fno-tree-vrp"]}) + "\n")
    s = load_seeds(str(tmp_path / "manifest.jsonl"), str(tmp_path / "seeds"))
    assert o.parse_options(s[0].code) == ["-O3", "-fno-tree-vrp"]


def test_corpus_table_cli(tmp_path, capsys):
    (tmp_path / "0.fuzz").write_text(o.set_options(BODY, ["-O3", "-fdump-tree-all"]))
    (tmp_path / "1.fuzz").write_text(BODY)
    o.main([str(tmp_path)])
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"{tmp_path}/0.fuzz\t-O3", f"{tmp_path}/1.fuzz\t"]


# -- oracle against the real compiler ---------------------------------------------


@pytest.mark.skipif(not shutil.which("gcc14-g++"), reason="needs gcc14-g++")
def test_oracle_applies_options(tmp_path):
    from Fuzz4All.huf_saem.oracle import DifferentialOracle
    orc = DifferentialOracle(compilers=["gcc14-g++"], bug_dir=None, sanitize=False)

    def check(name, opts, body):
        p = tmp_path / f"{name}.fuzz"
        p.write_text(o.set_options(body, opts))
        return orc.check(str(p))

    plain = '#include <cstdio>\nint main(){ volatile int n=5; int s=0; for(int i=0;i<n;i++) s+=i; printf("%d\\n",s); }\n'
    assert check("ok", ["-O3", "-mavx2", "-funroll-loops"], plain).kind == "safe"
    assert check("fm", ["-ffast-math"], plain).kind == "unchecked_crash_only"
    if not o.runs_on_host(["-march=x86-64-v4"]):
        assert check("v4", ["-march=x86-64-v4"], plain).kind == "unchecked_compile_only"
    # an option the program needs to compile at all must reach every level
    needs_d = '#include <cstdio>\nint main(){ printf("%d\\n", FOO); }\n'
    assert check("d", ["-DFOO=3"], needs_d).kind == "safe"
    # the known-divergence control still fires with options present
    # (same control as tests/test_oracle_controls.py: 0 at -O0, 1 once optimised)
    cp = '#include <cstdio>\nint main(){ int x = 42; printf("constant_p=%d\\n", __builtin_constant_p(x * 2)); }\n'
    assert check("cp", ["-fno-inline"], cp).kind == "wrong_code"


# -- step 2: --param, option-aware hints ------------------------------------------


def test_param_options():
    assert o.sanitize(["--param", "early-inlining-insns=0", "-O3"])[0] == ["--param=early-inlining-insns=0", "-O3"]
    assert o.is_allowed("--param=max-unroll-times=8")
    assert not o.is_allowed("--param=ggc-min-heapsize=0")
    assert not o.is_allowed("--param=bad name")
    assert o.is_allowed("-fPIC") and o.is_allowed("-fPIE")


class _FakeClient:
    """Stands in for the OpenAI client: replays canned answers."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []
        self.chat = self
        self.completions = self

    def create(self, model, messages, max_tokens, temperature):
        self.prompts.append(messages[-1]["content"])

        class R:
            pass
        r = R()
        r.choices = [R()]
        r.choices[0].message = R()
        r.choices[0].message.content = self.answers.pop(0)
        return r


def test_option_aware_hint_validates_with_options(monkeypatch):
    from Fuzz4All.huf_saem import phase1_target_hints as th
    seen = []

    def fake_check(target, source):
        seen.append(o.parse_options(source))
        return ("-ffast-math" in o.parse_options(source), "", [])

    ans = json.dumps({"triggerable": True, "options": ["-O2", "-ffast-math", "-fdump-tree-all"],
                      "why": "w", "hint": "h", "example": "double f(double x){return x*0.0;}"})
    target = {"id": "matchpd:1", "kind": "matchpd", "match_pd_lines": [1, 3], "rule": "(simplify ...)",
              "comment": "", "for_headers": []}
    g = th.HintGenerator(client=_FakeClient([ans]), option_aware=True)
    monkeypatch.setattr(g, "_check", fake_check)
    h = g.hint_for(target, retries=0)
    assert h["validated"] and h["options"] == ["-O2", "-ffast-math"] and h["options_dropped"] == ["-fdump-tree-all"]
    assert seen == [["-O2", "-ffast-math"]]
    p = g.client.prompts[0]
    assert '"options"' in p and "-ffp-contract=fast" in p and "(no special -m flags)" not in p

    plain = th.HintGenerator(client=_FakeClient([ans]))
    assert '"options"' not in plain._user_prompt(target), "default mode keeps the original prompt"


def test_gated_targets_extracted_with_required_options(tmp_path, monkeypatch):
    from Fuzz4All.huf_saem import phase1_function_targets as ft
    src = "static int\nlower_omp_thing (int a)\n{\n  int r = a;\n  r += 1;\n  r += 2;\n  return r;\n}\n"
    (tmp_path / "omp-low.cc").write_text(src)
    (tmp_path / "tree-ssa-x.cc").write_text("static int\nverify_thing (int a)\n{\n  int r = a;\n  r += 1;\n  r += 2;\n  return r;\n}\n")
    monkeypatch.setattr(ft, "SRC", str(tmp_path) + "/")
    monkeypatch.setattr(ft, "demangle", lambda names: {n: n for n in names})   # names below are already demangled
    names = {"omp-low.cc": "lower_omp_thing(int)", "tree-ssa-x.cc": "verify_thing(int)"}
    cov = {f: {"lines": {4: 0, 5: 0, 6: 0, 7: 0}, "fns": [(2, 8, names[f], 0)]} for f in names}
    assert ft.extract_targets(cov) == [], "without gating both are skipped"
    ts = {t["file"]: t for t in ft.extract_targets(cov, include_gated=True)}
    assert ts["omp-low.cc"]["kind"] == "gated" and ts["omp-low.cc"]["required_options"] == ["-fopenmp"]
    assert ts["tree-ssa-x.cc"]["required_options"] == ["-fchecking"]
    sel = ft.select(list(ts.values()), per_kind=10, kinds=["gated"])
    assert len(sel) == 2


# -- step 3: option mutation -------------------------------------------------------


def test_option_mutation_changes_options_not_program(monkeypatch):
    import Fuzz4All.huf_saem.phase2_regression_seeds as p2
    monkeypatch.setattr(p2, "runs_on_host", lambda opts: not any("avx512" in x for x in opts))
    calls = []
    seed = Seed("s", "opt/pr1.C", o.set_options(BODY, ["-O3", "-fno-inline"]), "run")
    pool = [("-funroll-loops", 5.0), ("-mavx512f", 50.0), ("-O1", 2.0), ("-fipa-pta", 1.0)]
    eng = RegressionSeedEngine([seed], lambda p, n: calls.append(p) or [], batch_size=5, mutate_ratio=1.0,
                               option_pool=pool, p_options=1.0, dedupe=True, rng=random.Random(7))
    eng.next_batch()
    batch = eng.next_batch()
    assert batch and not calls, "option mutation never calls the LLM"
    opts_seen = set()
    for code, meta in batch:
        assert o.strip_options(code) == BODY, "program text unchanged"
        new = o.parse_options(code)
        assert new != ["-O3", "-fno-inline"] and meta["op"] == "options" and meta["options"] == new
        assert not any("avx512" in x for x in new), "options the host cannot run are never chosen"
        assert len(new) <= 6
        opts_seen.add(tuple(new))
    assert len(opts_seen) == len(batch), "no duplicate option sets in a batch"
    assert eng.counts["option_mutants"] == len(batch)


def test_option_mutation_off_by_default_and_no_rng_draw():
    a = RegressionSeedEngine([Seed("s", "x/1.C", BODY, "run")], lambda p, n: [], rng=random.Random(1))
    b = RegressionSeedEngine([Seed("s", "x/1.C", BODY, "run")], lambda p, n: [], rng=random.Random(1),
                             p_options=0.5)               # no pool -> disabled
    assert b.p_options == 0.0 and a.rng.random() == b.rng.random()


def test_option_pool_built_by_coordinator(tmp_path):
    from Fuzz4All.huf_saem.huf_saem_coordinator import HUFSAEMCoordinator
    hints = tmp_path / "h.jsonl"
    hints.write_text(json.dumps({"id": "x", "validated": True, "options": ["-ffast-math", "--param", "max-unroll-times=4"]})
                     + "\n" + json.dumps({"id": "y", "validated": False, "options": ["-fwhatever-unvalidated"]}) + "\n")
    seeds = [Seed("s", "x/1.C", o.set_options(BODY, ["-O3", "-DFOO=1", "-fno-tree-vrp"]), "run")]
    c = HUFSAEMCoordinator.__new__(HUFSAEMCoordinator)
    pool = dict(c._build_option_pool({"option_pool_hints": [str(hints)]}, seeds))
    assert pool["-O3"] >= 2 and "-fno-tree-vrp" in pool and "-ffast-math" in pool
    assert "--param=max-unroll-times=4" in pool
    assert "-DFOO=1" not in pool and "-O2" not in pool and "-fwhatever-unvalidated" not in pool


def test_effective_options_treats_O_as_O1():
    assert o.canonical_level("-O") == "-O1" and o.canonical_level("-O3") == "-O3"
    assert o.effective_options(["-O", "-fno-inline"]) == o.effective_options(["-fno-inline", "-O1"])
    assert o.effective_options([]) == o.effective_options(["-O2"]) == ["-O2"]
    assert o.effective_options(["-Os"]) != o.effective_options(["-Oz"])


def test_option_mutation_never_swaps_O_and_O1(monkeypatch):
    # Pool holds both spellings; every mutant must compile differently from
    # its parent (a -O <-> -O1 swap is a no-op in GCC).
    pool = [("-O", 50.0), ("-O1", 50.0), ("-fipa-pta", 1.0)]
    for start in (["-O", "-fno-inline"], ["-O1", "-fno-inline"]):
        seed = Seed("s", "opt/pr1.C", o.set_options(BODY, start), "run")
        eng = RegressionSeedEngine([seed], lambda p, n: [], batch_size=5, mutate_ratio=1.0,
                                   option_pool=pool, p_options=1.0, dedupe=True, rng=random.Random(3))
        eng.next_batch()
        made = 0
        for _ in range(40):                   # None once dedupe exhausts the small pool
            for code, meta in eng.next_batch() or []:
                made += 1
                new = o.parse_options(code)
                assert o.effective_options(new) != o.effective_options(start), meta["options_change"]
        assert made >= 5
