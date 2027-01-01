"""Integration tests for synthesis with real Yosys."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import SKILLS_DIR, run_script
from tests.integration.conftest import requires_yosys

SYNTH_SCRIPT = SKILLS_DIR / "rat-init-project" / "templates" / "run_syn.sh"
PARSE_SCRIPT = (
    Path(__file__).resolve().parent.parent.parent
    / "skills" / "rtl-synth-check" / "scripts" / "parse_yosys_stat.py"
)


@requires_yosys
class TestYosysSynthLive:
    """Integration tests with real Yosys."""

    def test_simple_module_synthesis(self, tmp_path):
        sv = tmp_path / "counter.sv"
        sv.write_text("""\
module counter (
  input  logic       clk,
  input  logic       rst_n,
  output logic [7:0] o_count
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) o_count <= '0;
    else        o_count <= o_count + 1'b1;
endmodule
""")

        # Write a yosys script
        ys = tmp_path / "synth.ys"
        ys.write_text(f"""\
read_verilog -sv {sv}
hierarchy -check -top counter
proc; opt
synth
stat -top counter
""")

        result = subprocess.run(
            ["yosys", "-s", str(ys)],
            capture_output=True, text=True,
            cwd=str(tmp_path), timeout=60,
        )
        assert result.returncode == 0
        assert "=== counter ===" in result.stdout

    def test_parse_yosys_stat_integration(self, tmp_path):
        """Full pipeline: yosys synthesis → parse_yosys_stat.py → summary.json."""
        sv = tmp_path / "adder.sv"
        sv.write_text("""\
module adder (
  input  logic [7:0] i_a,
  input  logic [7:0] i_b,
  output logic [8:0] o_sum
);
  assign o_sum = i_a + i_b;
endmodule
""")

        ys = tmp_path / "synth.ys"
        ys.write_text(f"""\
read_verilog -sv {sv}
hierarchy -check -top adder
proc; opt
synth
stat -top adder
""")

        # Run yosys
        synth_result = subprocess.run(
            ["yosys", "-s", str(ys)],
            capture_output=True, text=True,
            cwd=str(tmp_path), timeout=60,
        )
        assert synth_result.returncode == 0

        # Save output
        yosys_out = tmp_path / "yosys_output.txt"
        yosys_out.write_text(synth_result.stdout)

        # Run parser
        summary_path = tmp_path / "summary.json"
        parse_result = subprocess.run(
            [sys.executable, str(PARSE_SCRIPT), str(yosys_out), "--output", str(summary_path)],
            capture_output=True, text=True, timeout=30,
        )
        assert parse_result.returncode == 0
        assert summary_path.exists()

        summary = json.loads(summary_path.read_text())
        assert summary["verdict"].startswith("WARN: no liberty-mapped area")
        assert summary["total_cells"] > 0
        assert summary["latches_found"] == 0


@requires_yosys
class TestSynthScriptLive:
    """Integration tests for run_syn.sh template with Yosys."""

    @pytest.fixture
    def synth_script_path(self):
        if not SYNTH_SCRIPT.exists():
            pytest.skip("run_syn.sh template not found")
        return SYNTH_SCRIPT

    def test_yosys_synthesis(self, tmp_path, synth_script_path):
        sv = tmp_path / "mux.sv"
        sv.write_text("""\
module mux (
  input  logic       i_sel,
  input  logic [7:0] i_a,
  input  logic [7:0] i_b,
  output logic [7:0] o_y
);
  assign o_y = i_sel ? i_b : i_a;
endmodule
""")
        flist = tmp_path / "filelist.f"
        flist.write_text(str(sv) + "\n")

        result = run_script(
            synth_script_path,
            "--tool", "yosys",
            "--top", "mux",
            "-f", str(flist),
            "--outdir", str(tmp_path / "syn_out"),
            timeout=120,
        )
        assert result.returncode == 0

    def test_yosys_synthesis_with_sv2v_and_empty_common(self, tmp_path, synth_script_path):
        if shutil.which("sv2v") is None:
            pytest.skip("sv2v not installed")

        rtl = tmp_path / "rtl"
        rtl.mkdir()
        include = rtl / "include"
        include.mkdir()
        (include / "defs.svh").write_text("`define WIDTH 8\n")
        sv = rtl / "with_include.sv"
        sv.write_text("""\
`include "defs.svh"
module with_include (
  input  logic [`WIDTH-1:0] i_a,
  output logic [`WIDTH-1:0] o_y
);
`ifdef USE_PASS
  assign o_y = i_a;
`else
  assign o_y = '0;
`endif
endmodule
""")
        flist = rtl / "filelist.f"
        flist.write_text("+incdir+rtl/include\n+define+USE_PASS\nrtl/with_include.sv\n")

        result = run_script(
            synth_script_path,
            "--tool", "yosys",
            "--top", "with_include",
            "-f", str(flist),
            "--outdir", str(tmp_path / "syn_out"),
            env={"RAT_PROJECT_ROOT": str(tmp_path)},
            cwd=tmp_path,
            timeout=120,
        )

        assert result.returncode == 0, result.stderr
        assert (tmp_path / "syn_out" / "temp" / "with_include_sv2v.v").exists()

    @pytest.mark.parametrize("converter", ["sv2v", "yosys"])
    def test_filelist_comments_and_macros_reach_the_netlist(self, tmp_path, converter):
        if converter == "sv2v" and not shutil.which("sv2v"):
            pytest.skip("sv2v not installed")
        env = {"RAT_PROJECT_ROOT": str(tmp_path)}
        if converter == "yosys":  # a PATH without sv2v
            tools = tmp_path / "bin"
            tools.mkdir()
            for name, program in (("yosys", shutil.which("yosys")), ("python3", sys.executable)):
                (tools / name).write_text(f'#!/bin/sh\nexec "{program}" "$@"\n')
                (tools / name).chmod(0o755)
            env["PATH"] = f"{tools}:/usr/bin:/bin"
        (tmp_path / "m.sv").write_text("module m (output logic wrong); endmodule\n")
        (tmp_path / "m.sv #2.sv").write_text("""\
module m (output logic [7:0] o_w, output logic o_on, output logic o_old);
  assign `DLY o_w = `W;
`ifdef B
  assign o_on = 1'b1;
`else
  assign o_on = 1'b0;
`endif
`ifdef OLD
  assign o_old = 1'b1;
`else
  assign o_old = 1'b0;
`endif
endmodule
""")
        (tmp_path / "top.f").write_text("/* before\n+define+OLD */\n+define+DLY=#5+W=8'h3c+B // on\n\"m.sv #2.sv\" // DUT\n")
        result = run_script(SYNTH_SCRIPT, "--allow-unmapped", "--tool", "yosys", "--top", "m", "-f", "top.f",
                            "--outdir", str(tmp_path / "out"), env=env, cwd=tmp_path, timeout=120)
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr
        assert ("sv2v not found" in result.stdout) == (converter == "yosys")
        netlist = (tmp_path / "out/vnet/m.v").read_text()
        assert "o_w = 8'h3c" in netlist and "o_on = 1'h1" in netlist and "o_old = 1'h0" in netlist

    @pytest.mark.parametrize(("top", "options", "mapping", "latches"), [
        ("lat", [], "UNMAPPED", 8),
        ("pair", [], "UNMAPPED", 16),
        ("pair", ["--flatten"], "UNMAPPED", 16),
        ("pair", ["--liberty", "ff.lib"], "PARTIAL", 16),
        ("plain", ["--liberty", "ff.lib"], "MAPPED", 0),
        ("regs", ["--liberty", "ff.lib"], "MAPPED", 0),
        ("regs", ["--flatten", "--liberty", "ff.lib"], "MAPPED", 0),
        ("show", ["--liberty", "ff.lib"], "MAPPED", 0),
        ("missing", [], "UNMAPPED", "unknown"),
    ])
    def test_summary_counts_latches_and_names_the_mapping(self, tmp_path, top, options, mapping, latches):
        (tmp_path / "ff.lib").write_text("""\
library(ff) {
  cell(INV) { area : 0.5; pin(A) { direction : input; } pin(Y) { direction : output; function : "!A"; } }
  cell(DFF) { area : 4.5; ff(IQ, IQN) { clocked_on : "CK"; next_state : "D"; }
    pin(D) { direction : input; } pin(CK) { direction : input; clock : true; }
    pin(Q) { direction : output; function : "IQ"; } }
}
""")
        (tmp_path / "m.sv").write_text("""\
module lat (input logic i_en, input logic [7:0] i_d, output logic [7:0] o_q);
  always_latch if (i_en) o_q = i_d;
endmodule
module plain (input logic clk, input logic [7:0] i_d, output logic [7:0] o_r);
  always_ff @(posedge clk) o_r <= i_d;
endmodule
module pair (input logic clk, input logic i_en, input logic [7:0] i_d, output logic [7:0] o_p, o_q, o_r);
  lat u_lat0 (.i_en, .i_d, .o_q(o_p));
  lat u_lat1 (.i_en, .i_d(o_r), .o_q);
  plain u_plain (.clk, .i_d, .o_r);
endmodule
module not_a_latch #(parameter int W = 4) (input logic clk, input logic [W-1:0] i_d, output logic [W-1:0] o_r);
  always_ff @(posedge clk) o_r <= i_d;
endmodule
module regs (input logic clk, input logic [7:0] i_d, output logic [7:0] o_r);
  not_a_latch #(.W(8)) u_reg (.clk, .i_d, .o_r);
endmodule
module show (input logic clk, input logic [7:0] i_d, output logic [7:0] o_r);
  always_ff @(posedge clk) begin
    o_r <= i_d;
    $display("%d", i_d);
  end
endmodule
""")
        result = run_script(SYNTH_SCRIPT, "--tool", "yosys", "--top", top, *options, "m.sv",
                            cwd=tmp_path, env={"RAT_PROJECT_ROOT": str(tmp_path)}, timeout=120)
        assert (result.returncode == 0) == (top != "missing"), result.stdout[-2000:] + result.stderr
        assert f"Latches:  {latches}\n" in result.stdout
        assert "SDC:      not used by yosys" in result.stdout
        record = json.loads((tmp_path / "syn/rpt/syn_result.json").read_text())
        assert record["mapping"] == mapping
        if options[:1] == ["--liberty"]:
            parsed = subprocess.run([sys.executable, str(PARSE_SCRIPT), record["log"]],
                                    cwd=tmp_path, capture_output=True, text=True)
            assert f"Latches: {latches}\n" in parsed.stdout
            assert parsed.returncode == (1 if latches else 0)
            assert ("Verdict: PASS" in parsed.stdout) == (mapping == "MAPPED"), parsed.stdout
