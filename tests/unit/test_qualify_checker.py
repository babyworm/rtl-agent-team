import json
from pathlib import Path
import subprocess
import sys

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "scripts/qualify_checker.py"


@pytest.mark.parametrize("output,status", [
    ("RAT_CHECK_POINT limit 1 1", "killed"),
    ("RAT_CHECK_POINT limit 1 0", "survived"),
    ("RAT_CHECK_POINT limit 0 0", "inconclusive"),
    ("RAT_CHECK_POINT other 1 1", "inconclusive"),
    ("RAT_CHECK_POINT limit 1 2", "inconclusive"),
    ("RAT_CHECK_POINT limit 1 0\\nRAT_CHECK_POINT limit 1 1", "inconclusive"),
    ("ERROR: compile failed", "inconclusive"),
    ("RAT_CHECK_POINT limit 1 1\\nRAT_TIMEOUT", "inconclusive"),
])
def test_target_only(tmp_path, output, status):
    rtl = tmp_path / "dut.sv"
    rtl.write_text("a >= b")
    command = [sys.executable, str(RUNNER), "--input", "dut.sv", "--rtl", "dut.sv",
               "--old", ">=", "--new", ">", "--point", "limit", "--out", "run",
               "--", sys.executable, "-c",
               "import pathlib; assert not pathlib.Path('build').exists(); "
               "pathlib.Path('build').touch(); "
               f"print('RAT_CHECK_POINT limit 1 0' if '>=' in open('dut.sv').read() else '{output}'); "
               "print('RAT_SIM_PASS')"]
    result = subprocess.run(command, cwd=tmp_path)
    assert result.returncode == ["killed", "survived", "inconclusive"].index(status)
    assert json.loads((tmp_path / "run/result.json").read_text())["verdict"] == status
    assert rtl.read_text() == "a >= b"
    assert not (tmp_path / "build").exists()


def test_failed_baseline_stops_pair(tmp_path):
    (tmp_path / "dut.v").write_text("a >= b")
    result = subprocess.run([sys.executable, str(RUNNER), "--input", "dut.v",
                             "--rtl", "dut.v", "--old", ">=", "--new", ">",
                             "--point", "limit", "--out", "run", "--", sys.executable,
                             "-c", "print('RAT_CHECK_POINT limit 1 1')"], cwd=tmp_path)
    assert result.returncode == 2
    assert not (tmp_path / "run/mutant.log").exists()
