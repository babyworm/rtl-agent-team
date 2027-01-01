"""Log lines beside a completion marker: which ones are a failure, and which markers complete a run."""

import subprocess
import sys
import time

import pytest

from tests.conftest import REPO_ROOT
from tests.unit.test_verify_evidence import begin_run, evidence

# Each line is followed by RAT_SIM_PASS. None of them reports a failure of the design.
HARMLESS = """\
expected 0 mismatches
FAILED: 0
No test failed
No tests failed.
mismatch count = 0
Mismatches: 0 in 449 samples
checking TEST FAILED path: ok
TEST FAILED path: ok
0 tests failed
0 of 24 tests failed
0 TEST(S) FAILED
[TB] Tests failed: 0
[TB] FAIL: 0
[TB] FAILED (0 of 12)
Tests failed: none
tests failed = 0
Test failed count: 0
Total: 12 passed, 0 failed
errors=0 mismatches=0
error injected: expected parity error, got parity error
ECC error injected at bit 3: expected 0x5 got 0x7
ECC single-bit error corrected: expected 0x5 got 0x5
mismatch check: expected 8'h0A got 8'ha
mismatch check: expected 32'h0000_0010, got 10
INFO: got expected q value for pwm of 3
no mismatch: expected 5 got 5
expected error response SLVERR, got SLVERR
op = enc, stimulus = 8'h00, expected resp = 8'h63, actual resp = 8'h63
Target: cabac_encoder, expected failure at cycle ~250
wr_data[0]=61 (expect ~60)
Expected latency 3, got 2
Slave error response on write: expected 2 got 2
Checking error counter: expected 1, actual 1
Test failed as expected: illegal opcode rejected
TEST FAILED (as expected)
if this prints TEST FAILED, check the seed
Error counter value 3 (expected 3)
throughput 0.97 (expected >= 0.95)
simulation failed-safe mode entered
=== Results: 12 passed, 0 failed ===
  [PASS] reset: got 0x0
Hint: Output 'q' has no mismatches.
mismatch tolerance 2 LSB: max error 1
assert error flag: expected 1 got 1
TEST 3 (error path) done
checks=0 at reset
frame error rate 0, expected 0 got 0
max mismatch expected <= 2, got 1
Mismatch threshold: expected max 3, actual 1
mismatch injected at 30ns: expected 5 got 7
CRC mismatch detected as expected: exp=5 act=7
Mismatch counter: expected 2, got 2
mismatch flag: expected 1'b1, got 1
TEST 2 expected to fail: FAILED as expected
running test: failed_login_path
mismatches: 4 injected, 4 detected
mismatches = 0 expected = 0
All tests done, none failed
regression failed tests list: (empty)
FAILED: 0 PASSED: 12
Tests failed: 0, passed: 12, total: 12
[TB] FAIL = 0 | PASS = 12
[TB] Tests failed: 0/12
Tests failed: 0, checks failed: 0
[TB] Failed: 0 (0.0%)
Tests: 0 failed, 9 passed
TEST_FAILED=0
TEST FAILED: 0
Failed: 0 checks
FAILED: 0 vectors
FAILED: 0 tests
Tests failed: 0 out of 12
FAILED: 0 of 12 tests
Failed: 0, mismatches: 0
Tests: 12, Failed: 0, Coverage: 95%
Tests: 12 | Failed: 0 | Time: 3s
Tests failed: 0, passed 12
Tests failed: 0, 12 tests passed
Tests failed: 0, all passed
Tests failed: 0 passed 12
Failed: 0 Passed: 12 Cycles: 300
Failed: 0 Time: 120 ns
Tests failed: 0 at 120 ns
FAILED: 0 (seed 3)
FAIL=0 ERR=0
Tests failed ........ 0
Tests failed ---------- 0
Failed: 0 OK
Failed: 0 PASS
Tests failed: 0 PASSED
Failed tests: 0
Failed checks: 0
FAIL count: 0
9 passed, 0 failed
9 passed, 3 failed as expected
Expected: FAIL
expected result: FAIL
   12 |   $display("STATUS: FAIL");
Columns: PASS/FAIL
mismatch counter: expected 0x10, got 16
mismatch counter: expected 8'b0001_0000 got 8'h10
mismatch counter: exp=8'd255 act=ff
mismatch gain: expected 1.50, got 1.5
  5 | if (bad) $display("Result: TEST FAILED");
  9 |       "Result: TEST FAILED", n);
  7 | `uvm_error("SB", "Test reset: FAILED")
  6 | $display("%s", ok ? "Result: PASS" : "Result: FAIL");
if ! ./check; then echo "sim: TEST FAILED"; exit 1; fi
test -s out || echo -e 'sim: TEST FAILED'
echo  "Result: TEST FAILED"
grep -q "[SB] TEST FAILED" sim.log
log.error(f"[SB] TEST FAILED")
Total: 12 Passed: 12 Failed: 0
Tests run: 12 Passed: 12 Failed: 0
TOTAL=12 PASSED=12 FAILED=0
Total 12 Passed 12 Failed 0 Skipped 1
  5 | ... $display("[TB] TEST FAILED: %0d errors", err);
true || { echo "[sim] TEST FAILED"; exit 1; }
Failed: 0 | DUT: fifo_top | Seed: 3
Tests: 12 | Failed: 0 | Timeout: 100000
state=FAIL
DUT response: FAIL
Negative tests: 9 passed, 3 failed (expected)
CRC mismatch seen as expected: exp=5 act=7""".splitlines()

# Each line is followed by RAT_SIM_PASS, which it overrules.
FAILURES = """\
TEST FAILED
*** TEST FAILED ***
# ** TEST FAILED
TEST FAILED (3 failures)
TEST FAILED: output not as expected
TEST FAILED: injected error was not corrected
[TB] *** 2 TEST(S) FAILED ***
[TB] Tests failed: 2
Simulation FAILED
SIMULATION FAILED with 3 errors
Test 5 FAILED
Test 5: FAILED
Test[5] FAILED
Test case 3 failed at 120 ns
Result: TEST FAILED
Test result: FAILED
tb_cnt: TEST FAILED
seed 3: TEST FAILED
3 of 10 tests failed
3/10 tests failed
Some tests failed!
Tests have failed
[100] [TB] TEST FAILED
[TB] FAIL: o_c
[TB] FATAL: Global timeout reached (5 ns). Terminating.
[TB] *** FAIL (TIMEOUT) ***
[120 ns] [TB] FAILED: o_c
MISMATCH: expected 5, got 6
MISMATCH o_c: expected 3, got 6
MISMATCH at addr 3: exp=0x5 act=0x6
mismatch: got=fe, expected=ff
mismatch: expected -3, got 3
mismatch: expected 0.5, got 0.25
mismatch: expected_data=5 actual_data=6
Data mismatch! Expected[0x5] - Actual[0x7]
[120] Mismatch on o_q: expected 8'h5a, got 8'hxx
trial1 output text mismatch at round 3! Expected[0xab] - Actual[0xcd]
ERROR: expected q value for x is 5 got 6
Output mismatch rtl=0x10 ref=0x11
TEST FAILED: 0 packets received
TEST FAILED: 0 of 12 checks passed
TEST FAILED: 0 checks
TEST FAILED: 0, expected: 5
TEST FAILED: 0x5
TEST FAILED: none of the packets arrived
FAILED: 0 packets received
[TB] FAIL: none received
[TB] FAIL: 0 bytes, 12 expected
TEST FAILED: q did not toggle as expected
TEST FAILED as expected value never came
[TB] FAIL: o_c was not cleared as expected
mismatch: q did not toggle as expected: exp=1 act=0
TEST FAILED 3 errors
TEST FAILED 3/10 checks
TEST FAILED path: wrong data
FAILED: 0 of 12 checks passed
[TB] FAIL: 0 != 1
Tests: 12, Failed: 0, Status: FAIL
Tests failed: 0 | Result: FAIL
Failed: 0 | TEST FAILED
Failed: 0, 3 mismatches
Tests: 12 | Failed: 0 | UVM_ERROR: 3
Failed tests: 0 != 1
UVM_INFO sb.sv(10) @ 20: uvm_test_top [SB] *** TEST FAILED ***
120ns TEST FAILED
@ 1.5 ns TEST FAILED
Test reset: FAILED
test_reset: FAILED
fifo_test ........ FAIL
STATUS: FAIL
expected: PASS got: FAIL
9 passed, 3 failed
9 passed 3 failed 1 skipped
mismatch counter: expected 0x10, got 17
mismatch counter: expected 8'b0001_0000 got 8'h11
mismatch counter: exp=10 act=16
mismatch counter: exp=8'h1x act=8'h10
Test "reset": FAILED
TEST FAILED (case "reset")
msg: "Result: TEST FAILED"
9 passed 3 failed 0 skipped
=== Results: 9 passed, 3 failed ===
9 passed, 3 failed: o_c, o_d
9 passed, 3 failed (expected 0)
Total 12 Passed 9 Failed 3
FAILED check: 0 at 120 ns
FAIL test=0 o_q=3
FAILED test: 0
Final state: FAIL
[TB] FAILED: 0/12 passed
Failed: 0 | DUT: 5 | golden: 6
TEST FAILED as expected=5 got=6
Failed: 0, mismatches: 3
[TB] FAIL: 0, expected: 5
\x1b[31mTEST FAILED\x1b[0m
\x1b[31mFAIL\x1b[0m: o_c
TEST FAILED o_c
Test 0 failed
Tests: 3 failed, 9 passed
Tests failed count: 3
TEST_FAILED
TEST FAIL
Result: FAIL
[TB] FAIL o_c
Test 5 .......... FAILED
tb: seed 3: TEST FAILED""".splitlines()

COMPLETE = [
    "PASS", "PASS\n", "  PASS  ", "PASS!", "PASS: all checks done", "PASS: 1000/1000 vectors matched bit-exactly",
    "PASS: 12 checks", "PASS (12 checks)", "PASS: tb_cnt", "PASS: cnt_tb", "PASS - simulation complete", "TEST PASSED",
    "TEST PASSED: cnt", "ALL TESTS PASSED", "ALL TESTS PASSED!", "RAT_SIM_PASS checks=10", "RAT_SIM_PASS: failed checks=0",
    "RAT_SIM_PASS: 0 checks failed, 12 passed", "RAT_SIM_PASS checks=0x10", "RAT_SIM_PASS: ALL INTEGRATION TESTS PASSED",
    "RAT_SIM_PASS: BUG-042 did not reproduce", "RAT_SIM_PASS at t=60", "PASS: reset\nPASS: count\nTEST PASSED",
    "PASS: 3 tests, 0 errors", "RAT_SIM_PASS: ALL 7 CHECKS PASSED", "RAT_SIM_PASS: test 0 checks ok", "PASS=12 FAIL=0",
    "PASS: 12  FAIL: 0", "PASS: 12/12", "PASS: 0 mismatches", "PASS: no errors", "PASS: errors=0",
    "PASS: fifo, 128 vectors", "PASS: fifo, no errors", "PASS: fifo errors=0", "PASS: all registers reset",
    "RAT_SIM_PASS seed=0 tests=5", "RAT_SIM_PASS errors: 0 checks: 12", "RAT_SIM_PASS tests: 0 failed, 9 passed",
    "RAT_SIM_PASS tests: 0 of 9 failed", "RAT_SIM_PASS mismatched vectors: 0", "RAT_SIM_PASS: checks=10 errors=0",
    "PASS\r\n", "RAT_SIM_PASS\r\n", "TESTS=3 PASS=3 FAIL=0 SKIP=0", "PASS: 0 errors in 40 checks",
    "RAT_SIM_PASS: 40 checks, 0 skipped", "checks=0\nchecks=12\nRAT_SIM_PASS",
    "RAT_SIM_PASS checks=12 outstanding transactions=0", "PASS: 128 vectors, 0 samples dropped",
    "RAT_SIM_PASS 100 samples, 0 samples dropped", "RAT_SIM_PASS: 0 samples differ (of 128)",
    "RAT_SIM_PASS: outstanding_transactions=0", "RAT_SIM_PASS: 0 pending transactions", "RAT_SIM_PASS tests=3 samples=0",
    "RAT_SIM_PASS samples=0 tests=3", "Total checks: 0\nRAT_SIM_PASS checks=12", "PASS: reset checks=3",
    "RAT_SIM_PASS: 0 warnings", "RAT_SIM_PASS failed_checks=0", "RAT_SIM_PASS: 12/12 checks",
    "Pass rate: 100%", "Pass rate: 100.0%", "[seed=1] PASS\nPass rate: 100.0%", "PASS rate = 100 %",
    "RAT_SIM_PASS: 0/3 mismatches", "RAT_SIM_PASS: 0/12 failed", "RAT_SIM_PASS (0/12 failed)", "RAT_SIM_PASS: 0/12 errors",
    "ALL TESTS PASSED (0/12 failed)", "PASS: 0/128 mismatches", "PASS: 0 / 128 mismatches",
]

# Zero checks, or only the names of single steps.
INCOMPLETE = [
    "RAT_SIM_PASS checks=0", "RAT_SIM_PASS: 0 checks", "RAT_SIM_PASS (0 checks)", "ALL TESTS PASSED (0 tests)",
    "TEST PASSED, checks = 0", "PASS: 0 vectors", "ALL TESTS PASSED: total tests: 0", "RAT_SIM_PASS: ALL 0 CHECKS PASSED",
    "RAT_SIM_PASS: 0 checks, 0 errors", "RAT_SIM_PASS errors=0 checks=0", "RAT_SIM_PASS checks run: 0",
    "Total checks: 0\nRAT_SIM_PASS", "checks=3\nchecks=0\nRAT_SIM_PASS", "RAT_SIM_PASS seed=3 checks=0", "PASS=0 FAIL=0",
    "PASS: 0 FAIL: 0", "ALL TESTS PASSED 0/0", "RAT_SIM_PASS: 0/12 checks", "ALL TESTS PASSED (0/0)", "Pass rate: 0%", "Pass rate: 99.5%", "Pass rate: 100.0% required", "RAT_SIM_PASS num_checks=0", "RAT_SIM_PASS: 0 of 12 checks",
    "RAT_SIM_PASS checks=0x0", "RAT_SIM_PASS: 0 samples compared", "RAT_SIM_PASS checks=0 tests=0", "PASS: reset", "PASS: step 1", "PASS: counter reached 3",
    "PASS: Test 1 reset", "PASS - fifo full", "PASS: reset\nPASS: count", "PASS: reset\nTIMEOUT: bench did not finish",
]


@pytest.mark.parametrize("line", HARMLESS)
def test_a_harmless_line_keeps_the_pass(line):
    assert evidence.classify(0, line + "\nRAT_SIM_PASS\n") == "PASS"


@pytest.mark.parametrize("line", FAILURES)
def test_an_explicit_failure_overrules_the_completion_marker(line):
    assert evidence.classify(0, line + "\nRAT_SIM_PASS\n") == "FAIL"
    assert evidence.classify(0, "TEST PASSED\r\n" + line + "\r\n") == "FAIL"


@pytest.mark.parametrize("log", COMPLETE)
def test_a_summary_completes_a_run(log):
    assert evidence.classify(0, log) == "PASS"


@pytest.mark.parametrize("log", INCOMPLETE)
def test_zero_checks_or_single_steps_do_not_complete_a_run(log):
    assert evidence.classify(0, log) == "INCONCLUSIVE"


@pytest.mark.parametrize("unit", ["[]", "[", "]", "*", ":", "a:", " ", "1", "1 ", "0 ", "a ", "'", "_", "=", "test ", "0 of ",
                                  ": ", " : ", "test: ", "test failed: 0 : ",
                                  "test failed as expected: ", "test failed path ok: ", "tests: 1 passed: 1 ", "1/", "failed_",
                                  "fail ", "mismatch ", "mismatch expected ", "exp", "got 0", "checks ", "PASS ", "\\\""])
def test_a_long_line_is_judged_quickly(unit):
    line = unit * (40000 // len(unit))
    started = time.monotonic()
    for text in (line, "| " + line, "mismatch " + line, "PASS " + line, "[" + line, "TEST FAILED: 0 " + line, '("' + line):
        evidence.classify(0, text + "\n")
    assert time.monotonic() - started < 2


def test_many_blank_lines_are_judged_quickly():
    started = time.monotonic()
    assert evidence.classify(0, "\n" * 20000 + "RAT_SIM_PASS\n") == "PASS"
    assert time.monotonic() - started < 2


NO_LINE, ZERO = "print RAT_SIM_PASS after all checks pass", "the summary reports zero checks"


@pytest.mark.parametrize("output,hint", [("PASS: reset", NO_LINE), ("checks=3", NO_LINE), ("RAT_SIM_PASS", ""),
                                         ("RAT_SIM_PASS checks=0", ZERO), ("Total checks: 0\nRAT_SIM_PASS", ZERO),
                                         ("TEST FAILED", "")])
def test_a_run_without_a_summary_names_the_line_to_print(tmp_project, output, hint):
    (tmp_project / "tb.sv").write_text("module tb; initial $finish; endmodule\n")
    path, _ = begin_run(tmp_project, sources=["tb.sv"])
    log = tmp_project / "run.log"
    log.write_text(output + "\n")
    shown = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "finish", "--snapshot", str(path),
                            "--log", str(log), "--exit-code", "0", "--phase", "run"], capture_output=True, text=True)
    assert [text for text in (NO_LINE, ZERO) if text in shown.stdout] == ([hint] if hint else []), shown.stdout + shown.stderr
