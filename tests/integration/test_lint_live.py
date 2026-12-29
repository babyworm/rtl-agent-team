"""Integration tests for lint tools with real EDA tools."""

import re
import subprocess
from pathlib import Path

import pytest

from tests.conftest import SKILLS_DIR, run_script
from tests.integration.conftest import (
    requires_verilator,
    requires_verible,
    requires_slang,
)

# Template lint script (may not be installed as executable yet)
LINT_SCRIPT = SKILLS_DIR / "rat-init-project" / "templates" / "run_lint.sh"


@requires_verilator
class TestVerilatorLintLive:
    """Integration tests for verilator lint."""

    def test_clean_module_passes(self, tmp_path):
        sv = tmp_path / "clean.sv"
        sv.write_text("""\
module clean (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [7:0]  i_data,
  output logic [7:0]  o_data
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

    def test_warning_on_unused_signal(self, tmp_path):
        sv = tmp_path / "unused.sv"
        sv.write_text("""\
module unused (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [7:0]  i_data,
  output logic [7:0]  o_data
);
  logic [7:0] unused_sig;
  assign o_data = i_data;
endmodule
""")
        result = subprocess.run(
            ["verilator", "--lint-only", "-Wall", str(sv)],
            capture_output=True, text=True, timeout=30,
        )
        # verilator -Wall should warn about unused signal
        assert "UNUSED" in result.stderr or "unused" in result.stderr.lower()


@requires_verilator
class TestLintScriptLive:
    """Integration tests for the run_lint.sh template with verilator."""

    @pytest.fixture
    def lint_script_path(self):
        if not LINT_SCRIPT.exists():
            pytest.skip("run_lint.sh template not found")
        return LINT_SCRIPT

    def test_verilator_lint_clean(self, tmp_path, lint_script_path):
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
        flist = tmp_path / "filelist.f"
        flist.write_text(str(sv) + "\n")

        result = run_script(
            lint_script_path,
            "--tool", "verilator",
            "--top", "clean",
            "-f", str(flist),
            "--outdir", str(tmp_path / "lint_out"),
            timeout=60,
        )
        assert result.returncode == 0


# Each module holds one defect that synthesis or another simulator would expose later.
DEFECTS = {
    "latch": """  always_comb begin
    if (i_a) o_q = i_data[0];
  end""",
    "truncation": "  assign o_q = i_data;",
    "undriven": "  logic mask;\n  assign o_q = i_a & mask;",
    "initializer": "  logic held = i_a;\n  assign o_q = held;",
    "multi_driver": """  always_ff @(posedge clk) o_q <= i_a;
  always_ff @(posedge clk) if (i_data[0]) o_q <= 1'b0;""",
    "syntax": "  assign o_q = i_a",
}


def write_module(root, body):
    source = root / "rtl" / "dut.sv"
    source.parent.mkdir(exist_ok=True)
    source.write_text(f"""module dut (
  input  logic       clk,
  input  logic       i_a,
  input  logic [7:0] i_data,
  output logic       o_q
);
{body}
endmodule
""")


def slang_lint(root, *args):
    return run_script(LINT_SCRIPT, "--tool", "slang", "--top", "dut", "--outdir", "out", *args,
                      "rtl/dut.sv", cwd=root, timeout=60)


@requires_slang
class TestSlangWrapperLive:
    @pytest.mark.parametrize("defect", sorted(DEFECTS))
    def test_defect_fails_with_one_error(self, tmp_path, defect):
        write_module(tmp_path, DEFECTS[defect])
        result = slang_lint(tmp_path)
        assert result.returncode not in (0, 127), result.stdout + result.stderr
        assert re.search(r"^Errors: +1$", result.stdout, re.M), result.stdout

    def test_clean_module_reports_zero(self, tmp_path):
        write_module(tmp_path, "  always_ff @(posedge clk) o_q <= i_a & (^i_data);")
        result = slang_lint(tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        assert re.search(r"^Errors: +0\nWarnings: +0$", result.stdout, re.M), result.stdout

    def test_opt_out_and_source_waiver_keep_the_run_green(self, tmp_path):
        write_module(tmp_path, DEFECTS["truncation"])
        relaxed = slang_lint(tmp_path, "--no-error", "width-trunc")
        assert relaxed.returncode == 0, relaxed.stdout
        assert re.search(r"^Errors: +0\nWarnings: +[1-9]", relaxed.stdout, re.M), relaxed.stdout
        write_module(tmp_path, '`pragma diagnostic ignore="-Wwidth-trunc"\n' + DEFECTS["truncation"])
        assert slang_lint(tmp_path).returncode == 0


@requires_verilator
class TestMakeLintLive:
    def test_fresh_starter_passes_and_syntax_error_fails(self, tmp_path):
        installer = SKILLS_DIR / "rat-init-project/scripts/install_project_templates.sh"
        subprocess.run(["bash", str(installer), str(tmp_path)], check=True, capture_output=True)

        def make_lint():
            return subprocess.run(["make", "lint"], cwd=tmp_path, capture_output=True, text=True, timeout=120)

        fresh = make_lint()
        assert fresh.returncode == 0, fresh.stdout + fresh.stderr
        assert "lint: PASS" in fresh.stdout
        module = tmp_path / "rtl/module_a/module_a_top.sv"
        module.write_text(re.sub(r";(\s*endmodule)", r"\1", module.read_text()))
        seeded = make_lint()
        assert seeded.returncode != 0
        assert "lint: FAIL (verilator" in seeded.stdout
