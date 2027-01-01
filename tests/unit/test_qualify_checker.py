import json
import os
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


POINT_LINE = "RAT_CHECK_POINT <id> <completed> <failures>"


@pytest.mark.parametrize("baseline,mutant,code,reason", [
    ("RAT_SIM_PASS", "", 0, "baseline: no completed"),
    ("RAT_CHECK_POINT id=limit checks=1\\nRAT_SIM_PASS", "", 0,
     "baseline: bad or repeated line 'RAT_CHECK_POINT id=limit checks=1'"),
    ("RAT_CHECK_POINT limit 1 0\\nRAT_CHECK_POINT other id=1\\nRAT_SIM_PASS", "", 0,
     "baseline: bad or repeated line 'RAT_CHECK_POINT other id=1'"),
    ("RAT_CHECK_POINT limit 1 0\\n# RAT_CHECK_POINT limit 1 0\\nRAT_SIM_PASS", "", 0,
     "baseline: bad or repeated line 'RAT_CHECK_POINT limit 1 0'"),
    ("RAT_CHECK_POINT limit 1 0\\nRAT_SIM_PASS", "RAT_CHECK_POINT limit 1 2", 0,
     "mutant: bad or repeated line 'RAT_CHECK_POINT limit 1 2'"),
    ("RAT_CHECK_POINT limit 0 0\\nRAT_SIM_PASS", "", 0, "baseline: no completed"),
    ("RAT_CHECK_POINT limit 1 1", "", 0, "baseline: RAT_CHECK_POINT limit already reports failures"),
    ("RAT_CHECK_POINT limit 1 0", "", 1, "baseline: RAT_CHECK_POINT limit is present, but"),
    ("RAT_CHECK_POINT limit 1 0\\nRAT_SIM_PASS", "compile error", 0, "mutant: no completed"),
])
def test_an_inconclusive_result_says_why(tmp_path, baseline, mutant, code, reason):
    (tmp_path / "dut.v").write_text("a >= b")
    result = subprocess.run([sys.executable, str(RUNNER), "--input", "dut.v",
                             "--rtl", "dut.v", "--old", ">=", "--new", ">",
                             "--point", "limit", "--out", "run", "--", sys.executable, "-c",
                             f"print('{baseline}' if '>=' in open('dut.v').read() else '{mutant}'); "
                             f"raise SystemExit({code})"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 2 and result.stdout.splitlines()[-1] == "inconclusive"
    message = result.stderr.splitlines()[-1]
    assert message.startswith("inconclusive: " + reason), result.stderr
    if "no completed" in reason:
        assert POINT_LINE.replace("<id>", "limit") in message
    if "bad or repeated" in reason:
        assert POINT_LINE in message
    assert json.loads((tmp_path / "run/result.json").read_text())["error"] in message


def test_blank_lines_do_not_slow_the_reason_down():
    code = "import qualify_checker as q; assert 'no completed' in q.why_inconclusive('\\n' * 300000, 'baseline', 'limit')"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30, env={**os.environ, "PYTHONPATH": str(RUNNER.parent)})


def test_the_guide_shows_the_check_point_line():
    assert POINT_LINE in (RUNNER.parents[1] / "runtime/checker-mutation.md").read_text()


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


def scripted(root, name, *options, code=None, **settings):
    command = [sys.executable, str(RUNNER), "--input", "dut.sv", "--input", "simulate.sh", "--rtl", "dut.sv",
               "--old", ">=", "--new", ">", "--point", "limit", "--out", name, *options, "--", "./simulate.sh"]
    result = subprocess.run(command, cwd=root, **settings)
    assert code in (None, result.returncode)
    return json.loads((root / name / "result.json").read_text())


@pytest.fixture
def script(tmp_path):
    (tmp_path / "dut.sv").write_text("a >= b")
    path = tmp_path / "simulate.sh"
    path.write_text("#!/bin/sh\ngrep -q '>=' dut.sv; echo RAT_CHECK_POINT limit 1 $?\necho RAT_SIM_PASS\n")
    path.chmod(0o755)
    return path


def test_staged_scripts_stay_executable(script):
    assert scripted(script.parent, "run")["verdict"] == "killed"


def test_read_only_inputs_can_be_mutated(script):
    rtl = script.parent / "dut.sv"
    rtl.chmod(0o444)
    script.chmod(0o555)
    assert scripted(script.parent, "run")["verdict"] == "killed"
    assert rtl.read_text() == "a >= b" and rtl.stat().st_mode & 0o777 == 0o444


def test_a_script_that_is_no_longer_executable_reuses_nothing(script):
    cache = ("--cache", "cache", "--context", "tool-1")
    assert scripted(script.parent, "first", *cache)["verdict"] == "killed"
    assert scripted(script.parent, "same", *cache)["reused"] == ["baseline", "mutant"]
    script.chmod(0o644)
    report = scripted(script.parent, "changed", *cache)
    assert report["reused"] == [] and report["verdict"] == "inconclusive"


def test_a_command_that_names_files_by_pwd_reads_the_copy(script):
    script.write_text(f"#!{sys.executable}" + """
import os
found = ">=" in open(os.environ["PWD"] + "/dut.sv").read()
print("RAT_CHECK_POINT limit 1", int(not found))
print("RAT_SIM_PASS")
""")
    # A shell sets PWD; the runner inherits the one of the project.
    assert scripted(script.parent, "run", env={**os.environ, "PWD": str(script.parent)})["verdict"] == "killed"


def test_a_verdict_that_nobody_reads_keeps_its_exit_code(script):
    cache = ("--cache", "cache", "--context", "tool-1")
    scripted(script.parent, "first", *cache, code=0)
    reader, writer = os.pipe()
    os.close(reader)
    try:
        report = scripted(script.parent, "second", *cache, code=0, stdout=writer, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    finally:
        os.close(writer)
    assert report["reused"] == ["baseline", "mutant"]


def test_a_crash_is_not_reported_as_survived(script):
    result = subprocess.run(["sh", "-c", 'exec "$0" "$@" >&-', sys.executable, str(RUNNER), "--input", "dut.sv",
                             "--input", "simulate.sh", "--rtl", "dut.sv", "--old", ">=", "--new", ">", "--point",
                             "limit", "--out", "run", "--", "sh", "simulate.sh"], cwd=script.parent)
    assert result.returncode == 2
