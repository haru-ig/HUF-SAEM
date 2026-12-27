"""Control programs for the differential oracle.

The oracle is only useful if it does two things at once: report programs whose
behaviour really does depend on the optimisation level, and stay quiet about
programs whose own undefined behaviour explains the difference. Both halves
have failed silently before -- a missing libasan made the UB gate pass
everything, and running with stdin closed turned ordinary `std::cin >> n`
programs into a flood of fake miscompilations -- and in both cases the output
looked plausible. A dead detector and a clean corpus are indistinguishable
from the summary line, so each half is pinned here with a program whose
verdict is known in advance.

Needs GCC 12+ on PATH (gcc14-g++ on the Amazon Linux 2023 host); skipped
otherwise, since the uninitialised-read gate cannot run without it.
"""

from __future__ import annotations

import shutil

import pytest

from Fuzz4All.huf_saem.oracle import DifferentialOracle

GCC12_PLUS = ["gcc14-g++", "g++-14", "g++-13", "g++-12"]


def _compiler() -> str:
    for candidate in GCC12_PLUS:
        if shutil.which(candidate):
            probe = DifferentialOracle(compilers=[candidate])
            if probe.compilers and probe.supports_uninit_gate(candidate):
                return candidate
    pytest.skip("no GCC 12+ on PATH; the uninitialised-read gate cannot run")


@pytest.fixture(scope="module")
def oracle():
    return DifferentialOracle(compilers=[_compiler()], bug_dir=None)


def _check(oracle, tmp_path, name, source):
    path = tmp_path / f"{name}.fuzz"
    path.write_text(source)
    return oracle.check(str(path))


# -- sensitivity: real divergence must still be reported ---------------------

def test_optimisation_dependent_output_is_reported(oracle, tmp_path):
    """A defined program whose output depends on -O level is a wrong_code hit.

    __builtin_constant_p is the honest stand-in for a miscompilation: it
    folds to 0 unoptimised and 1 once the optimiser can see through x, with
    no undefined behaviour anywhere. That makes it the one control that
    proves the UB gates did not blind the oracle -- it is deterministic,
    sanitizer-clean and insensitive to -ftrivial-auto-var-init, so nothing
    legitimately suppresses it.
    """
    verdict = _check(oracle, tmp_path, "constant_p", """
#include <cstdio>
int main() {
    int x = 42;
    printf("constant_p=%d\\n", __builtin_constant_p(x * 2));
    return 0;
}
""")
    assert verdict.kind == "wrong_code", verdict.summary
    assert verdict.is_bug


def test_hang_only_when_optimised_is_reported(oracle, tmp_path):
    verdict = _check(oracle, tmp_path, "hang_opt", """
#include <cstdio>
int main() {
#ifdef __OPTIMIZE__
    while (1) { }
#endif
    printf("done\\n");
    return 0;
}
""")
    assert verdict.kind == "hang_divergence", verdict.summary


def test_compiler_crash_is_reported_as_ice(oracle, tmp_path):
    """Deep nesting overflows cc1plus's stack under the oracle's own flags.

    GCC exits 1 on an ICE, the same status as a syntax error, so this pins
    the output-scanning classifier rather than the exit code.
    """
    source = "int main() { return " + "(" * 60000 + "1" + ")" * 60000 + "; }\n"
    verdict = _check(oracle, tmp_path, "deep_nesting", source)
    assert verdict.kind in {"ice", "compiler_signal"}, verdict.summary


# -- specificity: the program's own UB must not be reported ------------------

def test_failed_input_read_is_not_a_miscompilation(oracle, tmp_path):
    """The exact false positive that made the first full run worthless.

    With stdin closed the extraction fails, n keeps whatever the stack held,
    and each -O level prints something different -- 50 of these were filed as
    wrong_code before the oracle was given a real input stream. The `n <= 0`
    guard matters: it is what let this shape slip past the
    -ftrivial-auto-var-init gate, because zero and pattern both land on the
    error branch while the uninstrumented build finds a positive value.
    """
    verdict = _check(oracle, tmp_path, "reads_stdin", """
#include <iostream>
#include <vector>
#include <algorithm>
int main() {
    int n;
    std::cout << "Enter the number of elements: ";
    std::cin >> n;
    if (n <= 0) {
        std::cerr << "Invalid number of elements." << std::endl;
        return 1;
    }
    std::vector<int> numbers(n);
    for (int i = 0; i < n; ++i) std::cin >> numbers[i];
    std::cout << *std::max_element(numbers.begin(), numbers.end()) << "\\n";
    return 0;
}
""")
    assert not verdict.is_bug, f"input-dependent program reported as {verdict.kind}"


def test_address_leak_is_not_a_miscompilation(oracle, tmp_path):
    """A printed pointer value differs by -O level because the layout moved.

    The determinism gate is meant to drop these, but it compares two runs of
    the same binary -- which only varies if the address does. gcc14-g++ links
    non-PIE by default on this host, pinning the literal at link time, so the
    gate passed and the program was filed as wrong_code. Building PIE lets
    ASLR move it between runs, which is what the gate is looking for.
    """
    verdict = _check(oracle, tmp_path, "address_leak", """
#include <cstdio>
int main() {
    const char* s = "Hello, World!";
    printf("%d\\n", (int)(long long)s);
    return 0;
}
""")
    assert not verdict.is_bug, f"address leak reported as {verdict.kind}"


def test_well_defined_program_is_safe(oracle, tmp_path):
    verdict = _check(oracle, tmp_path, "plain", """
#include <cstdio>
int main() {
    long s = 0;
    for (int i = 0; i < 1000; ++i) s += i * i;
    printf("%ld\\n", s);
    return 0;
}
""")
    assert verdict.kind == "safe", verdict.summary


# -- the gates themselves ----------------------------------------------------

def test_uninit_gate_is_actually_available(oracle, tmp_path):
    """Guards the failure mode where a gate silently stops running.

    supports_uninit_gate() returning False is not an error -- it is how an
    older compiler is handled -- so nothing downstream fails when the gate
    disappears. The whole corpus just goes quiet.
    """
    assert oracle.supports_uninit_gate(oracle.compilers[0])


def test_stdin_is_fed_by_default(oracle, tmp_path):
    """Pins the fix itself: programs must not run with stdin closed."""
    assert oracle.stdin_data, "oracle would run programs with stdin closed"
    verdict = _check(oracle, tmp_path, "echo_stdin", """
#include <iostream>
int main() {
    int n = -1;
    std::cin >> n;
    std::cout << (std::cin.fail() ? "no input" : "got input") << "\\n";
    return 0;
}
""")
    assert verdict.kind == "safe", verdict.summary


# -- fixes from the final-experiment triage (2026-12-27) -----------------------
# Each control is a false-positive class that got past the gates in the 5-run
# final experiment (final_experiment_summary/triage/SUMMARY.txt), plus the two
# real GCC bugs it found, which must still be reported.

def test_float_cast_overflow_is_ub(oracle, tmp_path):
    """float->int overflow: not in GCC's -fsanitize=undefined; the largest class."""
    verdict = _check(oracle, tmp_path, "fco", """
#include <cstdio>
int main() { float f = 3.4e38f; int i = (int)f; printf("%d\\n", i); }
""")
    assert verdict.kind == "ub", verdict.summary
    assert "outside the range" in verdict.detail


def test_out_of_bounds_loop_that_hangs_when_optimised_is_ub(oracle, tmp_path):
    """size_t i >= 0 is always true: -O0 segfaults, -O1+ loops forever. The
    -O1 sanitized build hangs too, so only the -O0 gate can see the bad read."""
    verdict = _check(oracle, tmp_path, "oob_hang", """
#include <array>
#include <iostream>
double f(const std::array<double, 5>& c, double x) {
    double r = 0.0;
    for (std::size_t i = 4; i >= 0; --i) r = r * x + c[i];
    return r;
}
int main() {
    std::array<double, 5> c = {1.0, -3.0, 3.0, -1.0, 1.0};
    std::cout << f(c, 2.0) << std::endl;
}
""")
    assert verdict.kind == "ub", verdict.summary


def test_pointer_subtraction_across_objects_is_ub(oracle, tmp_path):
    verdict = _check(oracle, tmp_path, "psub", """
#include <cstdio>
int main() { char a[1], b[1], c[1]; char *p = a, *q = b, *r = c; printf("%td\\n", (p - q) - (p - r)); }
""")
    assert verdict.kind == "ub", verdict.summary


def test_member_initialised_from_later_member_is_ub(oracle, tmp_path):
    verdict = _check(oracle, tmp_path, "member_order", """
#include <cstdio>
struct S { int a, b; S(int x) : a(b), b(x) {} };
int main() { S s(5); printf("%d %d\\n", s.a, s.b); }
""")
    assert verdict.kind == "ub", verdict.summary


def test_warning_gate_flags_printf_type_mismatch(oracle, tmp_path):
    src = tmp_path / "fmt.cpp"
    src.write_text('#include <cstdio>\nint main() { double d = 3.5; printf("%d\\n", d); }\n')
    assert oracle._warning_report(oracle.compilers[0], str(src)) is not None
    ok = tmp_path / "fmt_ok.cpp"
    ok.write_text('#include <cstdio>\nint main() { double d = 3.5; printf("%f\\n", d); }\n')
    assert oracle._warning_report(oracle.compilers[0], str(ok)) is None


def _runs(*outputs):
    from Fuzz4All.huf_saem.oracle import _Config, _Proc
    return [(_Config("g++", f"-O{i}"), _Proc(0, out, "", False, 0.0)) for i, out in enumerate(outputs)]


def test_nondet_filter_drops_seeded_rng(oracle, tmp_path):
    src = tmp_path / "rng.cpp"
    src.write_text("#include <random>\nint main(){ std::mt19937 g(std::random_device{}()); }\n")
    assert oracle._nondet_source_report(str(src), _runs("1\n", "2\n")) is not None


def test_nondet_filter_masks_timing_but_keeps_real_divergence(oracle, tmp_path):
    """A timing line alone is dropped; a different result next to it is not."""
    src = tmp_path / "timing.cpp"
    src.write_text("#include <chrono>\nint main(){ auto t = std::chrono::steady_clock::now(); }\n")
    only_timing = _runs("fib=55\nComputation time: 2 microseconds\n",
                        "fib=55\nComputation time: 1 microseconds\n")
    assert oracle._nondet_source_report(str(src), only_timing) is not None
    real = _runs("fib=55\nComputation time: 2 microseconds\n",
                 "fib=54\nComputation time: 1 microseconds\n")
    assert oracle._nondet_source_report(str(src), real) is None


def test_pie_survives_custom_extra_flags():
    """extra_flags: ["-w"] in a config used to drop -fPIE/-pie silently."""
    from Fuzz4All.huf_saem.oracle import oracle_from_config
    orc = oracle_from_config({"oracle": {"enabled": True, "compilers": [_compiler()], "extra_flags": ["-w"]},
                              "fuzzing": {"output_folder": "/tmp"}})
    assert "-fPIE" in orc.extra_flags and "-pie" in orc.extra_flags


def test_real_gcc_bug_sccp_is_still_reported(oracle, tmp_path):
    """GCC 13+ SCCP final value replacement bug found in the final experiment."""
    verdict = _check(oracle, tmp_path, "sccp", """
#include <cstdio>
__attribute__((noipa)) unsigned long long f() {
  unsigned long long r = 1;
  for (int i = 0; i < 32; ++i) r |= 1 << i;
  return r;
}
int main() { printf("%llx\\n", f()); }
""")
    assert verdict.kind == "wrong_code", verdict.summary


def test_real_gcc_bug_graphite_is_still_reported(oracle, tmp_path):
    """Graphite reduction live-out bug found in the final experiment."""
    verdict = _check(oracle, tmp_path, "graphite", """// huf-options: -floop-nest-optimize
__attribute__((noipa)) double f(int n, int m, double *a) {
  double s = 0.0;
  for (int i = 0; i < n; ++i)
    for (int j = 0; j < m; ++j)
      s += a[i * m + j];
  return s;
}
int main(void) {
  double a[4] = {1,1,1,1};
  if (f(2, 0, a) != 0.0) __builtin_abort();
  return 0;
}
""")
    assert verdict.kind == "wrong_code", verdict.summary
