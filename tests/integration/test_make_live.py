"""Run the Make targets of a fresh project, and the commands in its guide, with real tools."""

import re
import shutil
import subprocess
import sys

import pytest

from tests.conftest import SCRIPTS_DIR, SKILLS_DIR, run_script
from tests.integration.conftest import requires_iverilog, requires_slang, requires_verilator, requires_yosys

INIT = SKILLS_DIR / "rat-init-project"
CNT = """\
module cnt (
  input  logic       clk,
  input  logic       rst_n,
  input  logic       i_en,
  output logic [3:0] o_cnt
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n)    o_cnt <= 4'd0;
    else if (i_en) o_cnt <= o_cnt + 4'd1;
endmodule
"""
TB_CNT = """\
module tb_cnt;
  logic clk = 0, rst_n = 0, i_en = 0;
  logic [3:0] o_cnt;
  cnt u_dut (.*);
  always #5 clk = ~clk;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk) rst_n = 1; i_en = 1;
    repeat (3) @(negedge clk);
    if (o_cnt === 4'd3) $display("RAT_SIM_PASS"); else $fatal(1, "got %0d", o_cnt);
    $finish;
  end
endmodule
"""


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    subprocess.run(["bash", str(INIT / "scripts/install_project_templates.sh"), str(root)], check=True)
    for path, text in (("rtl/cnt/cnt.sv", CNT), ("rtl/filelist_cnt.f", "rtl/cnt/cnt.sv\n"),
                       ("sim/cnt/tb_cnt.sv", TB_CNT)):
        (root / path).parent.mkdir(exist_ok=True)
        (root / path).write_text(text)
    return root


def make(root, *args):
    result = subprocess.run(["make", *args], cwd=root, capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def documented(target):
    """The command in the project guide, for module cnt."""
    text = (INIT / "templates/claude-md-rat-section.md").read_text()
    command, = re.findall(rf"^make ({target} TOP=<module>(?:_top)?)  ", text, re.M)
    return command.replace("<module>", "cnt").split()


def add_block_top(root):
    """Name the RTL as the project guides do: rtl/cnt/cnt_top.sv with module cnt_top."""
    (root / "rtl/cnt/cnt_top.sv").write_text(CNT.replace("module cnt ", "module cnt_top "))
    (root / "rtl/filelist_cnt.f").write_text("rtl/cnt/cnt_top.sv\n")


def skip_verilator_4():
    version = subprocess.check_output(["verilator", "--version"], text=True)
    major, minor = re.search(r"Verilator (\d+)\.(\d+)", version).groups()
    if (int(major), int(minor)) < (5, 2):
        pytest.skip("this Verilator cannot run a timed SV bench")


@requires_iverilog
@pytest.mark.parametrize("top", ["cnt", "tb_cnt"])
def test_documented_sim_runs_the_bench_of_a_new_module(project, top):
    target, _ = documented("sim")
    assert "RAT_SIM_PASS" in make(project, target, f"TOP={top}", "PREF_SIM=iverilog")


@requires_verilator
def test_verilator_target_runs_the_bench_of_a_new_module(project):
    skip_verilator_4()
    assert "RAT_SIM_PASS" in make(project, "sim_verilator", "TOP=cnt")
    # The DUT as the top with a C++ main keeps its meaning.
    assert "RAT_SIM_PASS" in make(project, "sim_verilator", "TOP=top_module", "CPP_HARNESS=sim/top/tb_top_module.cpp")


@requires_verilator
def test_documented_lint_checks_a_new_module(project):
    add_block_top(project)
    assert "lint: PASS" in make(project, *documented("lint"))
    source = project / "rtl/cnt/cnt_top.sv"
    source.write_text(source.read_text().replace("o_cnt + 4'd1", "o_cnt + 8'd1"))
    result = subprocess.run(["make", *documented("lint")], cwd=project, capture_output=True, text=True, timeout=120)
    assert result.returncode != 0 and "lint: FAIL" in result.stdout


@requires_yosys
@pytest.mark.skipif(shutil.which("sv2v") is None, reason="sv2v not installed")
@pytest.mark.parametrize("entry", ["rtl/cnt/cnt_top.sv", "cnt/cnt_top.sv"])
def test_documented_synthesis_reads_a_new_module(project, entry):
    add_block_top(project)
    (project / "rtl/filelist_cnt.f").write_text(entry + "\n")
    make(project, *documented("syn"), "PREF_SYN=yosys")
    assert list((project / "syn/vnet").glob("cnt_top*"))

    guide = (INIT / "templates/guides/syn-guide.md").read_text()
    command, = re.findall(r"^make syn TOP=\S+", guide, re.M)
    make(project, *command.replace("{module}", "cnt").split()[1:], "PREF_SYN=yosys")
    command, = re.findall(r"^python3 \{plugin_root\}/(\S+ \S+)", guide, re.M)
    script, logs = command.replace("{module}", "cnt").split()
    parsed = subprocess.run(f"{sys.executable} {SKILLS_DIR.parent / script} {logs}", shell=True, cwd=project,
                            capture_output=True, text=True)
    assert parsed.returncode == 0 and "Log: syn/log/yosys_cnt_top_" in parsed.stdout, parsed.stdout + parsed.stderr


def test_cdc_reads_a_new_module(project):
    add_block_top(project)
    assert re.search(r"Files: +1$", make(project, *documented("cdc")), re.M)


@requires_verilator
@requires_slang
def test_ip_wrapper_lint_with_the_vendor_model_or_a_black_box(project):
    """The filelist, black box and waiver of rtl-ip-instantiate step 5."""
    skill = SKILLS_DIR / "rtl-ip-instantiate"
    wrapper = project / "rtl/ip_wrappers/sram_2p_wrapper.sv"
    vendor = project / "vendor/vendor_sram_2p"
    wrapper.parent.mkdir()
    vendor.mkdir(parents=True)
    shutil.copy(skill / "examples/sram_2p_wrapper/sram_2p_wrapper.sv", wrapper)
    shutil.copy(skill / "examples/vendor_sram_2p/vendor_sram_2p.v", vendor)
    command = re.search(r"`(lint/scripts/run_lint\.sh --tool both [^`]*)`", (skill / "SKILL.md").read_text())[1]
    command = command.replace("{ip_name}", "sram_2p").split()
    filelist = project / "rtl/filelist_sram_2p_wrapper.f"

    def lint(sources, *extra):
        filelist.write_text("".join(f"{source}\n" for source in sources))
        return subprocess.run([*command, *extra], cwd=project, capture_output=True, text=True, timeout=120)

    own = "rtl/ip_wrappers/sram_2p_wrapper.sv"
    result = lint(["vendor/vendor_sram_2p/vendor_sram_2p.v", own])
    assert result.returncode == 0, result.stdout + result.stderr
    assert lint([own]).returncode != 0

    model = (vendor / "vendor_sram_2p.v").read_text()
    (vendor / "vendor_sram_2p_bb.v").write_text(model[:model.index(");\n") + 3] + "endmodule\n")
    (project / "lint/vendor.vlt").write_text('`verilator_config\nlint_off -file "*/vendor/*"\n')
    sources = ["vendor/vendor_sram_2p/vendor_sram_2p_bb.v", own]
    result = lint(sources, "--waiver", "lint/vendor.vlt")
    assert result.returncode == 0, result.stdout + result.stderr
    wrapper.write_text(wrapper.read_text().replace("(i_wr_addr)", "(i_wr_addr[2:0])"))
    assert "WIDTHEXPAND" in lint(sources, "--waiver", "lint/vendor.vlt").stdout  # the wrapper is still checked


@requires_verilator
@requires_slang
def test_generated_ip_wrapper_with_an_open_output_passes_lint(project):
    (project / "vendor").mkdir()
    (project / "vendor/pll.v").write_text(
        "module pll (input clk, input TestMode, output o_q, output BistDone);\n"
        "  assign o_q = clk & ~TestMode;\n  assign BistDone = 1'b1;\nendmodule\n")
    generated = subprocess.run(
        ["python3", str(SKILLS_DIR / "rtl-ip-instantiate/scripts/gen_instantiation.py"), "vendor/pll.v",
         "--tie", "TestMode=1'b0:no test", "--tie", "BistDone=NC:unused"], cwd=project, capture_output=True, text=True, check=True)
    (project / "rtl/filelist_pll_wrapper.f").write_text("vendor/pll.v\nrtl/ip_wrappers/pll_wrapper.sv\n")
    command = re.search(r"lint/scripts/run_lint\.sh .*", generated.stdout)[0].split()
    result = subprocess.run(command, cwd=project, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


@requires_iverilog
@pytest.mark.parametrize("template", ["rtl-p4s-unit-test/templates/sv-testbench-template.sv",
                                      "rtl-p5s-integration-test/templates/integration-tb-template.sv"])
def test_bench_template_writes_its_waveform_in_the_run_directory(tmp_path, template):
    text = (SKILLS_DIR / template).read_text()
    for key, value in (("MODULE_NAME", "dut"), ("TOP_NAME", "dut"), ("DOMAIN", "sys")):
        text = text.replace("{{%s}}" % key, value)
    top = re.search(r"^module (\w+)", text, re.M)[1]
    (tmp_path / "tb.sv").write_text(text)
    (tmp_path / "dut.sv").write_text("module dut (input logic sys_clk, input logic sys_rst_n); endmodule\n")
    # The scaffold has no checks yet, so the run itself fails.
    result = run_script(SCRIPTS_DIR / "run_sim.sh", "--sim", "iverilog", "--top", top, "-D", "VCD_DUMP",
                        "--outdir", "sim/dut", "dut.sv", "tb.sv", cwd=tmp_path, timeout=60)
    assert (tmp_path / "sim/dut" / f"{top}.vcd").is_file(), result.stdout + result.stderr
