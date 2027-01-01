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


def pair(root, name, *, context="tool-1 seed-1", new=">", reason="risk", point="limit"):
    command = [sys.executable, str(RUNNER), "--input", "dut.sv", "--input", "tb.sv",
               "--rtl", "dut.sv", "--old", ">=", "--new", new, "--point", point,
               "--reason", reason, "--out", name, "--cache", "cache", "--context", context,
               "--", sys.executable, "-c",
               "print('RAT_CHECK_POINT other 1 0'); "
               "print('RAT_CHECK_POINT limit 1', int('>=' not in open('dut.sv').read())); "
               "print('RAT_SIM_PASS')"]
    result = subprocess.run(command, cwd=root)
    path = root / name / "result.json"
    if result.returncode == 3:
        assert not path.exists()
        return None
    return json.loads(path.read_text())


@pytest.fixture
def case(tmp_path):
    (tmp_path / "dut.sv").write_text("a >= b")
    (tmp_path / "tb.sv").write_text("checker")
    return tmp_path


def test_mode_controls_scope(case):
    assert pair(case, "default", reason="routine") is None
    config = case / "rat_config.json"
    config.write_text('{"verification":{"qualification":"off"}}')
    assert pair(case, "disabled") is None
    config.write_text('{"verification":{"qualification":"full"}}')
    assert pair(case, "full", reason="routine")["verdict"] == "killed"


def test_reuse_is_input_bound_and_point_specific(case):
    assert pair(case, "first")["reused"] == []
    assert pair(case, "same")["reused"] == ["baseline", "mutant"]
    assert pair(case, "edit", new="<")["reused"] == ["baseline"]
    assert pair(case, "other", point="other")["verdict"] == "inconclusive"
    assert pair(case, "seed", context="tool-1 seed-2")["reused"] == []
    (case / "tb.sv").write_text("changed")
    assert pair(case, "checker")["reused"] == []


def test_corrupt_cache_is_rebuilt(case):
    pair(case, "first")
    for path in (case / "cache").glob("*/output.log"):
        path.write_text("RAT_SIM_PASS")
    assert pair(case, "rebuild")["reused"] == []
