"""Diverse step-0 generation: normalisation, dedup gate, strategies, prompts."""

from __future__ import annotations

from Fuzz4All.huf_saem.diverse_generation import (
    DedupIndex,
    DiverseGenerator,
    normalise_tokens,
)

A = """#include <bits/stdc++.h>
int main() { int total = 0; for (int i = 0; i < 10; ++i) total += i * 3; std::cout << total; }
"""
A_RENAMED = """#include <bits/stdc++.h>
// a comment
int main() { int s = 0; for (int k = 0; k < 99; ++k) s += k * 7; std::cout << s; }
"""
B = """#include <bits/stdc++.h>
struct P { double x; };
int main() { std::vector<P> v(4); double acc = 0.5; for (auto &p : v) acc += p.x; printf("%f", acc); }
"""


def wrap(s):
    return f"/* {s} */"


def make(**cfg):
    base = {"seed": 1, "min_pool": 2, "max_retries": 2}
    base.update(cfg)
    return DiverseGenerator(base, "// SEP", "#include <bits/stdc++.h>", wrap)


def test_normalise_ignores_names_literals_comments_keeps_std():
    assert normalise_tokens(A) == normalise_tokens(A_RENAMED)
    assert "cout" in normalise_tokens(A)          # std:: names kept
    assert normalise_tokens(A) != normalise_tokens(B)


def test_dedup_exact_and_distinct():
    idx = DedupIndex(0.8)
    idx.add(A)
    assert idx.check(A_RENAMED)[:2] == (True, "exact")
    assert idx.check(B)[0] is False


def test_fresh_prompt_has_requirements_focus_and_no_previous_program():
    g = make()
    prompt, s, focus = g.build_prompt("fresh")
    assert s == "fresh" and "Requirements" in prompt and f"Focus: {focus}" in prompt
    assert prompt.endswith("// SEP\n#include <bits/stdc++.h>")


def test_directed_and_combine_fall_back_to_fresh_without_pool():
    g = make(strategy_weights={"fresh": 0, "directed": 1, "combine": 0})
    assert g.choose_strategy() == "fresh"
    g.accept("int main(){return 1;}")
    g.accept("int main(){return 2;}")
    assert g.choose_strategy() == "directed"
    prompt, _, focus = g.build_prompt()
    assert "rewrites the previous generation" in prompt and focus in prompt


def test_focus_drawn_without_replacement():
    g = make()
    seen = [g.next_focus() for _ in range(420)]
    assert len(set(seen)) == 420


def test_generate_regenerates_duplicates():
    g = make()
    outs = iter([A, A_RENAMED, B])
    first, _ = g.generate(lambda p, o: next(outs))
    second, info = g.generate(lambda p, o: next(outs))
    assert first == A and second == B and info["attempt"] == 1
    assert g.stats["rejected_exact"] == 1


def test_dedup_preload_rejects_programs_from_earlier_corpus(tmp_path):
    (tmp_path / "0.fuzz").write_text(A)
    g = make(dedup_preload=[str(tmp_path)])
    assert g.preloaded == 1
    outs = iter([A_RENAMED, B])
    code, info = g.generate(lambda p, o: next(outs))
    assert code == B and info["attempt"] == 1 and g.pool == []
