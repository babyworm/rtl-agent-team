"""Integration tests for run_sim.sh with real simulators."""

import json
import re
import shutil
import subprocess
import sys

import pytest

from tests.conftest import SCRIPTS_DIR, SKILLS_DIR, run_script
from tests.integration.conftest import requires_iverilog, requires_verilator

RUN_SIM = SCRIPTS_DIR / "run_sim.sh"

# Minimal SV testbench that passes
PASSING_TB = """\
module tb_pass;
  initial begin
    $display("TEST PASSED");
    $finish;
  end
endmodule
"""

# SV testbench that fails ($fatal)
FAILING_TB = """\
module tb_fail;
  initial begin
    $display("TEST FAILED");
    $fatal(1, "Intentional failure");
  end
endmodule
"""


@pytest.mark.parametrize("simulator", [
    pytest.param("iverilog", marks=requires_iverilog),
    pytest.param("verilator", marks=requires_verilator),
])
def test_initialized_starter_runs_from_project_root(tmp_path, monkeypatch, simulator):
    installer = SKILLS_DIR / "rat-init-project/scripts/install_project_templates.sh"
    subprocess.run(["bash", str(installer), str(tmp_path)], check=True)
    monkeypatch.setenv("SIM", simulator)
    result = subprocess.run(["make", "sim_example"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=120)
    if simulator == "verilator":
        version = subprocess.check_output(["verilator", "--version"], text=True)
        major, minor = re.search(r"Verilator (\d+)\.(\d+)", version).groups()
        if (int(major), int(minor)) < (5, 2):
            assert result.returncode != 0 and "--sim iverilog" in result.stderr
            return
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RAT_SIM_PASS" in result.stdout


@requires_iverilog
@pytest.mark.skipif(shutil.which("cocotb-config") is None, reason="cocotb not installed")
def test_cocotb_template_compiles_the_nested_starter_filelist(tmp_path):
    skill = SKILLS_DIR / "rat-init-project"
    subprocess.run(["bash", str(skill / "scripts/install_project_templates.sh"), str(tmp_path)],
                   check=True)
    bench = tmp_path / "sim/top"
    shutil.copyfile(skill / "templates/cocotb-makefile", bench / "Makefile")
    (bench / "test_index.py").write_text("""\
import cocotb
from cocotb.triggers import Timer

@cocotb.test()
async def advance_from_reset(dut):
    dut.i_advance.value = 1
    for rst_n, expected in [(0, 0), (1, 1)]:
        dut.clk.value = 0
        dut.rst_n.value = rst_n
        await Timer(1, "ns")
        dut.clk.value = 1
        await Timer(1, "ns")
        assert int(dut.o_index.value) == expected
""")
    result = subprocess.run(["make", "sim_regression", "PREF_SIM=iverilog", "BLK=top",
                             "TOP=module_a_write_index", "MODULE=test_index", "SEEDS=7 11"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    campaign, = (tmp_path / "sim/regression").glob("run_*")
    for seed in (7, 11):
        assert "advance_from_reset" in (campaign / f"seed_{seed}.log").read_text()


@requires_verilator
@pytest.mark.skipif(shutil.which("cocotb-config") is None, reason="cocotb not installed")
def test_coverage_of_a_regression_reaches_the_parser(tmp_path):
    """Regression with two seeds, merge and parse, in a fresh project, with only 0 and 1 on an 8-bit input."""
    installer = SKILLS_DIR / "rat-init-project"
    subprocess.run(["bash", str(installer / "scripts/install_project_templates.sh"), str(tmp_path)], check=True)
    for folder in ("rtl/acc", "sim/acc"):
        (tmp_path / folder).mkdir()
    # The coverage file of a seed must not replace the simulator arguments of the bench.
    (tmp_path / "sim/acc/Makefile").write_text(
        "SIM_ARGS ?= +mode=fast\n" + (installer / "templates/cocotb-makefile").read_text())
    (tmp_path / "rtl/filelist_acc.f").write_text("acc/acc_top.sv\n")
    (tmp_path / "rtl/acc/acc_top.sv").write_text("""\
module acc_top (input logic clk, input logic rst_n, input logic [7:0] i_data, output logic [7:0] o_data);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) o_data <= '0;
    else o_data <= i_data;
  end
endmodule
""")
    (tmp_path / "sim/acc/test_acc.py").write_text("""\
import random
import cocotb
from cocotb.triggers import Timer

@cocotb.test()
async def copies_the_input(dut):
    assert cocotb.plusargs.get("mode") == "fast", cocotb.plusargs
    for rst_n in [0] + [1] * 8:
        value = random.randint(0, 1)
        dut._log.info("vector %d %d", value, random.randint(0, 10 ** 9))
        dut.clk.value = 0
        dut.rst_n.value = rst_n
        dut.i_data.value = value
        await Timer(1, "ns")
        dut.clk.value = 1
        await Timer(1, "ns")
        assert int(dut.o_data.value) == (value if rst_n else 0)
""")
    result = subprocess.run(["make", "sim_regression", "PREF_SIM=verilator", "TOP=acc_top", "BLK=acc",
                             "SEEDS=1 2", "COVERAGE=1"], cwd=tmp_path, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    campaign, = (tmp_path / "sim/regression").glob("run_*")
    vectors = [re.findall(r"vector .*", (campaign / f"seed_{seed}.log").read_text()) for seed in (1, 2)]
    assert len(vectors[0]) == 9 and vectors[0] != vectors[1]
    merged = run_script(SKILLS_DIR / "rtl-p5s-func-verify/scripts/merge_coverage.sh",
                        "--coverage-dir", "sim/coverage/acc", cwd=tmp_path)
    assert merged.returncode == 0 and "Merged 2 coverage files" in merged.stdout, merged.stdout + merged.stderr
    parser = SKILLS_DIR / "rtl-p5s-coverage-analyze/scripts/parse_coverage.py"
    for suffix, toggle, overall in (("dat", "FAIL", "FAIL"), ("info", "N/A", "INCOMPLETE")):
        report = subprocess.run([sys.executable, str(parser), f"sim/coverage/acc/merged.{suffix}"],
                                cwd=tmp_path, capture_output=True, text=True)
        summary = json.loads(report.stdout)["summary"]
        assert report.returncode == 1 and summary["overall_verdict"] == overall, report.stdout
        assert summary["metrics"]["toggle"]["verdict"] == toggle
    bench = ["make", "-C", "sim/acc", "sim", "SIM=verilator", "TOPLEVEL=acc_top"]
    for option, written in (("COVERAGE=", False), ("COVERAGE=1", True)):
        result = subprocess.run([*bench, option], cwd=tmp_path, capture_output=True, text=True, timeout=300)
        assert result.returncode == 0, result.stdout + result.stderr
        assert (tmp_path / "sim/acc/coverage.dat").is_file() is written


@requires_iverilog
class TestIverilogLive:
    """Integration tests with real iverilog."""

    def test_compile_and_run_pass(self, tmp_path):
        sv = tmp_path / "tb_pass.sv"
        sv.write_text(PASSING_TB)
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "tb_pass",
            "--outdir", str(tmp_path / "build"), str(sv),
            timeout=60,
        )
        assert result.returncode == 0
        assert "TEST PASSED" in result.stdout
        assert "Compile OK" in result.stdout

    def test_only_the_requested_top_can_finish_the_simulation(self, tmp_project):
        benches = tmp_project / "benches.sv"
        benches.write_text("""\
module early_smoke;
  initial begin
    #1;
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
module requested;
  initial #2 $fatal(1, "requested bench mismatch");
endmodule
""")
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "requested", str(benches),
            cwd=tmp_project,
        )
        assert result.returncode != 0
        assert "requested bench mismatch" in result.stdout
        assert "verdict=FAIL" in result.stdout

    def test_compile_only(self, tmp_path):
        sv = tmp_path / "tb_pass.sv"
        sv.write_text(PASSING_TB)
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "tb_pass",
            "--outdir", str(tmp_path / "build"), "--compile-only", str(sv),
            timeout=60,
        )
        assert result.returncode == 0
        assert "Compile OK" in result.stdout
        # Should not have run
        assert "TEST PASSED" not in result.stdout

    def test_run_only_requires_recompile_for_legacy_implicit_roots(self, tmp_project):
        sv = tmp_project / "tb_pass.sv"
        sv.write_text(PASSING_TB)
        args = ("--sim", "iverilog", "--top", "tb_pass")
        compiled = run_script(RUN_SIM, *args, "--compile-only", str(sv), cwd=tmp_project)
        assert compiled.returncode == 0, compiled.stderr

        receipt = tmp_project / "sim/build/.rat-build.json"
        build = json.loads(receipt.read_text())
        build["context"] = "iverilog|tb_pass|||0||"  # pre20 compiled every root
        receipt.write_text(json.dumps(build))

        result = run_script(RUN_SIM, *args, "--run-only", cwd=tmp_project)
        assert result.returncode != 0
        assert "compile again" in result.stdout + result.stderr

    def test_compile_error_exits_nonzero(self, tmp_path):
        sv = tmp_path / "bad.sv"
        sv.write_text("module bad; syntax error here; endmodule")
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "bad",
            "--outdir", str(tmp_path / "build"), str(sv),
            timeout=60,
        )
        assert result.returncode != 0

    @pytest.mark.parametrize("flags,failures", [(["--define", "MY_DEFINE"], 0), ([], 1)])
    def test_define_flag(self, tmp_path, flags, failures):
        sv = tmp_path / "tb_define.sv"
        sv.write_text("""\
module tb_define;
  initial begin
`ifdef MY_DEFINE
    $display("RAT_CHECK_POINT define.present 1 0");
`else
    $display("RAT_CHECK_POINT define.present 1 1");
`endif
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
""")
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "tb_define",
            "--outdir", str(tmp_path / "build"),
            *flags, str(sv),
            timeout=60,
        )
        assert f"RAT_CHECK_POINT define.present 1 {failures}" in result.stdout
        assert (result.returncode == 0) == (failures == 0)
        assert ("verdict=FAIL" if failures else "verdict=PASS") in result.stdout

    def test_filelist_integration(self, tmp_path):
        mod = tmp_path / "adder.sv"
        mod.write_text("""\
module adder (
  input  logic [7:0] i_a, i_b,
  output logic [8:0] o_sum
);
  assign o_sum = i_a + i_b;
endmodule
""")
        tb = tmp_path / "tb_adder.sv"
        tb.write_text("""\
module tb_adder;
  logic [7:0] a, b;
  logic [8:0] sum;
  adder u_dut (.i_a(a), .i_b(b), .o_sum(sum));
  initial begin
    a = 8'd10; b = 8'd20;
    #1;
    if (sum == 9'd30) $display("TEST PASSED");
    else $display("TEST FAILED: sum=%0d", sum);
    $finish;
  end
endmodule
""")
        flist = tmp_path / "filelist.f"
        flist.write_text(f"{mod}\n")

        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "tb_adder",
            "--outdir", str(tmp_path / "build"),
            "--filelist", str(flist), str(tb),
            timeout=60,
        )
        assert result.returncode == 0
        assert "TEST PASSED" in result.stdout


@requires_verilator
class TestVerilatorLive:
    """Integration tests with real Verilator."""

    def test_cpp_harness_drives_dut_and_is_bound_to_the_build(self, tmp_path):
        installer = SKILLS_DIR / "rat-init-project/scripts/install_project_templates.sh"
        subprocess.run(["bash", str(installer), str(tmp_path)], check=True)
        harness = tmp_path / "sim/top/tb_top_module.cpp"
        result = subprocess.run(["make", "sim_verilator", "TOP=top_module",
                                 "CPP_HARNESS=sim/top/tb_top_module.cpp"],
                                cwd=tmp_path, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "RAT_SIM_PASS" in result.stdout and "verdict=PASS" in result.stdout
        outdir = tmp_path / "sim/build/verilator"
        build = json.loads((outdir / ".rat-build.json").read_text())
        assert str(harness) in build["sources"]
        assert str(outdir / "vlt/top_module") in build["artifacts"]
        harness.write_text(harness.read_text() + "// edited\n")
        stale = run_script(tmp_path / "scripts/run_sim.sh", "--sim", "verilator", "--top", "top_module",
                           "--outdir", str(outdir), "--run-only", cwd=tmp_path)
        assert stale.returncode != 0 and "compiled sources changed" in stale.stderr

    @pytest.fixture(scope="class")
    def busy_flag(self, tmp_path_factory):
        """A bench with a timescale over RTL without one; +SKIP_RESET selects a faulty DUT."""
        root = tmp_path_factory.mktemp("busy_flag")
        (root / "busy_flag.sv").write_text("""\
module busy_flag #(parameter bit SKIP_RESET = 0) (
  input  logic clk, rst_n, i_set,
  output logic o_busy
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      if (!SKIP_RESET) o_busy <= 1'b0;
    end else if (i_set) o_busy <= 1'b1;
endmodule
""")
        (root / "tb.sv").write_text("""\
`timescale 1ns / 1ps
module tb;
  logic clk, rst_n, good, faulty;
  busy_flag u_good (.clk, .rst_n, .i_set(1'b0), .o_busy(good));
  busy_flag #(.SKIP_RESET(1)) u_faulty (.clk, .rst_n, .i_set(1'b0), .o_busy(faulty));
  initial clk = 1'b0;
  always #5 clk = ~clk;
  initial begin
    rst_n = 1'b0;
    repeat (2) @(posedge clk);
    rst_n = 1'b1;
    @(posedge clk);
    if (($test$plusargs("SKIP_RESET") ? faulty : good) !== 1'b0) $fatal(1, "busy after reset");
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
""")
        args = ("--sim", "verilator", "--top", "tb")
        built = run_script(RUN_SIM, *args, "--compile-only", "busy_flag.sv", "tb.sv", cwd=root, timeout=120)
        if "require Verilator 5.002" in built.stderr:
            pytest.skip("this Verilator cannot run a timed SV bench")
        assert built.returncode == 0, built.stdout + built.stderr
        return lambda *extra: run_script(RUN_SIM, *args, "--run-only", *extra, cwd=root)

    def test_missing_reset_is_reported_and_correct_reset_is_not(self, busy_flag):
        for seed in ("1", "2"):
            faulty = busy_flag("--seed", seed, "--sim-args", "+SKIP_RESET")
            assert faulty.returncode == 0 and "possible missing reset" in faulty.stdout, faulty.stdout
            good = busy_flag("--seed", seed)
            assert good.returncode == 0 and "verdict=PASS" in good.stdout, good.stdout + good.stderr
            assert "missing reset" not in good.stdout

    # Correct designs that hold their start value before or after reset. None may fail.
    CORRECT = {
        "enum_state": ("""\
  typedef enum logic [1:0] {IDLE, RUN, DONE} st_t;
  st_t state, nxt;
  always_comb unique case (state) IDLE: nxt = RUN; RUN: nxt = DONE; DONE: nxt = IDLE; endcase
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) state <= IDLE; else state <= nxt;
  assign o_ok = state != st_t'(3);""", True),
        "opcode_with_valid": ("""\
  typedef enum logic [1:0] {ADD, SUB, AND_} op_t;
  op_t op_q; logic v_q; logic [1:0] y;
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) v_q <= 1'b0; else v_q <= i_valid;
  always_ff @(posedge clk) if (i_valid) op_q <= SUB;
  always_comb unique case (op_q) ADD: y = 2'd0; SUB: y = 2'd1; AND_: y = 2'd2; endcase
  assign o_ok = !v_q || y == 2'd1;""", True),
        "pipelined_sync_reset": ("""\
  typedef enum logic [1:0] {IDLE, RUN, DONE} st_t;
  st_t state, nxt; logic rst_m, rst_sn;
  always_ff @(posedge clk) begin rst_m <= rst_n; rst_sn <= rst_m; end
  always_ff @(posedge clk) if (!rst_sn) state <= IDLE; else state <= nxt;
  always_comb unique case (state) IDLE: nxt = RUN; RUN: nxt = DONE; DONE: nxt = IDLE; endcase
  assign o_ok = state != st_t'(3);""", True),
        "unguarded_assertion": ("""\
  logic [1:0] grant;
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) grant <= '0; else grant <= 2'b01;
  always_comb one_grant: assert ($onehot0(grant)) else $error("two grants");
  assign o_ok = $onehot0(grant);""", True),
        # At start value 1 an active-high reset is already high at time 0: no edge, no reset.
        "active_high_reset": ("""\
  logic slow = 1'b0, rst; logic [1:0] count;
  assign rst = !rst_n;
  always #500 slow = ~slow;
  always_ff @(posedge slow or posedge rst) if (rst) count <= '0; else count <= 2'd1;
  assign o_ok = count != 2'd3;""", False),
        # Verilator 5.020 misses a reset asserted at time 0 until the next clock edge of the
        # domain, so the extra run may warn there.
        "slow_domain": ("""\
  logic slow = 1'b0; logic [1:0] count;
  always #500 slow = ~slow;
  always_ff @(posedge slow or negedge rst_n) if (!rst_n) count <= '0; else count <= 2'd1;
  assign o_ok = count != 2'd3;""", False),
    }

    @pytest.mark.parametrize("design", sorted(CORRECT))
    def test_correct_design_passes_whatever_it_holds_before_reset(self, busy_flag, tmp_path, design):
        body, quiet = self.CORRECT[design]
        (tmp_path / "dut.sv").write_text(
            f"module dut (input logic clk, rst_n, i_valid, output logic o_ok);\n{body}\nendmodule\n")
        (tmp_path / "tb.sv").write_text("""\
`timescale 1ns / 1ps
module tb;
  logic clk, rst_n, valid, ok;
  dut u_dut (.clk, .rst_n, .i_valid(valid), .o_ok(ok));
  initial clk = 1'b0;
  always #5 clk = ~clk;
  initial begin
    rst_n = 1'b0; valid = 1'b0;
    repeat (5) @(negedge clk);
    rst_n = 1'b1;
    repeat (3) @(negedge clk);
    valid = 1'b1;
    repeat (5) begin @(negedge clk); if (ok !== 1'b1) $fatal(1, "wrong value"); end
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
""")
        result = run_script(RUN_SIM, "--sim", "verilator", "--top", "tb", "--trace", "dut.sv", "tb.sv",
                            cwd=tmp_path, timeout=120)
        assert result.returncode == 0 and "verdict=PASS" in result.stdout, result.stdout + result.stderr
        assert not quiet or "missing reset" not in result.stdout, result.stdout

    def test_failing_concurrent_assertion_fails_the_run(self, busy_flag, tmp_path):
        """Verilator before 5.038 ignores assertions unless the build asks for them."""
        (tmp_path / "tb.sv").write_text("""\
module tb;
  logic clk = 1'b0;
  always #5 clk = ~clk;
  never_true: assert property (@(posedge clk) 1'b0) else $fatal(1, "assertion ran");
  initial begin
    #100 $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
""")
        args = ("--sim", "verilator", "--top", "tb", "tb.sv")
        checked = run_script(RUN_SIM, *args, cwd=tmp_path, timeout=120)
        assert checked.returncode != 0 and "assertion ran" in checked.stdout, checked.stdout + checked.stderr
        silent = run_script(RUN_SIM, *args, "--tool-args", "--no-assert", cwd=tmp_path, timeout=120)
        assert silent.returncode == 0, silent.stdout + silent.stderr

    def test_timescale_free_rtl_keeps_the_precision_of_the_bench(self, busy_flag, tmp_path):
        """At 1ns precision #2.5 rounds to 3 ns; a finer default precision would keep 2.5."""
        (tmp_path / "divider.sv").write_text("""\
module divider (input logic clk, output logic o_q);
  initial o_q = 1'b0;
  always_ff @(posedge clk) o_q <= ~o_q;
endmodule
""")
        (tmp_path / "tb.sv").write_text("""\
`timescale 1ns / 1ns
module tb;
  logic clk, q;
  longint start;
  divider u_dut (.clk, .o_q(q));
  initial clk = 1'b0;
  always #2.5 clk = ~clk;
  initial begin
    @(posedge clk);
    start = $time;
    repeat (10) @(posedge clk);
    if ($time - start != 60) $fatal(1, "10 clocks took %0d ns", $time - start);
    $display("RAT_SIM_PASS at t=%0t", $time - start);
    $finish;
  end
endmodule
""")
        result = run_script(RUN_SIM, "--sim", "verilator", "--top", "tb", "divider.sv", "tb.sv",
                            cwd=tmp_path, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "RAT_SIM_PASS at t=60\n" in result.stdout

    @pytest.mark.parametrize("template", [
        "rtl-p4s-unit-test/templates/sv-testbench-template.sv",
        "rtl-p5s-integration-test/templates/integration-tb-template.sv",
    ], ids=["unit", "integration"])
    def test_template_example_checks_compile_as_written(self, busy_flag, tmp_path, template):
        """Uncomment the example check() calls; they pass narrow signals to 64-bit arguments."""
        (tmp_path / "dut.sv").write_text("""\
module leaf (input logic [31:0] i_data, output logic [31:0] o_data, output logic [1:0] o_state);
  assign o_data = i_data;
  assign o_state = 2'd0;
endmodule
module dut (input logic sys_clk, sys_rst_n);
  logic [31:0] between, last;
  logic [1:0] state_a, state_b;
  leaf u_moduleA (.i_data(32'd5), .o_data(between), .o_state(state_a));
  leaf u_moduleB (.i_data(between), .o_data(last), .o_state(state_b));
  wire unused = &{1'b0, sys_clk, sys_rst_n, last, state_a, state_b};
endmodule
""")
        body = (SKILLS_DIR / template).read_text()
        for name in ("MODULE_NAME", "TOP_NAME"):
            body = body.replace("{{%s}}" % name, "dut")
        body = body.replace("{{DOMAIN}}", "sys")
        body, examples = re.subn(r"^( +)// (.*\bcheck\(\".*;)$", r"\1\2", body, flags=re.M)
        assert examples >= 3
        body = body.replace("  // ─── Signals", """\
  typedef enum logic [1:0] {ST_IDLE, ST_ACTIVE} state_e;
  state_e o_state = ST_ACTIVE;
  logic [7:0] i_data = '1, expected_zero = '0, expected_max = '1, expected_from_ref = '1;
  wire [7:0] o_result = i_data;
  // ─── Signals""", 1)
        top = re.search(r"^module (\w+);", body, re.M)[1]
        (tmp_path / "tb.sv").write_text(body)
        result = run_script(RUN_SIM, "--sim", "verilator", "--top", top, "dut.sv", "tb.sv",
                            cwd=tmp_path, timeout=120)
        assert result.returncode == 0 and "verdict=PASS" in result.stdout, result.stdout + result.stderr
        assert result.stdout.count("[PASS]") == examples

    def test_lint_clean_module(self, tmp_path):
        sv = tmp_path / "clean.sv"
        sv.write_text("""\
module clean (
  input  logic clk,
  input  logic rst_n,
  input  logic [7:0] i_data,
  output logic [7:0] o_data
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) o_data <= '0;
    else        o_data <= i_data;
endmodule
""")
        result = subprocess.run(
            ["verilator", "--lint-only", "-Wall", str(sv)],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0


COUNTER = """\
module counter (input logic clk, rst_n, i_en, output logic [3:0] o_count);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) o_count <= '0;
    else if (i_en) o_count <= o_count + 4'd1;
endmodule
"""


def counter_bench(name, dump="", expected=3):
    return f"""\
module {name};
  logic clk = 0, rst_n = 0, i_en = 0;
  logic [3:0] o_count;
  counter u_dut (.*);
  always #5 clk = ~clk;
  {dump}
  initial begin
    repeat (2) @(posedge clk);
    rst_n = 1;
    @(negedge clk) i_en = 1;
    repeat (3) @(negedge clk);
    if (o_count !== 4'd{expected}) $fatal(1, "got %0d", o_count);
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
"""


@pytest.fixture(params=[
    pytest.param("iverilog", marks=requires_iverilog),
    pytest.param("verilator", marks=requires_verilator),
])
def simulate(request, tmp_path):
    """Run run_sim.sh in a project with counter.sv and return its output and record."""
    if request.param == "verilator":
        version = subprocess.check_output(["verilator", "--version"], text=True)
        if tuple(map(int, re.search(r"Verilator (\d+)\.(\d+)", version).groups())) < (5, 2):
            pytest.skip("this Verilator cannot run a timed SV bench")
    (tmp_path / "counter.sv").write_text(COUNTER)

    def run(*args, **files):
        for name, text in files.items():
            (tmp_path / f"{name}.sv").write_text(text)
        result = run_script(RUN_SIM, "--sim", request.param, *args, cwd=tmp_path, timeout=120)
        evidence = re.search(r"evidence=(.*)", result.stdout)
        return result, json.loads(open(evidence[1]).read()) if evidence else {}

    run.simulator, run.root = request.param, tmp_path
    return run


STEP_BENCH = counter_bench("tb").replace("    if (o_count !== 4'd3) $fatal(1, \"got %0d\", o_count);\n    $display(\"RAT_SIM_PASS\");", """\
    $display("PASS: reset");
    if (o_count !== 4'd3) $display("%s", "@FAILURE@", o_count);
    else $display("PASS: count");
    @SUMMARY@""")


@pytest.mark.parametrize("failure,summary,good,broken", [
    ("TEST FAILED, count ", '$display("RAT_SIM_PASS");', "PASS", "FAIL"),
    ("MISMATCH: expected 3, got ", '$display("RAT_SIM_PASS");', "PASS", "FAIL"),
    ("[TB] FAIL: count ", '$display("RAT_SIM_PASS");', "PASS", "FAIL"),
    ("wrong count ", "", "INCONCLUSIVE", "INCONCLUSIVE"),
])
def test_a_bench_that_only_prints_its_failure(simulate, failure, summary, good, broken):
    """The bench ends with exit code 0 in every case."""
    bench = STEP_BENCH.replace("@FAILURE@", failure).replace("@SUMMARY@", summary)
    assert "PASS: count" in bench
    result, record = simulate("--top", "tb", "counter.sv", "tb.sv", tb=bench)
    assert record["verdict"] == good, result.stdout + result.stderr
    assert ("must print RAT_SIM_PASS" in result.stdout) == (good == "INCONCLUSIVE")
    result, record = simulate("--top", "tb", "counter.sv", "tb.sv", counter=COUNTER.replace("+ 4'd1", "+ 4'd2"), tb=bench)
    assert record["verdict"] == broken and record["exit_code"] == 0, result.stdout + result.stderr


@pytest.mark.parametrize("folder", ["", "with space/"])
def test_a_file_in_the_filelist_and_on_the_command_line_is_compiled_once(simulate, folder):
    root = simulate.root
    (root / folder / "lists").mkdir(parents=True)
    (root / folder / "tb.sv").write_text(counter_bench("tb"))
    (root / "all.f").write_text(f'counter.sv\n-f "{folder}lists/bench.list"\n')
    (root / folder / "lists/bench.list").write_text("../tb.sv\n")
    result, record = simulate("--top", "tb", "-f", "all.f", f"./{folder}lists/../tb.sv", "counter.sv")
    assert result.returncode == 0 and record["verdict"] == "PASS", result.stdout + result.stderr


def test_filelist_comments_and_a_delay_in_a_define(simulate):
    """DLY=#5 became an empty macro without any message."""
    (simulate.root / "all.f").write_text("+define+DLY=#5 // don't drop the delay\n/* old.sv */ tb.sv # bench\n")
    result, record = simulate("--top", "tb", "-f", "all.f", tb="""\
`timescale 1ns / 1ns
module tb;
  initial begin
    `DLY if ($time != 5) $fatal(1, "t=%0d", $time);
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
""")
    assert result.returncode == 0 and record["verdict"] == "PASS", result.stdout + result.stderr


@pytest.mark.parametrize("definition", ["CHECK#on", "CHECK//on"])
def test_a_comment_glued_to_a_macro_never_passes(simulate, definition):
    (simulate.root / "all.f").write_text(f"+define+{definition}\ntb.sv\n")
    result, _ = simulate("--top", "tb", "-f", "all.f", tb="""\
module tb;
  initial begin
`ifdef CHECK
    $fatal(1, "defect found");
`endif
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
""")
    assert result.returncode != 0 and "put a space before the comment" in result.stderr, result.stdout + result.stderr


def test_sized_literals_in_defines(simulate):
    (simulate.root / "all.f").write_text("+define+INIT='1 +define+RST='0+HEX=8'h3c\ntb.sv\n")
    result, record = simulate("--top", "tb", "-f", "all.f", tb="""\
module tb;
  logic [7:0] init, rst;
  initial begin
    init = `INIT;
    rst = `RST;
    if (init != 8'hff || rst != 8'h00 || `HEX != 8'd60) $fatal(1, "init=%h rst=%h", init, rst);
    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
""")
    assert result.returncode == 0 and record["verdict"] == "PASS", result.stdout + result.stderr


CODEC_DUT = """\
module dut #(parameter int unsigned DATA_WIDTH = 8) (
  input logic clk, rst_n, i_valid, input logic [DATA_WIDTH-1:0] i_data,
  output logic o_ready, o_valid, output logic [DATA_WIDTH-1:0] o_data);
  logic [2:0] valid, busy;
  logic [DATA_WIDTH-1:0] data [3];
  wire accept = i_valid && o_ready;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin valid <= '0; busy <= '0; end
    else begin valid <= {valid[1:0], accept}; busy <= accept ? 3'd2 : busy - 3'(busy != 0); end
  always_ff @(posedge clk) begin data[0] <= i_data + 1'b1; data[1] <= data[0]; data[2] <= data[1]; end
  %s
endmodule
"""
CODEC_BODIES = {
    "latency 1": "assign o_ready = busy == 0; assign o_valid = valid[0]; assign o_data = data[0];",
    "latency 3": "assign o_ready = 1'b1; assign o_valid = valid[2]; assign o_data = data[2];",
    "ready after valid": "assign o_ready = i_valid && busy == 0; assign o_valid = valid[0]; assign o_data = data[0];",
    "no valid": "assign o_ready = 1'b1; assign o_data = data[0];",
    "second output": "assign o_ready = busy == 0; assign o_valid = |valid[1:0]; assign o_data = data[0];",
}


@pytest.mark.parametrize("body,inputs,expected,verdict,message", [
    ("latency 1", 16, 16, "PASS", "ALL 16 CHECKS"), ("latency 3", 10, 10, "PASS", "ALL 10 CHECKS"),
    ("ready after valid", 16, 16, "PASS", "ALL 16 CHECKS"),
    ("latency 1", 16, "wrong", "FAIL", "1 failures in 16"), ("latency 1", 16, "xx", "FAIL", "'x' is not a hexadecimal digit"),
    ("latency 1", 16, 10, "FAIL", "16 inputs, but 10 expected"), ("latency 1", 0, 0, "FAIL", "cannot open"),
    ("latency 1", 16, "bad", "FAIL", "'q' is not a hexadecimal digit"),
    ("latency 1", 16, "wide", "FAIL", "expected.hex: a word does not fit in 8 bits"),
    ("no valid", 16, 16, "TIMEOUT", "RAT_TIMEOUT"), ("second output", 16, 16, "FAIL", "32 outputs for 16"),
    (None, 0, 0, "FAIL", "0 failures in 0"),
])
def test_codec_bench_template(simulate, body, inputs, expected, verdict, message):
    """With its examples uncommented it compares every output; as delivered it has no checks and fails."""
    text = (SCRIPTS_DIR.parent / "domain-packages/video-codec/templates/sv-testbench-template.sv").read_text()
    text = text.replace("{MODULE_NAME}", "dut").replace("{DATA_WIDTH}", "8")
    dut = "module dut #(parameter int unsigned DATA_WIDTH = 8) (input logic clk, rst_n);\nendmodule\n"
    if body:
        dut = CODEC_DUT % CODEC_BODIES[body]
        # Prose starts with a capital or names a script; every other comment in the module is code.
        code = r"^( +)//(?! *(?:=|[A-Z]|run_sim\.sh|\$readmemh)) ?(.*)$"
        text, count = re.subn(code, r"\1\2", text, flags=re.M)
        assert count > 40
        ports = "".join(f", .{name}({name})" for name in ("i_data", "i_valid", "o_ready", "o_data", "o_valid"))
        text = text.replace(".rst_n  (rst_n)", ".rst_n(rst_n)" + ports)
    if inputs:
        words = [f"{(value * 17 + 1) & 255:02x}" for value in range(16)]
        if expected in ("wrong", "xx", "bad", "wide"):
            words[3] = {"wrong": "ee", "xx": "xx", "bad": "0q", "wide": "1" + "0" * 40 + "34"}[expected]
            expected = 16
        (simulate.root / "inputs.hex").write_text("".join(f"{value * 17:02x}\n" for value in range(inputs)))
        (simulate.root / "expected.hex").write_text("\n".join(words[:expected]) + "\n")
    result, record = simulate("--top", "tb_dut", "--tool-args", "-Wno-UNDRIVEN" if simulate.simulator == "verilator" else "",
                              "--sim-args", f"+VECTORS={simulate.root}", "dut.sv", "tb.sv", dut=dut, tb=text)
    assert record["verdict"] == verdict and message in result.stdout, result.stdout + result.stderr


def test_a_link_to_a_file_in_the_filelist_is_compiled_once(simulate):
    (simulate.root / "all.f").write_text("counter.sv\nlink.sv\n")
    (simulate.root / "link.sv").symlink_to("tb.sv")
    result, record = simulate("--top", "tb", "-f", "all.f", "link.sv", "tb.sv", tb=counter_bench("tb"))
    assert result.returncode == 0 and record["verdict"] == "PASS", result.stdout + result.stderr


@requires_verilator
def test_a_library_file_on_the_command_line_stays_a_source(tmp_path):
    """After -v, a simulator uses a file only for modules that something instantiates."""
    (tmp_path / "counter.sv").write_text(COUNTER)
    (tmp_path / "all.f").write_text("-v counter.sv\n")
    result = run_script(RUN_SIM, "--sim", "verilator", "--top", "counter", "--compile-only", "-f", "all.f", "counter.sv",
                        cwd=tmp_path, timeout=120)
    command, = re.findall(r"^\$ verilator .*$", result.stdout, re.M)
    assert command.endswith("/counter.sv")


class TestTraceLive:
    @staticmethod
    def waveform(result):
        path, = re.findall(r"^\[run_sim\] Waveform: (.*)$", result.stdout, re.M)
        return path

    @pytest.mark.parametrize("dump,name", [
        ("", "tb.vcd"),
        ('`ifdef VCD_DUMP\n  initial begin $dumpfile("sim/tb/other.vcd"); $dumpvars(0, tb); end\n`endif', "tb.vcd"),
        ("// $dumpvars(0, tb);", "tb.vcd"),
        ('initial begin $dumpfile("waves/own.vcd"); $dumpvars(0, tb); end', "waves/own.vcd"),
    ], ids=["none", "guarded", "comment", "own-directory"])
    def test_any_bench_leaves_a_vcd_of_the_design(self, simulate, dump, name):
        result, record = simulate("--top", "tb", "--trace", "counter.sv", "tb.sv", tb=counter_bench("tb", dump))
        assert result.returncode == 0 and record["verdict"] == "PASS", result.stdout + result.stderr
        path = self.waveform(result)
        assert path == str((simulate.root / "sim/build" / name).resolve())
        text = open(path).read()
        assert "$enddefinitions" in text and "o_count" in text and re.search(r"^#[1-9]", text, re.M)
        assert sorted(map(str, record["sources"])) == [str((simulate.root / file).resolve())
                                                       for file in ("counter.sv", "tb.sv")]
        assert record["not_exercised"] == []

    def test_failing_run_has_its_waveform_too(self, simulate):
        result, record = simulate("--top", "tb", "--trace", "counter.sv", "tb.sv", tb=counter_bench("tb", expected=7))
        assert result.returncode != 0 and record["verdict"] == "FAIL"
        assert "$enddefinitions" in open(self.waveform(result)).read()

    def test_compile_and_run_in_separate_calls(self, simulate):
        args = ("--top", "tb", "--trace")
        built, _ = simulate(*args, "--compile-only", "counter.sv", "tb.sv", tb=counter_bench("tb"))
        assert built.returncode == 0 and "aveform" not in built.stdout, built.stdout + built.stderr
        result, record = simulate(*args, "--run-only")
        assert record["verdict"] == "PASS" and self.waveform(result).endswith("/tb.vcd"), result.stdout + result.stderr

    def test_dump_behind_a_plusarg_warns_and_keeps_the_verdict(self, simulate):
        bench = counter_bench("tb", 'initial if ($test$plusargs("dump")) begin $dumpfile("p.vcd"); $dumpvars(0, tb); end')
        args = ("--top", "tb", "--trace", "counter.sv", "tb.sv")
        result, record = simulate(*args, tb=bench)
        assert (result.returncode, record["verdict"]) == (0, "PASS"), result.stdout + result.stderr
        assert result.stdout.count("WARNING: no waveform") == 1 and "Waveform:" not in result.stdout
        result, _ = simulate(*args, "--sim-args", "+dump")
        assert self.waveform(result).endswith("/p.vcd")

    def test_dump_header_of_an_unused_bench_does_not_count(self, simulate):
        (simulate.root / "dump.svh").write_text('$dumpfile("other.vcd"); $dumpvars(0, other);\n')
        other = counter_bench("other", 'initial begin\n`include "dump.svh"\nend')
        (simulate.root / "all.f").write_text("+incdir+.\ncounter.sv\nother.sv\ntb.sv\n")
        result, _ = simulate("--top", "tb", "--trace", "-f", "all.f", other=other, tb=counter_bench("tb"))
        assert self.waveform(result).endswith("/tb.vcd"), result.stdout + result.stderr
        result, _ = simulate("--top", "other", "--trace", "-f", "all.f")
        assert self.waveform(result).endswith("/other.vcd"), result.stdout + result.stderr

    def test_dump_outside_the_output_directory_is_named_as_a_cause(self, simulate):
        bench = counter_bench("tb", 'initial begin $dumpfile("../../far.vcd"); $dumpvars(0, tb); end')
        result, _ = simulate("--top", "tb", "--trace", "counter.sv", "tb.sv", tb=bench)
        assert (simulate.root / "far.vcd").exists() and "path and extension in its $dumpfile" in result.stdout

    def test_verilator_fst_has_the_matching_name(self, simulate):
        if simulate.simulator != "verilator":
            pytest.skip("a Verilator format")
        result, _ = simulate("--top", "tb", "--trace", "--tool-args", "--trace-fst", "counter.sv", "tb.sv",
                             tb=counter_bench("tb"))
        path = self.waveform(result)
        assert path.endswith("/tb.fst") and not open(path, "rb").read(16).startswith(b"$"), result.stdout


class TestVerdictLive:
    def test_design_without_a_bench_is_not_run(self, simulate):
        """Verilator 5.020 never ends such a model, so the script does not wait, and a waveform would grow until it stops."""
        result, record = simulate("--trace", "--top", "counter", "counter.sv")
        assert result.returncode != 0 and record["verdict"] == "NOT_RUN", result.stdout + result.stderr
        assert "Waveform" not in result.stdout and "no waveform" not in result.stdout
        assert "missing resets" not in result.stderr
        assert "nothing was simulated: counter has input ports" in result.stdout

    def test_top_missing_from_the_file_list_is_not_run(self, simulate):
        result, record = simulate("--top", "elsewhere", "counter.sv")
        assert result.returncode != 0 and record["verdict"] == "NOT_RUN", result.stdout + result.stderr
        assert "no compiled source contains elsewhere" in result.stdout

    def test_renamed_port_stays_a_failure(self, simulate):
        bench = counter_bench("tb").replace("(.*)", "(.clk, .rst_n, .i_enable(i_en), .o_count)")
        result, record = simulate("--top", "tb", "counter.sv", "tb.sv", tb=bench)
        assert result.returncode != 0 and record["verdict"] == "FAIL"
        assert record["failed_before_simulation"] is True

    def test_inactive_vendor_include_does_not_stop_the_run(self, simulate):
        guarded = '`ifdef VENDOR_X\n`include "vendor_x_cells.svh"\n`endif\n' + COUNTER
        args = ("--top", "tb", "counter.sv", "tb.sv")
        result, record = simulate(*args, counter=guarded, tb=counter_bench("tb"))
        assert result.returncode == 0 and record["verdict"] == "PASS", result.stdout + result.stderr
        assert record["not_exercised"] == []
        result, _ = simulate(*args, "-D", "VENDOR_X")
        assert result.returncode != 0 and "unresolved include 'vendor_x_cells.svh'" in result.stderr
        assert "verification.include_dirs" in result.stderr


# Every copy of defs.svh prints its own name, so the output tells which one the simulator read.
@pytest.mark.parametrize("folders", [("rtl", "inc"), ("rtl", "inc", "sim/tb"), ("rtl", "sim/tb"), ("inc", "sim/tb")],
                         ids="+".join)
def test_evidence_names_the_header_that_the_simulator_read(simulate, folders):
    root = simulate.root
    for folder in ("rtl", "inc", "sim/tb"):
        (root / folder).mkdir(parents=True, exist_ok=True)
        if folder in folders:
            (root / folder / "defs.svh").write_text(f'`define COPY "{folder}"\n')
    (root / "rtl/dut.sv").write_text('`include "defs.svh"\nmodule dut; initial $display("copy=%s", `COPY); endmodule\n')
    (root / "sim/tb/tb.sv").write_text(
        'module tb; dut u_dut (); initial begin #1 $display("RAT_SIM_PASS"); $finish; end endmodule\n')
    (root / "all.f").write_text("+incdir+inc\nrtl/dut.sv\nsim/tb/tb.sv\n")
    result, record = simulate("--top", "tb", "--outdir", "sim/tb", "-f", "all.f")
    assert result.returncode == 0 and record["verdict"] == "PASS", result.stdout + result.stderr
    read = re.search(r"copy=\s*(\S+)", result.stdout)[1] + "/defs.svh"
    assert record["shadowed"] == {f"{folder}/defs.svh": read for folder in folders if f"{folder}/defs.svh" != read}
    assert result.stdout.count('[run_sim] WARNING: by default, `include "defs.svh" in rtl/dut.sv') == 1
