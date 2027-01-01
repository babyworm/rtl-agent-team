"""Exercise the simulation pair with real RTL and an independent boundary check."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.mark.skipif(not (shutil.which("iverilog") and shutil.which("vvp")), reason="Icarus required")
@pytest.mark.parametrize("replacement,verdict", [
    ("x > 4", "killed"), ("x == 4", "survived"), ("x >=", "inconclusive"),
])
def test_limit(tmp_path, replacement, verdict):
    (tmp_path / "dut.sv").write_text(
        "module dut(input [3:0] x, output y); assign y = x >= 4; endmodule\n")
    (tmp_path / "tb.sv").write_text("""
module tb;
  wire y;
  dut d(4'd4, y);
  initial begin
    #1;
    $display("RAT_CHECK_POINT limit 1 %0d", y !== 1'b1);
    if (y === 1'b1) $display("RAT_SIM_PASS");
    else $fatal(1, "limit");
  end
endmodule
""")
    script = Path(__file__).resolve().parents[2] / "scripts/qualify_checker.py"
    proc = subprocess.run([sys.executable, str(script), "--input", "dut.sv", "--input",
                           "tb.sv", "--rtl", "dut.sv", "--old", "x >= 4", "--new",
                           replacement, "--point", "limit", "--out", "pair", "--",
                           "sh", "-ec", "iverilog -g2012 -s tb -o simv dut.sv tb.sv; vvp simv"],
                          cwd=tmp_path)
    report = json.loads((tmp_path / "pair/result.json").read_text())
    assert report["baseline"] == "passed", (tmp_path / "pair/baseline.log").read_text()
    assert report["verdict"] == verdict
    assert proc.returncode == ["killed", "survived", "inconclusive"].index(verdict)
