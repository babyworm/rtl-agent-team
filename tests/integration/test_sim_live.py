"""Integration tests for run_sim.sh with real simulators."""

import json
import re
import shutil
import subprocess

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
