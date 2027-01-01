"""Simulation claims must follow measured verdicts and unchanged source inputs."""

import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

import pytest

from tests.conftest import HOOKS_DIR, REPO_ROOT, run_hook

SPEC = importlib.util.spec_from_file_location("verify_evidence", REPO_ROOT / "scripts/verify_evidence.py")
evidence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evidence)


@pytest.mark.parametrize("code,text,expected", [
    (0, "RAT_SIM_PASS", "PASS"), (0, "PASS\nFATAL: mismatch", "FAIL"),
    (0, "simulation ended", "INCONCLUSIVE"), (23, "RAT_SIM_PASS", "FAIL"),
    (124, "RAT_SIM_PASS", "TIMEOUT"), (0, "RAT_STALL", "STALL"),
    (0, "TESTS=3 PASS=3 FAIL=0 SKIP=0", "PASS"),
    (0, "TESTS=3 PASS=2 FAIL=0 SKIP=1", "INCONCLUSIVE"),
    (0, "TESTS=3 PASS=2 FAIL=1 SKIP=0", "FAIL"),
    (0, "# RAT_CHECK_POINT clip.cmp 3 1\nRAT_SIM_PASS", "FAIL"),
    (0, "RAT_CHECK_POINT clip.cmp 3 0\nRAT_SIM_PASS", "PASS"),
    (0, "RAT_CHECK_POINT clip.cmp 3\nRAT_SIM_PASS", "FAIL"),
])
def test_verdict_precedence(code, text, expected):
    assert evidence.classify(code, text) == expected


@pytest.fixture
def simulation(tmp_project):
    root = tmp_project
    source = root / "rtl/dut.sv"
    source.parent.mkdir()
    source.write_text("module dut; endmodule\n")
    tools = root / "fake-bin"
    tools.mkdir()
    compiler = tools / "iverilog"
    compiler.write_text("#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ \"$1\" = -o ]; then : > \"$2\"; shift 2; else shift; fi; done\nexit 0\n")
    runtime = tools / "vvp"
    runtime.write_text("#!/bin/sh\nprintf '%s\\n' \"${SIM_OUTPUT:-RAT_SIM_PASS}\"\nexit \"${SIM_EXIT:-0}\"\n")
    for executable in (compiler, runtime):
        executable.chmod(0o755)
    env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"], "RAT_PROJECT_ROOT": str(root)}

    def run(*flags, **overrides):
        return subprocess.run(["bash", str(REPO_ROOT / "scripts/run_sim.sh"), "--sim", "iverilog",
                               "--top", "tb", *flags, str(source)], cwd=root, env={**env, **overrides},
                              capture_output=True, text=True)

    return root, source, run


def test_passing_runner_evidence_satisfies_gate_and_new_edit_invalidates_it(simulation):
    root, source, run = simulation
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    state = root / ".rat/state"
    records = json.loads((state / "verify-evidence.json").read_text())["runs"]
    assert records[-1]["verdict"] == "PASS"
    track = state / "rtl-modified-files.txt"
    track.write_text(str(source) + "\n")
    assert run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(root)}) == {"continue": True}
    source.write_text("module dut; wire changed; endmodule\n")
    track.write_text(str(source) + "\n")
    (state / "rtl-verify-done").touch()
    blocked = run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(root)})
    assert blocked["decision"] == "block"
    assert "touched marker is insufficient" in blocked["reason"]


@pytest.mark.parametrize("output", ["FAIL", "simulation ended without a verdict"])
def test_failed_seed_requires_that_test_and_seed_to_pass(simulation, output):
    root, source, run = simulation
    state = root / ".rat/state"
    (state / "rtl-modified-files.txt").write_text(str(source) + "\n")
    assert run("--seed", "1").returncode == 0
    assert run("--seed", "2", "--sim-args", "+case=overflow", SIM_OUTPUT=output).returncode != 0
    assert run("--seed", "1", "--sim-args", "+case=overflow").returncode == 0
    assert run("--seed", "2", "--sim-args", "+case=smoke").returncode == 0
    hook = HOOKS_DIR / "rtl-verify-stop-gate.sh"
    blocked = run_hook(hook, {"cwd": str(root)})
    assert blocked.get("decision") == "block"
    assert "tb seed 2 +case=overflow" in blocked["reason"]
    assert run("--seed", "2", "--sim-args", "+case=overflow").returncode == 0
    assert run_hook(hook, {"cwd": str(root)}) == {"continue": True}


def test_overlapping_pass_or_legacy_unknown_seed_cannot_resolve_a_failure(simulation):
    root, source, run = simulation
    assert run("--seed", "7", SIM_OUTPUT="FAIL").returncode != 0
    assert run("--seed", "7").returncode == 0
    records = json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"]
    bad, good = records
    bad.update(seeds=["6", "7"], failed_seeds=["7"])
    # Exercise older records from a backend that already selected the top.
    for record in records:
        record.update(tool="verilator", context="verilator|tb|||0||")
    tracked = {str(source)}
    assert not evidence.assess_records(tracked, records)[0]
    good["started_at"] = bad["started_at"]
    assert evidence.assess_records(tracked, records)[0] == tracked
    good["started_at"] = bad["completed_at"] + 1
    bad.pop("seeds")
    bad.pop("failed_seeds")
    assert evidence.assess_records(tracked, records)[0] == tracked
    good.pop("seeds")
    assert not evidence.assess_records(tracked, [good])[0]


@pytest.mark.parametrize("marker", [None, ".rtl-agent-team"])
def test_experiment_in_fresh_git_project_hides_outputs_and_preserves_evidence(simulation, marker):
    root, source, run = simulation
    if marker:
        (root / ".rat").rename(root / marker)
    else:  # before rat-init-project
        (root / ".rat/state").rmdir()
        (root / ".rat").rmdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "add", "rtl", "fake-bin"], cwd=root, check=True)

    proc = run(RAT_EXPERIMENT_ID="smoke")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    state = evidence.runtime_state_root(root) / "state"
    record = json.loads((state / "verify-evidence.json").read_text())["runs"][-1]
    assert record["experiment_id"] == "smoke"
    assert record["verdict"] == "PASS" and Path(record["log"]).is_relative_to(root / "experiment/smoke")
    assert str(source) in record["sources"]
    untracked = subprocess.check_output(["git", "-c", f"core.excludesFile={os.devnull}", "ls-files",
                                         "--others", "--exclude-standard"], cwd=root, text=True)
    if marker is None:
        # Run records stay in the plugin data folder, so a run does not initialize the folder.
        assert not (root / ".rat").exists() and not state.is_relative_to(root)
        assert untracked.splitlines() == []
        return
    # The Git rule is scoped to generated results; unrelated project metadata remains visible.
    run_hook(HOOKS_DIR / "rtl-audit-init.sh", {"cwd": str(root)})
    (state / "readme.md").write_text("User-authored state notes\n")
    untracked = subprocess.check_output(["git", "-c", f"core.excludesFile={os.devnull}", "ls-files",
                                         "--others", "--exclude-standard"], cwd=root, text=True)
    assert untracked.splitlines() == [f"{marker}/state/readme.md"]
    assert (root / ".rat").exists() == (marker == ".rat")


@pytest.mark.parametrize("before,after,same", [
    ("module m;\n  assign a = b; // drive\nendmodule\n", "module m;\n    assign a = b;   // reworded\n\nendmodule", True),
    ("module m; /* old */ wire w; endmodule", "module m; wire w; endmodule", True),
    ("module m; wire w; endmodule", "module m; wire w2; endmodule", False),
    ("module m; // synopsys translate_off\nendmodule", "module m;\nendmodule", False),
    ('initial $display("a // b");', 'initial $display("a  // b");', False),
    ("`define A 1\nwire w;", "`define A 1 wire w;", False),
])
def test_source_identity_ignores_ordinary_comments_and_indentation(tmp_path, before, after, same):
    first, second = tmp_path / "a.sv", tmp_path / "b.sv"
    first.write_text(before)
    second.write_text(after)
    assert (evidence.source_digest(first) == evidence.source_digest(second)) is same


def test_comment_edit_keeps_evidence_and_missing_paths_need_none(simulation):
    root, source, run = simulation
    assert run().returncode == 0
    state = root / ".rat/state"
    source.write_text("// header comment\nmodule dut;   endmodule\n")
    (state / "rtl-modified-files.txt").write_text(f"{source}\nrtl/renamed_away.sv\n*.sv\n")
    assert run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(root)}) == {"continue": True}


@pytest.mark.parametrize("relative,after,tracked", [
    ("rtl/a.sv", "module a; // reworded\nendmodule\n", False),
    ("rtl/a.sv", "module a; wire w; endmodule\n", True),
    ("formal/a_props.sv", "module a_props; wire w; endmodule\n", False),
])
def test_tracker_records_behavioral_hdl_edits_only(tmp_project, relative, after, tracked):
    path = tmp_project / relative
    path.parent.mkdir()
    path.write_text("module a; // note\nendmodule\n")
    for event in ("PreToolUse", "PostToolUse"):
        if event == "PostToolUse":
            path.write_text(after)
        run_hook(HOOKS_DIR / "rtl-edit-tracker.sh", {
            "hook_event_name": event, "tool_name": "Edit", "tool_use_id": "t1", "session_id": "s",
            "cwd": str(tmp_project), "tool_input": {"file_path": str(path)}})
    track = tmp_project / ".rat/state/rtl-modified-files.txt"
    assert (track.is_file() and relative in track.read_text()) is tracked


def test_bash_comment_edit_uses_known_identity_and_unknown_counts_as_change(tmp_project):
    seen, unseen = tmp_project / "rtl/seen.sv", tmp_project / "rtl/unseen.sv"
    seen.parent.mkdir()
    seen.write_text("module seen; // a\nendmodule\n")
    unseen.write_text("module unseen; // a\nendmodule\n")
    track = tmp_project / ".rat/state/rtl-modified-files.txt"

    def tool(name, tool_id, edit, **tool_input):
        for event in ("PreToolUse", "PostToolUse"):
            if event == "PostToolUse":
                edit()
            run_hook(HOOKS_DIR / "rtl-edit-tracker.sh", {
                "hook_event_name": event, "tool_name": name, "tool_use_id": tool_id, "session_id": "s",
                "cwd": str(tmp_project), "tool_input": tool_input})

    tool("Edit", "e1", lambda: seen.write_text("module seen; wire w; // a\nendmodule\n"), file_path=str(seen))
    track.unlink()
    tool("Bash", "b1", lambda: (seen.write_text("module seen; wire w; // b\nendmodule\n"),
                                unseen.write_text("module unseen; // b\nendmodule\n")), command="sed -i")
    assert track.read_text().split() == ["rtl/unseen.sv"]


def test_unrunnable_verification_is_a_notice_not_a_block(tmp_project):
    (tmp_project / "rtl").mkdir()
    (tmp_project / "rtl/a.sv").write_text("module a; endmodule\n")
    (tmp_project / ".rat/state/rtl-modified-files.txt").write_text("rtl/a.sv\n")
    names = ("iverilog", "verilator", "vcs", "xrun", "vsim")
    bare = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep)
                           if not any(os.access(os.path.join(d, n), os.X_OK) for n in names))
    env = {name: value for name, value in os.environ.items() if name != "SIM"}
    result = subprocess.run(["sh", str(HOOKS_DIR / "rtl-verify-stop-gate.sh")], input=json.dumps({"cwd": str(tmp_project)}),
                            env={**env, "PATH": bare}, capture_output=True, text=True)
    output = json.loads(result.stdout)
    assert "decision" not in output
    assert "rat-setup" in output["systemMessage"]
    run_sim = subprocess.run(["bash", str(REPO_ROOT / "scripts/run_sim.sh"), "--top", "a", "rtl/a.sv"], cwd=tmp_project,
                             env={**env, "PATH": bare}, capture_output=True, text=True)
    assert run_sim.returncode == 2 and "no simulator" in run_sim.stderr


@pytest.mark.parametrize("flags,overrides,expected", [
    (["--compile-only"], {}, "COMPILED"),
    ([], {"SIM_OUTPUT": "testbench ended"}, "INCONCLUSIVE"),
    ([], {"SIM_OUTPUT": "FAIL: expected 7 got 8"}, "FAIL"),
    ([], {"SIM_EXIT": "13"}, "FAIL"),
])
def test_compile_exit_and_logs_cannot_fabricate_functional_pass(simulation, flags, overrides, expected):
    root, _, run = simulation
    result = run(*flags, **overrides)
    record = json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"][-1]
    assert record["verdict"] == expected, result.stdout + result.stderr
    assert result.returncode == (0 if expected == "COMPILED" else (13 if overrides.get("SIM_EXIT") else 3))


def test_run_only_rejects_stale_compile(simulation):
    _, source, run = simulation
    assert run("--compile-only").returncode == 0
    source.write_text("module dut; wire new_logic; endmodule\n")
    result = run("--run-only")
    assert result.returncode != 0
    assert "compiled sources changed" in result.stderr


def test_log_tampering_invalidates_evidence(simulation):
    root, source, run = simulation
    assert run().returncode == 0
    state = root / ".rat/state"
    record = json.loads((state / "verify-evidence.json").read_text())["runs"][-1]
    Path(record["log"]).write_text("RAT_SIM_PASS\nmodified log\n")
    track = state / "rtl-modified-files.txt"
    track.write_text(str(source) + "\n")
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"),
                             "unverified", "--root", str(root), "--track", str(track)], capture_output=True, text=True)
    assert result.returncode == 1
    assert "rtl/dut.sv" in result.stdout


@pytest.mark.parametrize("legacy", [False, True])
def test_failed_named_comparison_never_verifies_an_rtl_edit(simulation, legacy):
    root, source, run = simulation
    result = run(SIM_OUTPUT="RAT_CHECK_POINT clip.scoreboard 3 1\nRAT_SIM_PASS")
    assert result.returncode != 0, result.stdout
    state = root / ".rat/state"
    index = state / "verify-evidence.json"
    data = json.loads(index.read_text())
    record = data["runs"][-1]
    assert record["verdict"] == "FAIL"
    if legacy:
        record["verdict"] = "PASS"
        record.pop("check_points_classified")
        index.write_text(json.dumps(data))
    (state / "rtl-modified-files.txt").write_text(str(source) + "\n")
    assert run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(root)})["decision"] == "block"


@pytest.mark.parametrize("inputs", [[], ["golden.txt"]])
def test_changed_refc_invalidates_passing_run_even_with_unchanged_vectors(simulation, inputs):
    root, _, run = simulation
    model = root / "refc/clip.c"
    model.parent.mkdir()
    model.write_text("int clip(int x) { return x > 255 ? 255 : x; }\n")
    (root / "golden.txt").write_text("256 255\n")
    point = {"id": "clip.cmp", "kind": "scoreboard", "requirement": "REQ-F-002",
             "source": "spec §2 and refc/clip.c#clip", "trigger": "x exceeds 255",
             "expected_result": "255", "confidence": "high", "basis": "spec §2"}
    if inputs:
        point["inputs"] = inputs
    plan = root / evidence.POINT_PLAN
    plan.parent.mkdir(exist_ok=True)
    plan.write_text(json.dumps({"points": [point]}))
    assert run(SIM_OUTPUT="RAT_CHECK_POINT clip.cmp 4 0\nRAT_SIM_PASS").returncode == 0
    runs = json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"]
    judgment = root / "docs/phase-5-verify/judgment.json"
    judgment.parent.mkdir(parents=True)
    judgment.write_text(json.dumps({"simulation_runs": [runs[-1]["run_id"]]}))
    command = [sys.executable, str(REPO_ROOT / "scripts/gates/simulation_points.py"), "--root", str(root)]
    (model.parent / "unrelated.c").write_text("int unrelated;\n")
    assert subprocess.run(command, capture_output=True).returncode == 0
    model.write_text(model.read_text().replace("? 255", "? 254"))
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode != 0 and "clip.cmp" in result.stdout


def test_external_model_is_pinned_independently_of_generated_vectors(tmp_path):
    (tmp_path / "golden.txt").write_text("256 255\n")
    point = {"id": "clip.cmp", "kind": "scoreboard", "requirement": "REQ-F-002",
             "source": "external refC", "trigger": "overflow", "expected_result": "255",
             "inputs": ["golden.txt"]}
    with pytest.raises(ValueError, match="oracle_revision"):
        evidence.point_fingerprint(tmp_path, point)
    with pytest.raises(ValueError, match="oracle_revision"):
        evidence.point_fingerprint(tmp_path, {**point, "oracle_revision": "main"})
    with pytest.raises(ValueError, match="oracle_revision"):
        evidence.point_fingerprint(tmp_path, {**point, "source": "external refC and vector SHA-256 " + "e"*64})
    before = evidence.point_fingerprint(tmp_path, {**point, "oracle_revision": "a"*40})
    after = evidence.point_fingerprint(tmp_path, {**point, "oracle_revision": "b"*40})
    assert before != after
    evidence.point_fingerprint(tmp_path, {**point, "source": "external refC at " + "e"*64})
    evidence.point_fingerprint(tmp_path, {**point, "source": "spec §2"})


@pytest.mark.parametrize("source,inputs", [
    ("Specification §5.C", []), ("ISO Table A.1.c", []),
    ("Python reference model", ["model.py"]),
])
def test_non_c_citations_remain_valid(tmp_path, source, inputs):
    point = {"id": "x", "kind": "scoreboard", "requirement": "REQ-F-001",
             "trigger": "accepted", "expected_result": "x", "source": source, "inputs": inputs}
    for name in inputs:
        (tmp_path / name).write_text("def expected(x): return x\n")
    before = evidence.point_fingerprint(tmp_path, point)
    if inputs:
        (tmp_path / inputs[0]).write_text("def expected(x): return x + 1\n")
        assert evidence.point_fingerprint(tmp_path, point) != before


@pytest.mark.parametrize("citation", ["refc/clip.c", "clip.c#clip", "`clip.c`", "refC clip.c"])
def test_clear_reference_to_missing_local_oracle_fails(tmp_path, citation):
    point = {"id": "x", "kind": "scoreboard", "requirement": "REQ-F-001",
             "trigger": "accepted", "expected_result": "x", "source": citation}
    with pytest.raises((FileNotFoundError, ValueError)):
        evidence.point_fingerprint(tmp_path, point)


@pytest.mark.parametrize("relative", [False, True])
def test_pinned_external_citation_does_not_read_external_files(tmp_path, relative):
    root = tmp_path / "project"
    root.mkdir()
    model = tmp_path / "external model/clip.c"
    path = "../external model/clip.c" if relative else str(model)
    point = {"id": "clip.cmp", "kind": "scoreboard", "requirement": "REQ-F-002",
             "source": f"refC `{path}#clip`", "trigger": "overflow", "expected_result": "255"}
    with pytest.raises(ValueError, match="oracle_revision"):
        evidence.point_fingerprint(root, point)
    pinned = {**point, "oracle_revision": "a"*40}
    before = evidence.point_fingerprint(root, pinned)
    model.parent.mkdir()
    model.write_text("external content is unavailable to the EDA host")
    assert evidence.point_fingerprint(root, pinned) == before
    with pytest.raises(ValueError, match="project-relative|invalid point input"):
        evidence.point_fingerprint(root, {**pinned, "inputs": [path]})


@pytest.mark.parametrize("seed_args,expected", [
    (["first.log", "second.log"], "PASS"),
    (["second.log", "first.log"], "INCONCLUSIVE"),
    (["first.log", "first.log"], "INCONCLUSIVE"),
])
def test_seed_boundaries_must_match_the_bound_runtime_log(tmp_path, seed_args, expected):
    helper = [sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py")]
    (tmp_path / "dut.sv").write_text("module dut; endmodule\n")
    begin = subprocess.run([*helper, "begin", "--root", str(tmp_path), "--outdir", str(tmp_path),
                            "--tool", "test", "--top", "dut", "--source", "dut.sv"],
                           check=True, capture_output=True, text=True)
    logs = [b"RAT_CHECK_POINT p 1 0\nRAT_SIM_PASS\n", b"RAT_CHECK_POINT p 2 0\nRAT_SIM_PASS\n"]
    for name, data in zip(("first.log", "second.log"), logs):
        (tmp_path / name).write_bytes(data)
    (tmp_path / "runtime.log").write_bytes(b"".join(logs))
    (tmp_path / "combined.log").write_bytes(b"compile\n" + b"".join(logs))
    result = subprocess.run([*helper, "finish", "--snapshot", begin.stdout.strip(), "--exit-code", "0",
                             "--log", "combined.log", "--runtime-log", "runtime.log",
                             *(arg for name in seed_args for arg in ("--seed-log", name))],
                            cwd=tmp_path, capture_output=True, text=True)
    record = json.loads((evidence.runtime_state_root(tmp_path) / "state/verify-evidence.json").read_text())["runs"][-1]
    assert record["verdict"] == expected, result.stdout + result.stderr
    if expected == "PASS":
        assert result.returncode == 0 and record["seed_log_sizes"] == list(map(len, logs))
    else:
        assert result.returncode != 0 and record["seed_log_error"] in result.stderr


def test_run_only_rejects_changed_build_bytes(simulation):
    root, _, run = simulation
    assert run('--compile-only').returncode == 0
    (root/'sim/build/tb').write_text('different executable bytes')
    result=run('--run-only')
    assert result.returncode != 0
    assert 'compiled artifacts changed' in result.stderr


def test_run_only_rejects_changed_compile_options(simulation):
    _, _, run = simulation
    assert run('--compile-only').returncode == 0
    result=run('--run-only','--define','CHANGED=1')
    assert result.returncode != 0
    assert 'compile again' in result.stderr


def test_compile_zero_exit_with_error_log_is_not_compiled(simulation):
    root, _, run = simulation
    compiler=root/'fake-bin/iverilog'
    compiler.write_text(compiler.read_text().replace('exit 0','echo "ERROR: compile failed"\nexit 0'))
    assert run('--compile-only').returncode != 0
    runs=json.loads((root/'.rat/state/verify-evidence.json').read_text())['runs']
    assert runs[-1]['verdict']=='FAIL'


@pytest.mark.parametrize('text', ['UVM_ERROR @ 1: checker bad\nRAT_SIM_PASS', '# UVM_FATAL @ 0: bad\nRAT_SIM_PASS'])
def test_uvm_error_without_summary_beats_positive_completion(text):
    assert evidence.classify(0,text)=='FAIL'


def test_compiler_pass_text_cannot_replace_a_missing_runtime_result(simulation):
    root, _, run=simulation
    compiler=root/'fake-bin/iverilog'
    compiler.write_text(compiler.read_text().replace('exit 0','echo RAT_SIM_PASS\nexit 0'))
    result=run(SIM_OUTPUT='simulation ended without test result')
    assert result.returncode!=0
    assert json.loads((root/'.rat/state/verify-evidence.json').read_text())['runs'][-1]['verdict']=='INCONCLUSIVE'


def test_compile_timeout_keeps_timeout_verdict_without_a_build_artifact(simulation):
    root, _, run=simulation
    (root/'fake-bin/iverilog').write_text('#!/bin/sh\necho RAT_TIMEOUT\nexit 124\n')
    result=run()
    assert result.returncode==124
    assert json.loads((root/'.rat/state/verify-evidence.json').read_text())['runs'][-1]['verdict']=='TIMEOUT'


def test_snapshot_consumes_the_configured_tool_environment(simulation):
    root, source, run=simulation
    includes=root/'vendor-headers';includes.mkdir()
    header=includes/'constants.svh';header.write_text('`define VALUE 1\n')
    source.write_text('`include "constants.svh"\nmodule dut; endmodule\n')
    (root/'rat_config.json').write_text(json.dumps({
        'execution':{'backend':'local'},
        'tools':{'simulators':{'iverilog':{'env_source':'export RAT_VENDOR_HEADERS='+str(includes)}}},
        'verification':{'include_dirs':['$RAT_VENDOR_HEADERS']}}))
    result=run()
    assert result.returncode==0,result.stdout+result.stderr
    record=json.loads((root/'.rat/state/verify-evidence.json').read_text())['runs'][-1]
    assert str(header) in record['sources']


def test_bundled_wrapper_does_not_mix_in_older_project_helpers(simulation):
    root, _, run=simulation
    library=root/'lib';library.mkdir()
    for name in ('verify_evidence.py','eda_runner.py'):
        (library/name).write_text('raise SystemExit("stale project helper")\n')
    result=run()
    assert result.returncode==0,result.stdout+result.stderr
    assert 'stale project helper' not in result.stdout+result.stderr


@pytest.mark.parametrize("before,after", [
    ("wire \\a//x ;", "wire \\a//y ;"),          # escaped identifiers may contain //
    ("wire \\a/*x ;", "wire \\a/*y ;"),          # ... or /*
    ("// rtl_synthesis_off\nwire a;", "// rtl_synthesis_on\nwire a;"),  # prefixed directive
])
def test_identity_keeps_escaped_identifiers_and_prefixed_directives(before, after):
    assert evidence.hdl_text(before) != evidence.hdl_text(after)


def test_experiment_results_are_not_rtl_sources(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    snapshot = importlib.util.spec_from_file_location("rtl_change_snapshot", REPO_ROOT / "scripts/rtl_change_snapshot.py")
    module = importlib.util.module_from_spec(snapshot)
    snapshot.loader.exec_module(module)
    assert not module.is_source(Path("experiment/run-1/syn/netlist.v"))
    assert module.is_source(Path("rtl/top.sv"))
    for path in ("experiment/run-1/syn/netlist.v", "rtl/top.sv"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("module m; endmodule\n")
    # Tracking files written before this rule may still name fetched results.
    assert evidence.tracked_paths(tmp_path, ["experiment/run-1/syn/netlist.v", "rtl/top.sv"]) == {
        str((tmp_path / "rtl/top.sv").resolve())}


def stop(root):
    return run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(root)})


def write_files(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_starter_example_clears_only_the_memory_it_instantiates(simulation):
    root = simulation[0] / "ip"
    root.mkdir()
    subprocess.run(["bash", str(REPO_ROOT / "skills/rat-init-project/scripts/install_project_templates.sh"),
                    str(root)], check=True, capture_output=True)
    common = root / "rtl/common"
    for name in ("spreg.sv", "dpreg.sv"):
        text = (common / name).read_text()
        assert "i_wdata;" in text
        (common / name).write_text(text.replace("i_wdata;", "~i_wdata;"))
    env = {**os.environ, "PATH": f"{root.parent}/fake-bin{os.pathsep}{os.environ['PATH']}", "SIM": "iverilog"}
    result = subprocess.run(["make", "sim_example"], cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tb_top_module" in result.stdout and "rtl/common/dpreg.sv, rtl/common/tpreg.sv" in result.stdout
    track = root / ".rat/state/rtl-modified-files.txt"
    track.write_text("rtl/common/spreg.sv\nrtl/common/dpreg.sv\n")
    blocked = stop(root)
    assert blocked["decision"] == "block"
    assert "1 RTL file needs passing functional verification: rtl/common/dpreg.sv." in blocked["reason"]
    assert "run of tb_top_module compiles but never instantiates rtl/common/dpreg.sv" in blocked["reason"]
    track.write_text("rtl/common/spreg.sv\n")
    assert stop(root) == {"continue": True} and not track.exists()


def begin_run(root, *flags, top="tb", sources=()):
    """Start a record the way the wrappers do and return its path and content."""
    names = sources or [str(path.relative_to(root)) for path in sorted(root.rglob("*.*v"))]
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "begin",
                             "--root", str(root), "--outdir", str(root / "out"), "--tool", "iverilog", "--top", top,
                             "--runner-pid", str(os.getpid()), *(arg for name in names for arg in ("--source", name)),
                             *flags], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    path = Path(result.stdout.strip())
    return path, json.loads(path.read_text())


def finish_run(path, root, code=0, *flags, output=None):
    log = root / f"{path.stem}.log"
    log.write_text(output if output is not None else "RAT_SIM_PASS\n" if not code else "FAIL\n")
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "finish", "--snapshot",
                             str(path), "--log", str(log), "--exit-code", str(code), *flags],
                            capture_output=True, text=True)
    record = json.loads(path.read_text())
    assert result.returncode == (code or (0 if record["verdict"] == "PASS" else 3))
    return record


TWO_BLOCKS = {"rtl/used.sv": "module used; endmodule\n", "rtl/spare.sv": "module spare; endmodule\n",
              "sim/tb.sv": "module tb; used u_used (); endmodule\n"}


def test_running_record_covers_only_reached_files(tmp_project):
    write_files(tmp_project, TWO_BLOCKS)
    track = tmp_project / ".rat/state/rtl-modified-files.txt"
    begin_run(tmp_project)
    track.write_text("rtl/used.sv\n")
    assert stop(tmp_project) == {"continue": True} and track.exists()
    track.write_text("rtl/used.sv\nrtl/spare.sv\n")
    assert stop(tmp_project)["decision"] == "block"


SPARE = "module spare(input a); endmodule\n"
WRAP = "module wrap; spare u (.a(1'b0)); endmodule\n"
WRAPPED = {"sim/tb.sv": "module tb; wrap w (); endmodule\n"}  # no source defines wrap
DEFAULT_DUT = {"sim/tb.sv": "`ifndef DUT\n`define DUT used\n`endif\nmodule tb; `DUT u (); endmodule\n"}
# The simulated top uses each spare block in a way that plain instantiation does not show.
REACHED = {
    "bind file": {"sva/bind.sv": "bind used spare u_spare (.a(1'b0));\n"},
    "bind beside a module": {"sva/chk.sv": "module chk; endmodule\nbind used spare u_spare (.*);\n"},
    "header macro": {"rtl/include/inst.svh": "`define SPARE(n) \\\n  spare n (.a(1'b0));\n",
                     "sim/tb.sv": '`include "inst.svh"\nmodule tb; `SPARE(u) endmodule\n'},
    "pasted name": {"rtl/include/inst.svh": "`define INST(n) sp``n u_``n (.a(1'b0));\n",
                    "sim/tb.sv": '`include "inst.svh"\nmodule tb; `INST(are) endmodule\n'},
    "pasted arguments": {"sim/tb.sv": "`define JOIN(a, b) a``b\nmodule tb; `JOIN(sp, are) u (); endmodule\n"},
    "pasted onto a macro value": {"sim/tb.sv": "module tb; `INST(are) endmodule\n",
                                  "rtl/include/inst.svh": "`define PFX sp\n`define INST(n) `PFX``n u ();\n"},
    "macro suffix": {"sim/tb.sv": "`define N are\nmodule tb; sp`N u (); endmodule\n"},
    "config block": {"sim/cfg.sv": "config cfg; design tb; instance tb.u use work.spare; endconfig\n"},
    "config top": {"sim/cfg.sv": "config cfg; design work.tb; default liblist work; endconfig\n", "top": "cfg"},
    "encrypted parent": {"rtl/used.sv": "module used;\n`pragma protect begin_protected\nx#$%\n"
                                        "`pragma protect end_protected\nendmodule\n"},
    "encrypted by a comment pragma": {"rtl/used.sv": "module used;\n//pragma protect begin\nx#$%\nendmodule\n"},
    "include through a macro": {"sim/tb.sv": "module tb; used u ();\n`include `BODY\nendmodule\n"},
    "escaped name": {"sim/tb.sv": "module tb; \\spare u (.a(1'b0)); endmodule\n"},
    "generated module name": {"rtl/spare.sv": "`define ME spare\nmodule `ME (input a); endmodule\n"},
    "module from a file-level macro": {"rtl/spare.sv": "module other; endmodule\n`MAKE_BLOCK(spare)\n"},
    "shared macro": {"rtl/spare.sv": "`define LIMIT 3\n" + SPARE,
                     "sim/tb.sv": "module tb; used #(`LIMIT) u (); endmodule\n"},
    "shared typedef": {"rtl/spare.sv": "typedef logic [3:0] nibble_t;\n" + SPARE},
    "package": {"rtl/spare.sv": "package spare_pkg; endpackage\n"},
    "class": {"rtl/spare.sv": "interface class spare; endclass\n"},
    "no design unit": {"rtl/spare.sv": "assign a = b;\n"},
    "missing top": {"top": "absent"},
    "no top": {"top": ""},
    "one unknown of two tops": {"top": "tb glbl"},
    "second top": {"top": "tb,spare"},
    "command-line define": {"flags": ["--context", "iverilog|tb|DUT=spare||0|||-s tb"]},
    "second top in tool arguments": {"flags": ["--context", "iverilog|tb|||0||-s spare|-s tb"]},
    "library directory in tool arguments": {"flags": ["--context", "iverilog|tb|||0||-y vendor|-s tb"]},
    "extra source in tool arguments": {"flags": ["--context", "iverilog|tb|||0||wrap.sv|-s tb"]},
    "every module is a top": {"flags": ["--tool", "vcs", "--context", "uvm:base_test"]},
    "included fragment": {"sim/body.inc": "spare u (.a(1'b0));\n",
                          "sim/tb.sv": 'module tb;\n`include "body.inc"\nendmodule\n'},
    "macro in an included fragment": {"sim/m.inc": "`define MK(n) spare n (.a(1'b0));\n",
                                      "sim/tb.sv": '`include "m.inc"\nmodule tb; `MK(u) endmodule\n'},
    "include inside a line": {"sim/body.inc": "spare u (.a(1'b0));\n",
                              "sim/tb.sv": 'module tb; `include "body.inc"\nendmodule\n'},
    "comment inside a macro": {"sim/tb.sv": "`define INST(n) \\\n// make one \\\nsp``n u_``n (.a(1'b0));\n"
                                            "module tb; `INST(are) endmodule\n"},
    "macro defined nowhere": {"sim/tb.sv": "module tb; `DUT u (); endmodule\n"},
    "library encrypted by a directive": {"sim/tb.sv": "module tb;\n`protected\nx#$%\n`endprotected\nendmodule\n"},
    "quoted define": {"sim/tb.sv": "module tb; `DUT u (); endmodule\n",
                      "flags": ["--context", "iverilog|tb|||0||-DDUT='spare'|-s tb"]},
    "define of several words": {"sim/tb.sv": "`ifndef DUT\n`define DUT used\n`endif\nmodule tb; `DUT u (); endmodule\n",
                                "flags": ["--context", "iverilog|tb|||0||-DDUT='(*k*) spare'|-s tb"]},
    "text after a macro call": {"sim/tb.sv": "`define P(x) x\nmodule tb; `P(sp)are u (); endmodule\n"},
    "adjacent macros": {"sim/tb.sv": "`define A sp\n`define B are\nmodule tb; `A`B u (); endmodule\n"},
    "nested parentheses in macro parameters": {
        "sim/tb.sv": "`define INST(w=(1), n=are) sp``n u_``n ();\nmodule tb; `INST() endmodule\n"},
    "parameter list too nested to read": {
        "sim/tb.sv": "`define INST(w=((1)), n=are) sp``n u_``n ();\nmodule tb; `INST() endmodule\n"},
    "default value of a macro parameter": {
        "sim/tb.sv": "`define INST(m=spare) m u ();\nmodule tb; `INST() endmodule\n"},
    "macro name pasted from an argument": {
        "sim/tb.sv": "`define a_mk used u ();\n`define b_mk spare u ();\n`define MK(n) `n``_mk\n"
                     "module tb; `MK(b) endmodule\n"},
    "project macro with a UVM name": {"sim/tb.sv": "`define UVM_DUT spare\nmodule tb; `UVM_DUT u (); endmodule\n"},
    "triple-quoted string": {
        "sim/tb.sv": 'module tb; initial $display("""a " b"""); spare u (); initial $display(" "); endmodule\n'},
    "blank after a continuation": {
        "sim/tb.sv": "`define INST(n) wire q; \\ \nsp``n u ();\nmodule tb; `INST(are) endmodule\n"},
    "conditional module name": {"rtl/spare.sv": "module\n`ifdef Q\na1\n`else\nspare\n`endif\n(input a); endmodule\n"},
    "escaped second module": {"rtl/spare.sv": "module helper; endmodule\nmodule \\$x (input a); endmodule\n",
                              "sim/tb.sv": "module tb; \\$x u (1'b0); endmodule\n"},
    "escaped name with punctuation": {"rtl/spare.sv": "module helper; endmodule\nmodule \\a+b (input a); endmodule\n",
                                      "sim/tb.sv": "module tb; \\a+b u (1'b0); endmodule\n"},
    "command file in tool arguments": {"flags": ["--context", "iverilog|tb|||0||-c extra.f|-s tb"]},
    "attached library directory": {"flags": ["--context", "iverilog|tb|||0||-yvendor|-s tb"]},
    # Verilator loads a module that no source defines from an include directory or its working directory.
    "module in an include directory": {**WRAPPED, "rtl/include/wrap.sv": WRAP, "flags": ["--tool", "verilator"]},
    "module in an include directory of the tool arguments": {
        **WRAPPED, "cells/wrap.v": WRAP, "flags": ["--tool", "verilator", "--context", "verilator|tb|||0||-I../cells"]},
    "module in a quoted include directory": {
        **WRAPPED, "cells/wrap.v": WRAP,
        "flags": ["--tool", "verilator", "--context", "verilator|tb|||0||+incdir+../sim+'../cells'"]},
    "module in the output directory": {**WRAPPED, "out/wrap.sv": WRAP, "flags": ["--tool", "verilator"]},
    "pasted name of a module in an include directory": {
        "sim/tb.sv": "`define INST(n) wr``n u ();\nmodule tb; `INST(ap) endmodule\n", "rtl/include/wrap.sv": WRAP,
        "flags": ["--tool", "verilator"]},
    "library extension in tool arguments": {
        **WRAPPED, "cells/wrap.vlib": WRAP,
        "flags": ["--tool", "verilator", "--context", "verilator|tb|||0||-I../cells +libext+.vlib"]},
    "project file beside the UVM library": {
        "verif/uvm_pkg.sv": "package uvm_pkg; endpackage\n", "verif/uvm_macros.svh": "`define uvm_info(a)\n",
        "verif/uvm_env_wrap_top.sv": WRAP.replace("wrap", "uvm_env_wrap_top"),
        "sim/tb.sv": '`include "uvm_macros.svh"\nmodule tb; uvm_env_wrap_top w (); endmodule\n',
        "flags": ["--include-dir", "verif"]},
    "option from a shell variable": {**DEFAULT_DUT, "flags": ["--context", "iverilog|tb|||0||$MYDEFS|-s tb"]},
    "option from a command": {**DEFAULT_DUT, "flags": ["--context", "iverilog|tb|||0||`cat defs`|-s tb"]},
}


@pytest.mark.parametrize("case", REACHED.values(), ids=REACHED.keys())
def test_undecidable_or_indirect_use_is_never_a_false_block(tmp_project, case):
    files = {"rtl/spare.sv": SPARE, **{k: v for k, v in TWO_BLOCKS.items() if k != "rtl/spare.sv"},
             **{k: v for k, v in case.items() if "/" in k}}
    compiled = [name for name in files if name.endswith(".sv") and not name.endswith("/wrap.sv")]
    write_files(tmp_project, {"rtl/include/empty.svh": "", "out/tool.log": "", **files})
    path, record = begin_run(tmp_project, "--include-dir", "rtl/include", *case.get("flags", []),
                             top=case.get("top", "tb"), sources=compiled)
    assert "rtl/spare.sv" not in record.get("not_exercised", [])
    finish_run(path, tmp_project)
    (tmp_project / ".rat/state/rtl-modified-files.txt").write_text("rtl/spare.sv\n")
    assert stop(tmp_project) == {"continue": True}


@pytest.mark.parametrize("files", [
    {"sim/tb.sv": "module tb; // spare\n  used u_used (); /* spare u (); */ endmodule\n"},
    {"sva/bind.sv": "bind spare used u_used ();\n"},  # naming a target does not instantiate it
    {"sim/tb.sv": 'module tb; used u (); initial $display("no spare here"); initial $dumpfile("spare.vcd"); endmodule\n'},
    {"rtl/include/m.svh": "`define JOIN(a, b) a``b\n"},  # never included
    # Macros that every testbench uses must not make the answer undecidable.
    {"rtl/include/m.svh": "`define NAME(n) u_``n\n`define UNUSED(a, b) a``b``VENDOR\n`define CHECK(n, e) \\\n"
                          "  n: assert property (@(posedge clk) e) else `log_``error(`\"n`\")\n`define log_error(m)\n",
     "sim/tb.sv": '`include "m.svh"\n`timescale 1ns/1ps\nmodule tb; used `NAME(a) (); logic [`W-1:0] w = 8\'h`V;\n'
                  "`CHECK(ok, w)\ninitial if(w)begin `uvm_info(`__FILE__, $sformatf(\"%0d\", `__LINE__), UVM_LOW) end\n"
                  "endmodule\n",
     "flags": ["--context", "iverilog|tb|W=8 V=3||0|||-s tb", "--include-dir", "rtl/include"]},
    {"rtl/spare.sv": "`timescale 1ns/1ps\n/* verilator lint_off UNUSED */\n`default_nettype none\nimport p::*;\n"
                     "(* keep *) module spare; endmodule : spare\n`default_nettype wire\n"},
    # Include directories with modules that this design does not name.
    {"cells/old.svh": "", "flags": ["--tool", "verilator", "--include-dir", "rtl", "--context",
                                    "verilator|tb|W=8||0||-Wno-IMPLICIT -I../rtl +incdir+../cells -CFLAGS -O2"]},
    {"verif/uvm_pkg.sv": 'package uvm_pkg;\n`include "uvm_macros.svh"\n`include "uvm_base.svh"\nendpackage\n',
     "verif/uvm_macros.svh": "`define uvm_info(a) spare a``b\n", "verif/uvm_base.svh": "`VENDOR spare\n",
     "sim/tb.sv": '`include "uvm_macros.svh"\nmodule tb; import uvm_pkg::*; used u (); initial `uvm_info(x) endmodule\n',
     "flags": ["--include-dir", "verif", "--tool", "verilator"]},
])
def test_uninstantiated_block_gets_no_credit(tmp_project, files):
    flags = files.get("flags", [])
    write_files(tmp_project, {**TWO_BLOCKS, "out/tool.log": "", **{k: v for k, v in files.items() if k != "flags"}})
    assert begin_run(tmp_project, *flags)[1]["not_exercised"] == ["rtl/spare.sv"]


@pytest.mark.parametrize("line", [
    'localparam string D = "host interface control";\n', "interface a;\n", "endmodule\n", "module `M ;\n", "/* x\n",
    "`define A(\n", "sp``n `A`B )x\n", " " * 200 + "\n", '"\\"\n', "(*\n", "import p\n", '"""\n', "`include `X\n"])
def test_source_scan_time_is_linear(tmp_path, monkeypatch, line):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    import verify_evidence as evidence
    path = tmp_path / "big.sv"
    path.write_text("package p;\n" + line * (1_000_000 // len(line)))
    started = time.process_time()
    evidence.not_exercised(tmp_path, "tb", [path], [path], "")
    assert time.process_time() - started < 10  # about 1 s; the quadratic scan took minutes


@pytest.mark.parametrize("text,expected", [
    ("a.sv // don't use b.sv\nc.sv # nor \"d.sv\n", ["a.sv", "c.sv"]),
    ("/* old:\n b.sv // x\n*/ a.sv /* b.sv */ c.sv\n/**/ d.sv", ["a.sv", "c.sv", "d.sv"]),
    (".//a.sv rtl//b.sv", [".//a.sv", "rtl//b.sv"]),
    ("+define+DLY=#5+N=1 +define+U=a//b", ["+define+DLY=#5+N=1", "+define+U=a//b"]),
    ("\"my dir // x/a.sv\" '# b.sv' +define+S=\\\"q\\\"", ["my dir // x/a.sv", "# b.sv", '+define+S="q"']),
    ("//a.sv\n#b.sv\n", []),
    ("/* a *//* b */ a.sv /* c */// d\n\f\n\vc.sv\r\n", ["a.sv", "c.sv"]),
    ("+define+INIT='1 +define+RST='0+W=8'h3c b.sv", ["+define+INIT='1", "+define+RST='0+W=8'h3c", "b.sv"]),
    ("+define+N='hello'+D='d0'+P='{1,2}' +define+R='8'\"'\"'h1'+Q={'1,'0}",
     ["+define+N=hello+D=d0+P={1,2}", "+define+R=8'h1+Q={'1,'0}"]),
    ("+define+A='0+B='1 + 2 '+C='h1 b.sv", ["+define+A='0+B=1 + 2 +C='h1", "b.sv"]),
    ("+define+W='1 << 4'+S=' ' // don't\n+define+V='h1 // 2'+A='1 +define+B='0 a.sv",
     ["+define+W=1 << 4+S= ", "+define+V=h1 // 2+A='1", "+define+B='0", "a.sv"]),
    ("+define+S='\"a b\"'+N='1' '+define+V=8'\\''d1' +incdir+'my dir'",
     ['+define+S="a b"+N=1', "+define+V=8'd1", "+incdir+my dir"]),
])
def test_filelist_comments_start_only_where_an_entry_could(tmp_path, text, expected):
    (tmp_path / "x.f").write_text(text)
    assert evidence.filelist_tokens(tmp_path / "x.f") == expected


@pytest.mark.parametrize("definition,accepted", [
    ("CHECK#on", False), ("CHECK//on", False), ("DLY=5//ns", False), ("DLY=5/*ns*/", False),
    ("DLY=#5", True), ("HALF=W/2", True), ('URL=\\"http://x\\"', True), ("${NAME}=1", True)])
def test_a_comment_glued_to_a_macro_stops(tmp_path, definition, accepted):
    """The macro would get another name, and the check behind its `ifdef would vanish from a PASS."""
    (tmp_path / "a.sv").touch()
    (tmp_path / "x.f").write_text(f"+define+A+{definition}\na.sv\n")
    if accepted:
        assert evidence.source_paths(tmp_path, [], "x.f")
    else:
        with pytest.raises(ValueError, match="put a space before the comment"):
            evidence.source_paths(tmp_path, [], "x.f")


def test_filelist_libraries_and_defines_reach_blocks(tmp_project):
    write_files(tmp_project, {**TWO_BLOCKS, "lib/cell.v": "module cell_a; spare u (); endmodule\n",
                              "sim/tb.sv": "module tb; `DUT u (); endmodule\n",
                              "plain.f": "rtl/used.sv rtl/spare.sv\n+define+DUT=used\n",
                              "library.f": "rtl/used.sv rtl/spare.sv\n-y lib\n"})
    source = ["sim/tb.sv"]
    assert begin_run(tmp_project, "--filelist", "plain.f", sources=source)[1]["not_exercised"] == ["rtl/spare.sv"]
    assert "not_exercised" not in begin_run(tmp_project, "--filelist", "library.f", sources=source)[1]


@pytest.mark.parametrize("options,expected", [
    ("", ["rtl/spare.sv"]), ("COMPILE_ARGS += -y vendor\n", None), ("COMPILE_ARGS += -DDUT=spare\n", []),
    ("IMPL ?= x\nCOMPILE_ARGS += -DDUT=$(IMPL)\n", None), ("include ../common.mk\n", None),
    ("include extra.mk\n", ["rtl/spare.sv"]),
    ("COMPILE_ARGS += $(DEFS)\n", None), ("EXTRA_ARGS += -g2012 \\\n  $(addprefix -D,$(DEFINES))\n", None),
    ("COMPILE_ARGS += +incdir+../cells -I$(CURDIR)/../cells\n", ["rtl/spare.sv"])])
def test_cocotb_run_starts_at_the_dut_and_reads_makefile_options(tmp_project, options, expected):
    template = (REPO_ROOT / "skills/rat-init-project/templates/cocotb-makefile").read_text()
    write_files(tmp_project, {**TWO_BLOCKS, "sim/Makefile": template + "TOPLEVEL = used\n" + options, "sim/extra.mk": "",
                              "rtl/used.sv": "`ifndef DUT\n`define DUT leaf\n`endif\nmodule used; `DUT u (); endmodule\n"})
    flags = ("--dependency", "sim/Makefile", "--dependency", "sim/extra.mk", "--context", "cocotb Makefile SIM=icarus")
    assert begin_run(tmp_project, *flags, top="used", sources=["rtl/used.sv", "rtl/spare.sv"])[1].get(
        "not_exercised") == expected


@pytest.mark.parametrize("options,environment,expected", [
    ("", {}, ["rtl/spare.sv"]), ("COMPILE_ARGS += +incdir+../rtl/include\n", {}, ["rtl/spare.sv"]),
    ("COMPILE_ARGS += +incdir+../cells\n", {}, None), ("VERILOG_INCLUDE_DIRS += ../cells\n", {}, None),
    ("COMPILE_ARGS += -I$(CELLS)\n", {}, None), ("VERILOG_INCLUDE_DIRS += $(CELLS)\n", {}, None),
    ("", {"EXTRA_ARGS": "-I../cells"}, None), ("", {"COMPILE_ARGS": "$(CELLS)"}, None)])
def test_cocotb_with_verilator_searches_include_directories(tmp_project, monkeypatch, options, environment, expected):
    for name in ("COMPILE_ARGS", "EXTRA_ARGS"):
        monkeypatch.setenv(name, environment.get(name, ""))
    template = (REPO_ROOT / "skills/rat-init-project/templates/cocotb-makefile").read_text()
    write_files(tmp_project, {**TWO_BLOCKS, "sim/Makefile": template + "TOPLEVEL = used\n" + options, "cells/leaf.sv": "",
                              "rtl/include/empty.svh": "", "rtl/used.sv": "module used; leaf u (); endmodule\n"})
    flags = ("--dependency", "sim/Makefile", "--tool", "verilator", "--context", "cocotb Makefile SIM=verilator")
    assert begin_run(tmp_project, *flags, top="used", sources=["rtl/used.sv", "rtl/spare.sv"])[1].get(
        "not_exercised") == expected


def test_a_rerun_resolves_an_older_failure_of_a_file_it_no_longer_credits(tmp_project):
    write_files(tmp_project, {**TWO_BLOCKS, "sim/tb_spare.sv": "module tb_spare; spare u (); endmodule\n"})
    index = tmp_project / ".rat/state/verify-evidence.json"
    for code in (1, 0):
        finish_run(begin_run(tmp_project)[0], tmp_project, code)
    data = json.loads(index.read_text())
    del data["runs"][0]["not_exercised"]  # the failure was recorded before the field existed
    index.write_text(json.dumps(data))
    finish_run(begin_run(tmp_project, top="tb_spare")[0], tmp_project)
    (tmp_project / ".rat/state/rtl-modified-files.txt").write_text("rtl/spare.sv\n")
    assert stop(tmp_project) == {"continue": True}


def test_a_failure_does_not_block_a_file_that_its_top_never_uses(tmp_project):
    write_files(tmp_project, {**TWO_BLOCKS, "sim/tb_spare.sv": "module tb_spare; spare u (); endmodule\n"})
    finish_run(begin_run(tmp_project)[0], tmp_project, 1)
    track = tmp_project / ".rat/state/rtl-modified-files.txt"
    track.write_text("rtl/used.sv\n")
    assert "unresolved failing case" in stop(tmp_project)["reason"]
    track.write_text("rtl/spare.sv\n")
    assert "unresolved failing case" not in stop(tmp_project)["reason"]
    finish_run(begin_run(tmp_project, top="tb_spare")[0], tmp_project)
    assert stop(tmp_project) == {"continue": True}


def test_run_only_keeps_the_project_relative_unreached_files(tmp_project):
    write_files(tmp_project, TWO_BLOCKS)
    (tmp_project / "out").mkdir()
    (tmp_project / "out/simv").write_text("binary")
    path, _ = begin_run(tmp_project, "--artifact", str(tmp_project / "out/simv"))
    finish_run(path, tmp_project)
    _, record = begin_run(tmp_project, "--run-only")
    assert record["not_exercised"] == ["rtl/spare.sv"]


def test_evidence_from_an_execution_host_names_the_local_unreached_files(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    from eda_runner import import_remote_evidence
    remote, local = tmp_path / "remote", tmp_path / "local"
    for root in (remote, local):
        write_files(root, {**TWO_BLOCKS, ".rat/state/keep": ""})
    finish_run(begin_run(remote)[0], remote)
    for log in remote.glob("*.log"):  # results are fetched before their evidence
        (local / log.name).write_bytes(log.read_bytes())
    assert import_remote_evidence(remote / ".rat/state/verify-evidence.json", local, str(remote), 0) == 1
    (local / ".rat/state/rtl-modified-files.txt").write_text("rtl/used.sv\nrtl/spare.sv\n")
    blocked = stop(local)
    assert "verification: rtl/spare.sv." in blocked["reason"]


CNT = "module cnt(input clk, output o_q); endmodule\n"
SYSTEM = {"rtl/cnt.sv": CNT, "rtl/sys.sv": "module sys; cnt u (); endmodule\n",
          "sim/tb_cnt.sv": "module tb_cnt; cnt u (); endmodule\n", "sim/tb_sys.sv": "module tb_sys; sys u (); endmodule\n"}
SYSTEM_RUN = ("rtl/cnt.sv", "rtl/sys.sv", "sim/tb_sys.sv")


def run_sim_record(root, tool, top, sources, *flags, defines="", parameters="", library="", arguments="", code=0, phase="run",
                   output=None):
    """A finished record with the context that run_sim.sh writes."""
    context = f"{tool}|{top}|{defines}|{parameters}|0|{library}|{arguments}" + (f"|-s {top}" if tool == "iverilog" else "")
    path, _ = begin_run(root, "--tool", tool, "--context", context, "--options", context, *flags, top=top, sources=sources)
    return finish_run(path, root, code, "--phase", phase, output=output)


def gate(root, *tracked):
    track = root / ".rat/state/rtl-modified-files.txt"
    track.write_text("".join(name + "\n" for name in tracked))
    for budget in (root / ".rat/state").glob("stop-budget*"):
        budget.unlink()
    answer = stop(root)
    if answer == {"continue": True} and not track.exists():
        return "open"
    return answer["decision"]


@pytest.mark.parametrize("sources,options,expected", [
    (SYSTEM_RUN, {}, "open"),  # everything that the failed run would have used, on another simulator
    (SYSTEM_RUN, {"arguments": "-Wno-WIDTH --trace -j 4"}, "open"),
    (("rtl/cnt.sv", "sim/tb_cnt.sv"), {"top": "tb_cnt"}, "block"),
    (("rtl/cnt.sv", "rtl/sys.sv", "sim/tb_sys.sv", "sim/tb_cnt.sv"), {"top": "tb_cnt"}, "block"),  # compiled only
    (SYSTEM_RUN, {"defines": "FAST"}, "block"), (SYSTEM_RUN, {"parameters": "W=4"}, "block"),
    (SYSTEM_RUN, {"arguments": "-DFAST"}, "block"), (SYSTEM_RUN, {"arguments": "-GW=4"}, "block"),
    (SYSTEM_RUN, {"filelist": "+define+FAST\n"}, "block"),
])
def test_failed_build_is_resolved_only_by_a_pass_of_the_same_design(tmp_project, sources, options, expected):
    write_files(tmp_project, SYSTEM)
    failure = run_sim_record(tmp_project, "iverilog", "tb_sys", SYSTEM_RUN, code=2, phase="compile")
    assert failure["verdict"] == "FAIL" and failure["failed_before_simulation"] is True
    options, flags = dict(options), ()
    if "filelist" in options:
        (tmp_project / "defines.f").write_text(options.pop("filelist"))
        flags = ("--filelist", "defines.f")
    passed = run_sim_record(tmp_project, "verilator", options.pop("top", "tb_sys"), sources, *flags, **options)
    assert passed["verdict"] == "PASS"
    assert gate(tmp_project, "rtl/cnt.sv") == expected


@pytest.mark.parametrize("code,verdict", [(124, "TIMEOUT"), (125, "STALL")])
@pytest.mark.parametrize("phase,expected", [("compile", "open"), ("run", "block")])
def test_a_time_limit_in_the_build_is_a_failed_build(tmp_project, code, verdict, phase, expected):
    """A compiler that waits for a licence simulated nothing; a simulation at its limit may hang."""
    write_files(tmp_project, SYSTEM)
    failure = run_sim_record(tmp_project, "iverilog", "tb_sys", SYSTEM_RUN, code=code, phase=phase, output=f"RAT_{verdict}\n")
    assert failure["verdict"] == verdict
    run_sim_record(tmp_project, "verilator", "tb_sys", SYSTEM_RUN)
    assert gate(tmp_project, "rtl/cnt.sv") == expected


def test_failure_in_the_simulation_or_after_the_pass_stays_open(tmp_project):
    write_files(tmp_project, SYSTEM)
    run_sim_record(tmp_project, "verilator", "tb_sys", SYSTEM_RUN)
    run_sim_record(tmp_project, "iverilog", "tb_sys", SYSTEM_RUN, code=2, phase="compile")
    assert gate(tmp_project, "rtl/cnt.sv") == "block"  # the PASS is older
    run_sim_record(tmp_project, "verilator", "tb_sys", SYSTEM_RUN)
    assert gate(tmp_project, "rtl/cnt.sv") == "open"
    failed = run_sim_record(tmp_project, "iverilog", "tb_sys", SYSTEM_RUN, code=1)
    assert "failed_before_simulation" not in failed
    run_sim_record(tmp_project, "verilator", "tb_sys", SYSTEM_RUN)
    assert gate(tmp_project, "rtl/cnt.sv") == "block"


@pytest.mark.parametrize("files", [
    {"rtl/sys.sv": "package sys_pkg; endpackage\n" + SYSTEM["rtl/sys.sv"]},  # a package makes the file count as used
    {"rtl/cnt.sv": CNT + SYSTEM["rtl/sys.sv"], "rtl/sys.sv": ""},
    {"sim/tb_cnt.sv": "module tb_cnt; cnt u ();\n`ifdef FULL\n sys s ();\n`endif\nendmodule\n"},
    {"sim/tb_cnt.sv": "module tb_cnt; cnt u (); if (0) begin sys s (); end endmodule\n"},
    {"sim/tb_cnt.sv": "module tb_cnt; sys s (); endmodule\n"},
])
def test_pass_of_another_top_never_resolves_a_failed_build(tmp_project, files):
    """The names in a file cannot show that the PASS elaborated the failed top."""
    write_files(tmp_project, {**SYSTEM, **files})
    sources = ("rtl/cnt.sv", "rtl/sys.sv")
    run_sim_record(tmp_project, "iverilog", "sys", sources, code=2, phase="compile")
    passed = run_sim_record(tmp_project, "iverilog", "tb_cnt", (*sources, "sim/tb_cnt.sv"))
    assert passed["verdict"] == "PASS" and "rtl/cnt.sv" not in passed.get("not_exercised", ())
    assert gate(tmp_project, "rtl/cnt.sv") == "block"


@pytest.mark.parametrize("cnt,failed,passed,expected", [
    (CNT, ("sim/tb_cnt.sv",), ("rtl/cnt.sv", "sim/tb_cnt.sv"), "open"),  # the first call lacked a file
    (CNT, ("rtl/cnt.sv", "sim/tb_cnt.sv"), ("sim/tb_cnt.sv", "rtl/cnt.sv"), "open"),
    ("`define FAST\n" + CNT, ("sim/tb_cnt.sv",), ("rtl/cnt.sv", "sim/tb_cnt.sv"), "block"),
    ("`define FAST\n" + CNT, ("rtl/cnt.sv", "sim/tb_cnt.sv"), ("sim/tb_cnt.sv", "rtl/cnt.sv"), "block"),
])
def test_another_file_list_resolves_a_failed_build_unless_macros_can_leak(tmp_project, cnt, failed, passed, expected):
    write_files(tmp_project, {**SYSTEM, "rtl/cnt.sv": cnt, "rtl/unread.svh": "`define OTHER\n"})
    run_sim_record(tmp_project, "iverilog", "tb_cnt", failed, code=2, phase="compile")
    run_sim_record(tmp_project, "verilator", "tb_cnt", passed)
    assert gate(tmp_project, "sim/tb_cnt.sv") == expected


GUARDED = "`ifndef DEFS_SVH\n`define DEFS_SVH\ntypedef logic bit_t;\n`endif\n"
PACKAGE = "package p; endpackage\n"


@pytest.mark.parametrize("files,order,expected", [
    ({}, "p cnt tb_cnt", "open"),
    ({"rtl/p.sv": "`ifndef P_SV\n`define P_SV\n" + PACKAGE + "`endif\n"}, "p cnt tb_cnt", "open"),
    ({}, "p tb_cnt cnt", "block"),
    ({"rtl/p.sv": '`include "defs.svh"\n' + PACKAGE}, "p cnt tb_cnt", "block"),  # cnt.sv then includes an empty text
    ({"rtl/p.sv": "`include `NAME\n" + PACKAGE}, "p cnt tb_cnt", "block"),
    ({"rtl/p.sv": "`define FAST\n" + PACKAGE}, "p cnt tb_cnt", "block"),
    ({"rtl/p.sv": "`undef DEFS_SVH\n" + PACKAGE}, "p cnt tb_cnt", "block"),
    ({"rtl/p.sv": "//pragma protect begin\n" + PACKAGE}, "p cnt tb_cnt", "block"),
    ({"rtl/defs.svh": GUARDED.replace("typedef", "`define FAST\ntypedef")}, "p cnt tb_cnt", "block"),
    ({"rtl/defs.svh": GUARDED.replace("`define DEFS_SVH", "`define DEFS_SVH 1")}, "p cnt tb_cnt", "block"),
    ({"rtl/defs.svh": GUARDED.replace("`define DEFS_SVH", "`define OTHER")}, "p cnt tb_cnt", "block"),
    ({"rtl/p.sv": "`ifdef DEFS_SVH\n`endif\n" + PACKAGE}, "p cnt tb_cnt", "block"),
])
def test_an_include_guard_does_not_keep_a_failed_build(tmp_project, files, order, expected):
    """A package was missing from the list, and the list with it can never fail again."""
    write_files(tmp_project, {"rtl/defs.svh": GUARDED, "rtl/cnt.sv": '`include "defs.svh"\n' + CNT, "rtl/p.sv": PACKAGE,
                              "sim/tb_cnt.sv": SYSTEM["sim/tb_cnt.sv"], **files})
    flags = ("--include-dir", "rtl")
    paths = {"p": "rtl/p.sv", "cnt": "rtl/cnt.sv", "tb_cnt": "sim/tb_cnt.sv"}
    run_sim_record(tmp_project, "iverilog", "tb_cnt", ("rtl/cnt.sv", "sim/tb_cnt.sv"), *flags, code=2, phase="compile")
    passed = run_sim_record(tmp_project, "iverilog", "tb_cnt", [paths[name] for name in order.split()], *flags)
    assert passed["verdict"] == "PASS"
    assert gate(tmp_project, "sim/tb_cnt.sv") == expected


def test_pass_with_other_include_directories_does_not_resolve_a_failed_build(tmp_project):
    write_files(tmp_project, {**SYSTEM, "rtl/cnt.sv": '`include "size.svh"\n' + CNT, "rtl/big/size.svh": "`define BIG\n",
                              "rtl/small/size.svh": "", "big.f": "+incdir+rtl/big\n", "small.f": "+incdir+rtl/small\n"})
    sources = ("rtl/cnt.sv", "sim/tb_cnt.sv")
    run_sim_record(tmp_project, "iverilog", "tb_cnt", sources, "--filelist", "big.f", code=2, phase="compile")
    run_sim_record(tmp_project, "iverilog", "tb_cnt", sources, "--filelist", "small.f")
    assert gate(tmp_project, "rtl/cnt.sv") == "block"
    run_sim_record(tmp_project, "verilator", "tb_cnt", sources, "--filelist", "big.f")
    assert gate(tmp_project, "rtl/cnt.sv") == "open"


@pytest.mark.parametrize("macro,expected", [("__ICARUS__", "block"), ("VERILATOR", "block"), ("FAST", "open"),
                                            ("__CNT_SV__\n`define __CNT_SV__", "open"),
                                            ("FAST\nlocalparam V = `__VERILATOR_VERSION_INTEGER__;", "block"),
                                            ("FAST\nlocalparam V = `__LINE__;", "open"),
                                            # A default for a macro of a simulator is no include guard.
                                            ("__VERILATOR_VERSION_INTEGER__\n`define __VERILATOR_VERSION_INTEGER__ 0", "block"),
                                            ("VERILATOR\n`define VERILATOR", "block"),
                                            ("SYSTEMVERILOG\n`define SYSTEMVERILOG 0", "block"),
                                            ("__SYNC_FUNC_SV__\n`define __SYNC_FUNC_SV__", "open")])
def test_another_simulator_does_not_resolve_a_file_that_tests_for_simulators(tmp_project, macro, expected):
    write_files(tmp_project, {**SYSTEM, "rtl/cnt.sv": f"`ifndef {macro}\n`endif\n{CNT}"})
    sources = ("rtl/cnt.sv", "sim/tb_cnt.sv")
    run_sim_record(tmp_project, "verilator", "tb_cnt", sources, code=2, phase="compile")
    run_sim_record(tmp_project, "iverilog", "tb_cnt", sources)
    assert gate(tmp_project, "rtl/cnt.sv") == expected


@pytest.mark.parametrize("failed,passed,expected", [
    (("--source", "sim/a.cpp"), ("--source", "sim/b.cpp"), "block"),
    (("--source", "sim/a.cpp"), ("--source", "sim/a.cpp"), "open"),
    ((), ("--source", "sim/a.cpp"), "block"),  # a harness replaces the bench
    ((), ("--source", "sim/model.c"), "open"),  # a DPI model was forgotten
    (("--runtime-args", "+HARD"), (), "block"), (("--runtime-args", "+HARD"), ("--runtime-args", "+HARD"), "open"),
    (("--runtime-args", "+$T"), ("--runtime-args", "+$T"), "block"), ((), ("--seeds=1",), "block"),
    (("--seeds=7",), ("--seeds=1",), "block"), (("--seeds=7",), ("--seeds=7",), "open"),
    ({"library": "a.so"}, {"library": "b.so"}, "block"), ({"library": "a.so"}, {}, "block"),
    ({}, {"library": "a.so"}, "open"),
])
def test_another_harness_or_library_does_not_resolve_a_failed_build(tmp_project, failed, passed, expected):
    write_files(tmp_project, {**SYSTEM, "sim/a.cpp": "int main() {}\n", "sim/b.cpp": "int main() {}\n", "l.f": "\n",
                              "sim/model.c": "int model(void) { return 0; }\n", "a.so": "", "b.so": ""})
    sources = ("rtl/cnt.sv", "sim/tb_cnt.sv")
    for given, code, extra in ((failed, 1, ()), (passed, 0, ("--filelist", "l.f"))):  # not the same case, by the list
        flags, options = ((), given) if isinstance(given, dict) else (given, {})
        flags += ("--dependency", options["library"]) if options else ()
        run_sim_record(tmp_project, "verilator", "tb_cnt", sources, *flags, *extra, code=code,
                       phase="run" if not code else "compile", **options)
    assert gate(tmp_project, "rtl/cnt.sv") == expected


def test_forgotten_harness_of_a_dut_resolves_its_failed_build(tmp_project):
    write_files(tmp_project, {**SYSTEM, "main.cpp": "int main() {}\n", "l.f": "\n"})
    run_sim_record(tmp_project, "verilator", "cnt", ("rtl/cnt.sv",), code=1, phase="compile")
    run_sim_record(tmp_project, "verilator", "cnt", ("rtl/cnt.sv",), "--source", "main.cpp", "--filelist", "l.f")
    assert gate(tmp_project, "rtl/cnt.sv") == "open"


def test_failed_build_on_an_execution_host_is_resolved_there(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    from eda_runner import import_remote_evidence
    remote, local = tmp_path / "remote", tmp_path / "local"
    for root in (remote, local):
        write_files(root, {**SYSTEM, "l.f": "+incdir+inc\n", "inc/a.svh": "", "m.so": "", ".rat/state/keep": ""})
    run = ("tb_cnt", ("rtl/cnt.sv", "sim/tb_cnt.sv"), "--filelist", "l.f", "--dependency", "m.so")
    run_sim_record(remote, "verilator", *run, library=f"{remote}/m.so", code=1, phase="compile")
    run_sim_record(remote, "iverilog", *run, library="/another/workspace/m.so")
    for log in remote.glob("*.log"):
        (local / log.name).write_bytes(log.read_bytes())
    evidence = remote / ".rat/state/verify-evidence.json"
    assert import_remote_evidence(evidence, local, str(remote), 0) == 2
    evidence.rename(tmp_path / "gone.json")
    (remote / "rtl").rename(tmp_path / "gone")  # the host's files cannot be read here
    for record in json.loads((local / ".rat/state/verify-evidence.json").read_text())["runs"]:
        assert str(remote) not in json.dumps([record["hdl_files"], record["search"]])
        assert str(local / "inc") in record["search"]
    assert gate(local, "rtl/cnt.sv") == "open"


def test_a_file_named_twice_keeps_its_place_in_the_filelist(tmp_project):
    """run_sim.sh compiles it there, and another order can give a macro another meaning."""
    write_files(tmp_project, {**SYSTEM, "rtl/hard.sv": "`define HARD\n", "a.f": "rtl/hard.sv\nsim/tb_cnt.sv\nrtl/cnt.sv\n",
                              "b.f": "sim/tb_cnt.sv\nrtl/hard.sv\nrtl/cnt.sv\n"})
    failed = run_sim_record(tmp_project, "verilator", "tb_cnt", ("sim/tb_cnt.sv",), "--filelist", "a.f", code=1, phase="compile")
    assert [Path(name).name for name in failed["hdl_files"]] == ["hard.sv", "tb_cnt.sv", "cnt.sv"]
    run_sim_record(tmp_project, "iverilog", "tb_cnt", ("sim/tb_cnt.sv",), "--filelist", "b.f")
    assert gate(tmp_project, "rtl/cnt.sv") == "block"


def test_expanded_variable_does_not_resolve_a_failed_build(tmp_project):
    """The same text can mean another value in the later run."""
    write_files(tmp_project, SYSTEM)
    run_sim_record(tmp_project, "iverilog", "tb_sys", SYSTEM_RUN, defines="W=$WIDTH", code=2, phase="compile")
    run_sim_record(tmp_project, "verilator", "tb_sys", SYSTEM_RUN, defines="W=$WIDTH")
    assert gate(tmp_project, "rtl/cnt.sv") == "block"


def test_not_run_neither_clears_nor_blocks(tmp_project):
    write_files(tmp_project, SYSTEM)
    sources = ("rtl/cnt.sv", "sim/tb_cnt.sv")
    for flags, code, phase in ((("--not-run", "the tool is missing"), 1, "compile"), ((), 3, "compile")):
        path, _ = begin_run(tmp_project, top="nowhere", sources=sources)
        record = finish_run(path, tmp_project, code, "--phase", phase, *flags)
        assert record["verdict"] == "NOT_RUN" and record["not_run_reason"]
    track = tmp_project / ".rat/state/rtl-modified-files.txt"
    track.write_text("rtl/cnt.sv\n")
    blocked = stop(tmp_project)
    assert blocked["decision"] == "block" and "unresolved failing" not in blocked["reason"]
    run_sim_record(tmp_project, "iverilog", "tb_cnt", sources)
    assert gate(tmp_project, "rtl/cnt.sv") == "open"


@pytest.mark.parametrize("files,flags", [
    ({"tb.sv": "module `NAME; endmodule\n"}, ()),  # a macro can form the name
    ({"tb.sv": "`define MK(n) module n``_x; endmodule\n"}, ()),
    ({"tb.sv": "module other; endmodule // top_x\n"}, ()),
    ({"tb.sv": "module other; endmodule\n`pragma protect begin\n"}, ()),
    ({"tb.sv": "module other; endmodule\n"}, ("--context", "iverilog|top_x|||0||-f more.f|-s top_x")),
    ({"tb.sv": "module other; endmodule\n", "l.f": "-y cells\n", "cells/a.v": ""}, ("--filelist", "l.f")),
    ({"tb.sv": '`include "a.inc"\n', "a.inc": '`include "b.inc"\n', "b.inc": "module top_x; endmodule\n"}, ()),
    ({"tb.sv": "`include `BODY\nmodule other; endmodule\n"}, ()),
])
def test_a_top_that_may_exist_keeps_the_compile_failure(tmp_project, files, flags):
    write_files(tmp_project, files)
    path, _ = begin_run(tmp_project, *flags, top="top_x", sources=["tb.sv"])
    assert finish_run(path, tmp_project, 1, "--phase", "compile")["verdict"] == "FAIL"


@pytest.mark.parametrize("module,expected", [("module t(input clk);", "NOT_RUN"), ("module t; initial forever #1;", None)])
@pytest.mark.parametrize("limit", ["TIMEOUT", "STALL"])
def test_time_limit_of_an_undriven_design_is_no_hang(tmp_project, limit, module, expected):
    write_files(tmp_project, {"t.sv": module + "\nendmodule\n"})
    path, _ = begin_run(tmp_project, top="t", sources=["t.sv"])
    assert finish_run(path, tmp_project, 124 if limit == "TIMEOUT" else 125, "--phase", "run", output=f"RAT_{limit}\n")["verdict"] == (
        expected or limit)


def test_library_form_of_a_top_keeps_the_compile_failure(tmp_project):
    write_files(tmp_project, {"tb.sv": "module tb_cnt; endmodule\n"})
    path, _ = begin_run(tmp_project, top="worklib.tb_cnt", sources=["tb.sv"])
    assert finish_run(path, tmp_project, 1, "--phase", "compile")["verdict"] == "FAIL"


@pytest.mark.parametrize("module,flags,expected", [
    ("module t(input logic clk);", (), "NOT_RUN"), ("module t #(parameter W = 1) (input [W-1:0] a, b);", (), "NOT_RUN"),
    ("module t import p::*; (input a);", (), "NOT_RUN"), ("module t(a);\ninput a;", (), "NOT_RUN"),
    ("module t; task drive(input logic a); endtask", (), "INCONCLUSIVE"), ("module t(output a);", (), "INCONCLUSIVE"),
    ("module t(input a = 1'b0);", (), "INCONCLUSIVE"), ("module t(input clk); initial #9 $finish;", (), "INCONCLUSIVE"),
    ("module t(\n`ifdef COCOTB\n input clk\n`endif\n);", (), "INCONCLUSIVE"),
    ("module t(\n`ifdef PG\n inout vdd,\n`ifdef VB\n input vb,\n`endif\n`endif\n input clk);", (), "NOT_RUN"),
    ("module t(input clk);\nsub #(4) a();\nsub #(.W(4)) b();\nalways @(posedge clk) q <= #1 d;", (), "NOT_RUN"),
    # The bench drives itself and one of its other modules reports, or it checks at time 0.
    ("module t(input dbg); check u();\nendmodule\nmodule check; initial begin #20 $finish; end", (), "INCONCLUSIVE"),
    ("module t(input dbg); logic c = 0; always #(5) c = ~c;", (), "INCONCLUSIVE"),
    ("module t(input dbg); initial begin : main #(5) c = 1; end", (), "INCONCLUSIVE"),
    ("module t(input dbg); initial $display(\"mismatch\");", (), "INCONCLUSIVE"),
    ("module t(input dbg); always @(n) begin n <= #5 n + 1; $fdisplay(1, \"mismatch\"); end", (), "INCONCLUSIVE"),
    ("module t(input dbg);\nimport \"DPI-C\" context function int c_test();\ninitial void'(c_test());", (), "INCONCLUSIVE"),
    ("module t; // input\n", (), "INCONCLUSIVE"),
    ("module t(input a);", ("--runtime-args", "-do drive.do"), "INCONCLUSIVE"),
    ("module t(input a);", ("--source", "main.cpp"), "INCONCLUSIVE"),
])
def test_silent_run_of_an_undriven_design_did_not_run(tmp_project, module, flags, expected):
    write_files(tmp_project, {"t.sv": module + "\nendmodule\n", "main.cpp": "int main() {}\n"})
    path, _ = begin_run(tmp_project, *flags, top="t", sources=["t.sv"])
    assert finish_run(path, tmp_project, 0, "--phase", "run", output="")["verdict"] == expected


ICARUS = "iverilog|tb|||0|||-s tb"


@pytest.mark.parametrize("header,files,options", [
    ("`ifdef VENDOR_X\n`include \"none.svh\"\n`endif", {}, ICARUS),
    ("`ifndef VENDOR_X\n`else\n  `include \"none.svh\"\n`endif", {}, ICARUS),
    ("`ifdef VENDOR_X\n`elsif VENDOR_Y\n`include \"none.svh\"\n`endif", {}, ICARUS),
    ("`ifndef VENDOR_X\n`elsif LOCAL\n`include \"none.svh\"\n`endif\n`define LOCAL", {}, ICARUS),
    ("`ifdef VENDOR_X\n`ifdef LOCAL\n`include \"none.svh\"\n`endif\n`endif\n`define LOCAL", {}, ICARUS),
    ("`ifdef VERILATOR\n`include \"none.svh\"\n`endif", {}, ICARUS),
    ("// `include \"none.svh\"\n/*\n`include \"none.svh\"\n*/", {}, None),
    ("`ifdef VENDOR_X // `define VENDOR_X\n`include \"none.svh\"\n`endif", {}, ICARUS),
])
def test_include_in_an_inactive_branch_may_be_missing(tmp_project, header, files, options):
    write_files(tmp_project, {**TWO_BLOCKS, "sim/tb.sv": header + "\n" + TWO_BLOCKS["sim/tb.sv"], **files})
    flags = ("--options", options, "--context", options) if options else ()
    _, record = begin_run(tmp_project, *flags)
    assert record["not_exercised"] == ["rtl/spare.sv"]


VENDOR = "`ifdef VENDOR_X\n`include \"none.svh\"\n`endif\n"


@pytest.mark.parametrize("files,options", [
    ({}, None),  # the caller does not know its options
    ({}, "cocotb Makefile SIM=icarus"),
    ({}, "iverilog|tb|VENDOR_X||0|||-s tb"), ({}, "iverilog|tb|VENDOR_X=1||0|||-s tb"),
    ({}, "iverilog|tb|||0||-DVENDOR_X|-s tb"), ({}, "iverilog|tb|||0||-D 'VENDOR_X=1'|-s tb"),
    ({}, "xrun|tb|||0||+define+A+VENDOR_X"), ({}, "iverilog|tb|||0||-c more.f|-s tb"),
    ({}, "iverilog|tb|||0||-cmore.f|-s tb"), ({}, "iverilog|tb|||0||$EXTRA|-s tb"),
    ({}, "iverilog|tb|||0||more.sv|-s tb"),
    ({"rtl/spare.sv": "`define VENDOR_X\nmodule spare; endmodule\n"}, ICARUS),
    ({"rtl/defs.svh": "`define VENDOR_X\n"}, ICARUS),
    ({"sim/body.inc": "`define VENDOR_X\n", "rtl/used.sv": "module used; `include \"body.inc\"\nendmodule\n"}, ICARUS),
    ({"sim/body.inc": "`include \"deep.inc\"\n", "sim/deep.inc": "`define VENDOR_X\n",
      "rtl/used.sv": "`include \"body.inc\"\nmodule used; endmodule\n"}, ICARUS),
    ({"rtl/used.sv": "`include `BODY\nmodule used; endmodule\n"}, ICARUS),
    ({"sim/config.h": "`define VENDOR_X\n", "rtl/used.sv": '`include "config.h"\nmodule used; endmodule\n'}, ICARUS),
    ({}, "iverilog|tb|||0||-Ivendor|-s tb"), ({}, "xrun|tb|||0||+incdir+vendor"),
    ({"rtl/used.sv": "`define SET(n) `define n 1\nmodule used; endmodule\n"}, ICARUS),
    ({"rtl/used.sv": "module used;\n//pragma protect begin\nx#$\nendmodule\n"}, ICARUS),
    ({"list.f": "+define+VENDOR_X=1\n"}, ICARUS), ({"list.f": "-y cells\n", "cells/a.v": ""}, ICARUS),
    ({"list.f": "+define+$RAT_TEST_MACRO\n"}, ICARUS),
    ({"sim/tb.sv": "`ifndef VENDOR_X\n`include \"none.svh\"\n`endif\nmodule tb; endmodule\n"}, ICARUS),
    ({"sim/tb.sv": "`ifdef VENDOR_X\n`else\n`include \"none.svh\"\n`endif\nmodule tb; endmodule\n"}, ICARUS),
    ({"sim/tb.sv": "`ifdef VENDOR_X\n`endif\n`include \"none.svh\"\nmodule tb; endmodule\n"}, ICARUS),
    ({"sim/tb.sv": "`ifdef (VENDOR_X)\n`include \"none.svh\"\n`endif\nmodule tb; endmodule\n"}, ICARUS),
    ({"sim/tb.sv": "`endif\n" + VENDOR + "module tb; endmodule\n"}, ICARUS),
    ({"sim/tb.sv": VENDOR.replace("VENDOR_X", "VERILATOR") + "module tb; endmodule\n"}, "verilator|tb|||0||"),
    ({"sim/tb.sv": VENDOR.replace("VENDOR_X", "TRACE_EN") + "module tb; endmodule\n"}, "iverilog|tb|||1|||-s tb"),
    ({"sim/tb.sv": VENDOR.replace("VENDOR_X", "XCELIUM") + "module tb; endmodule\n"}, "xrun|tb|||0||"),
])
def test_missing_include_that_may_be_read_is_an_error(tmp_project, files, options):
    write_files(tmp_project, {**TWO_BLOCKS, "sim/tb.sv": VENDOR + TWO_BLOCKS["sim/tb.sv"], **files})
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "begin", "--root",
                             str(tmp_project), "--outdir", str(tmp_project / "out"), "--tool", "iverilog", "--top", "tb",
                             "--include-dir", "sim", *(arg for path in TWO_BLOCKS for arg in ("--source", path)),
                             *(("--options", options) if options else ()),
                             *(("--filelist", "list.f") if "list.f" in files else ())], capture_output=True, text=True)
    assert result.returncode == 2 and "unresolved include 'none.svh'" in result.stderr
    assert "+incdir+" in result.stderr and "verification.include_dirs" in result.stderr


def test_filelist_inputs_accept_an_inactive_include_with_known_options(tmp_project):
    write_files(tmp_project, {**TWO_BLOCKS, "sim/tb.sv": VENDOR + TWO_BLOCKS["sim/tb.sv"], "list.f": "sim/tb.sv\n"})
    command = [sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "inputs", "--root", str(tmp_project),
               "--filelist", "list.f"]
    assert subprocess.run(command, capture_output=True).returncode == 2
    known = subprocess.run([*command, "--options", ICARUS], capture_output=True, text=True)
    assert known.returncode == 0 and "sim/tb.sv" in known.stdout, known.stderr


TWO_HEADERS = {"rtl/dut.sv": '`include "defs.svh"\nmodule dut; endmodule\n', "rtl/defs.svh": "`define W 1\n",
               "inc/defs.svh": "`define W 2\n", "sim/tb.sv": "module tb; dut u_dut (); endmodule\n",
               "top.f": "+incdir+inc\nrtl/dut.sv\nsim/tb.sv\n"}


def two_headers(root, tool="iverilog", arguments="", code=0, **files):
    """A finished run over TWO_HEADERS; run_sim.sh passes these flags."""
    write_files(root, {**TWO_HEADERS, **files})
    context = f"{tool}|tb|||0||{arguments}" + {"iverilog": "|-s tb", "vcs": "|-top tb"}.get(tool, "")
    write_files(root, {"out/tb": ""})  # the compiled simulation
    path, _ = begin_run(root, "--tool", tool, "--filelist", "top.f", "--context", context, "--options", context,
                        "--artifact", str(root / "out/tb"), sources=("sim/tb.sv",))
    return finish_run(path, root, code)


def edited(root, *names):
    track = root / ".rat/state/rtl-modified-files.txt"
    track.write_text("".join(name + "\n" for name in names))
    return stop(root)


@pytest.mark.parametrize("tool", ["iverilog", "verilator"])
def test_a_header_that_the_simulator_did_not_read_stays_unverified(tmp_project, tool):
    record = two_headers(tmp_project, tool)
    assert record["shadowed"] == {"rtl/defs.svh": "inc/defs.svh"} and len(record["header_conflicts"]) == 1
    blocked = edited(tmp_project, "rtl/dut.sv", "rtl/defs.svh", "inc/defs.svh")
    assert "1 RTL file needs passing functional verification: rtl/defs.svh." in blocked["reason"]
    assert "The passing run of tb finds inc/defs.svh instead of rtl/defs.svh. " in blocked["reason"]
    assert edited(tmp_project, "rtl/dut.sv", "inc/defs.svh") == {"continue": True}


def test_the_output_directory_is_searched_first_by_icarus_only(tmp_project):
    bench = {"out/defs.svh": "`define W 3\n"}
    assert two_headers(tmp_project, "iverilog", **bench)["shadowed"] == {
        "inc/defs.svh": "out/defs.svh", "rtl/defs.svh": "out/defs.svh"}
    record = two_headers(tmp_project, "verilator", **bench)
    assert record["shadowed"] == {"rtl/defs.svh": "inc/defs.svh"}  # out/ is no input of this run
    assert not any("/out/" in name for name in record["sources"])
    assert ("out/defs.svh for Icarus; inc/defs.svh for Verilator; rtl/defs.svh for slang, sv2v, Yosys and svlens"
            in record["header_conflicts"][0])


@pytest.mark.parametrize("tool,arguments", [("vcs", ""), ("iverilog", "-Iother"), ("iverilog", "-grelative-include"),
                                            ("verilator", "-y other")])
def test_an_unknown_search_order_claims_no_unread_header(tmp_project, tool, arguments):
    record = two_headers(tmp_project, tool, arguments)
    assert not record.get("shadowed") and record["header_conflicts"]
    assert edited(tmp_project, "rtl/defs.svh") == {"continue": True}


def test_equal_copies_and_a_macro_include_claim_no_unread_header(tmp_project):
    record = two_headers(tmp_project, **{"inc/defs.svh": TWO_HEADERS["rtl/defs.svh"]})
    assert record["shadowed"] == {} and "header_conflicts" not in record
    record = two_headers(tmp_project, **{"sim/tb.sv": "`include `FILE\n" + TWO_HEADERS["sim/tb.sv"]})
    assert record["shadowed"] == {} and "hdl_files" not in record and record["header_conflicts"]


def test_a_failure_does_not_hold_a_header_that_it_did_not_read(tmp_project):
    two_headers(tmp_project, code=1)
    assert "rtl/defs.svh" not in (blocked := edited(tmp_project, "inc/defs.svh"))["reason"]
    assert "inc/defs.svh" in blocked["reason"]


def test_a_rerun_of_the_compiled_simulation_keeps_the_unread_headers(tmp_project):
    first = two_headers(tmp_project)
    path, _ = begin_run(tmp_project, "--run-only", "--context", first["context"])
    record = finish_run(path, tmp_project)
    assert record["shadowed"] == first["shadowed"] and record["header_conflicts"] == first["header_conflicts"]


def test_finish_names_the_conflict_beside_the_verdict(tmp_project):
    write_files(tmp_project, TWO_HEADERS)
    path, _ = begin_run(tmp_project, "--filelist", "top.f", sources=("sim/tb.sv",))
    log = tmp_project / "run.log"
    log.write_text("RAT_SIM_PASS\n")
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "finish", "--snapshot",
                             str(path), "--log", str(log), "--exit-code", "0"], capture_output=True, text=True)
    warning, verdict = result.stdout.splitlines()[-2:]
    assert warning.startswith('[run_sim] WARNING: by default, `include "defs.svh" in rtl/dut.sv is a different file')
    assert verdict.startswith("[run_sim] verdict=PASS")


def test_a_linked_header_is_known_by_the_name_in_the_include(tmp_project):
    write_files(tmp_project, {"cfg/wide.svh": "`define W 2\n"})
    (tmp_project / "inc").mkdir()
    (tmp_project / "inc/defs.svh").symlink_to("../cfg/wide.svh")
    record = two_headers(tmp_project, **{"inc/defs.svh": "`define W 2\n"})
    assert record["shadowed"] == {"rtl/defs.svh": "cfg/wide.svh"}


def test_copies_that_differ_in_a_comment_are_the_same_header(tmp_project):
    record = two_headers(tmp_project, **{"rtl/defs.svh": "// (c) team\n" + TWO_HEADERS["inc/defs.svh"]})
    assert record["shadowed"] == {} and "header_conflicts" not in record


def test_an_include_that_is_compiled_out_reads_no_header(tmp_project):
    dut = "`ifdef FPGA\n" + TWO_HEADERS["rtl/dut.sv"].replace("\n", "\n`endif\n", 1)
    record = two_headers(tmp_project, **{"rtl/dut.sv": dut})
    assert record["shadowed"] == {} and "header_conflicts" not in record
    record = two_headers(tmp_project, **{"rtl/dut.sv": "`define FPGA\n" + dut})
    assert record["shadowed"] and record["header_conflicts"]


def test_equal_wrapper_headers_do_not_hide_a_conflict_below_them(tmp_project):
    wrapper = '`include "cfg.svh"\n'
    record = two_headers(tmp_project, **{"rtl/defs.svh": wrapper, "inc/defs.svh": wrapper,
                                         "rtl/cfg.svh": "`define W 1\n", "inc/cfg.svh": "`define W 2\n"})
    assert record["shadowed"] == {"rtl/cfg.svh": "inc/cfg.svh"}
    note, = record["header_conflicts"]
    assert '`include "cfg.svh" in rtl/defs.svh is' in note


def test_a_library_directory_hides_the_unread_header_from_verilator_only(tmp_project):
    files = {"top.f": "-y lib\n" + TWO_HEADERS["top.f"], "lib/cell.v": "module cell1; endmodule\n"}
    assert two_headers(tmp_project, "iverilog", **files)["shadowed"] == {"rtl/defs.svh": "inc/defs.svh"}
    assert not two_headers(tmp_project, "verilator", **files).get("shadowed")


@pytest.mark.parametrize("tool", ["iverilog", "verilator"])
def test_without_a_filelist_the_simulator_gets_no_include_directory(tmp_project, tool):
    write_files(tmp_project, {**TWO_HEADERS, "out/defs.svh": "`define W 3\n",
                              "rat_config.json": '{"verification": {"include_dirs": ["inc"]}}'})
    context = f"{tool}|tb|||0||" + ("|-s tb" if tool == "iverilog" else "")
    _, record = begin_run(tmp_project, "--tool", tool, "--context", context, "--options", context,
                          sources=("rtl/dut.sv", "sim/tb.sv"))
    assert record["shadowed"] == {name: "out/defs.svh" for name in ("inc/defs.svh", "rtl/defs.svh")}


DOT_V = {"rtl/dut.sv": '`include "defs.v"\nmodule dut; endmodule\n', "rtl/defs.v": "`define W 1\n"}


def test_a_rerun_resolves_a_failure_that_1_1_4_recorded(tmp_project):
    two_headers(tmp_project, code=1)
    index = tmp_project / ".rat/state/verify-evidence.json"
    data = json.loads(index.read_text())
    for key in ("shadowed", "header_conflicts"):
        del data["runs"][0][key]
    index.write_text(json.dumps(data))
    two_headers(tmp_project)
    assert edited(tmp_project, "rtl/dut.sv") == {"continue": True}


@pytest.mark.parametrize("header,resolved", [("inc/defs.svh", True), ("out/defs.svh", False)])
def test_a_simulator_that_reads_another_header_does_not_resolve_a_failed_build(tmp_project, header, resolved):
    write_files(tmp_project, {**TWO_HEADERS, header: "`define W 2\n", "out/tb": ""})
    del_macro = {"rtl/defs.svh": "// one\n", "inc/defs.svh": "parameter A = 2;\n"}  # no macro: order cannot matter
    write_files(tmp_project, {**del_macro, **({} if resolved else {"out/defs.svh": "parameter A = 3;\n"})})
    for tool, flag, code, phase in (("verilator", "", 1, ("--phase", "compile")), ("iverilog", "|-s tb", 0, ())):
        context = f"{tool}|tb|||0||{flag}"
        path, _ = begin_run(tmp_project, "--tool", tool, "--filelist", "top.f", "--context", context, "--options", context,
                            *(() if code else ("--artifact", str(tmp_project / "out/tb"))), sources=("sim/tb.sv",))
        finish_run(path, tmp_project, code, *phase)
    assert (edited(tmp_project, "rtl/dut.sv") == {"continue": True}) is resolved


def test_an_unreadable_include_directory_is_skipped(tmp_project):
    write_files(tmp_project, {**TWO_HEADERS, "closed/other.svh": "", "top.f": "+incdir+closed\n" + TWO_HEADERS["top.f"]})
    (tmp_project / "closed").chmod(0o600)
    try:
        for command in (["inputs"], ["flatten"]):
            result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), *command, "--root",
                                     str(tmp_project), "--filelist", "top.f"], capture_output=True, text=True)
            assert result.returncode == 0 and "inc/defs.svh for Icarus" in result.stderr, result.stderr
    finally:
        (tmp_project / "closed").chmod(0o700)


def test_an_unread_link_and_a_header_that_nothing_includes(tmp_project):
    write_files(tmp_project, {"cfg/narrow.svh": "`define W 1\n", "rtl/dut.sv": ""})
    (tmp_project / "rtl/defs.svh").symlink_to("../cfg/narrow.svh")
    record = two_headers(tmp_project, **{"rtl/defs.svh": "`define W 1\n", "inc/other/defs.svh": "`define W 7\n"})
    assert record["shadowed"] == {"cfg/narrow.svh": "inc/defs.svh"}  # and not inc/other/defs.svh


@pytest.mark.parametrize("command", ["inputs", "begin"])
def test_an_unknown_tool_does_not_stop_on_a_copy_that_it_may_not_read(tmp_project, command):
    write_files(tmp_project, {"rtl/dut.sv": '`include "defs.inc"\nmodule dut; endmodule\n', "rtl/defs.inc": "",
                              "inc/defs.inc": '`include "vendor_only.inc"\n', "top.f": "+incdir+inc\nrtl/dut.sv\n"})
    more = {"inputs": [], "begin": ["--outdir", str(tmp_project / "out"), "--tool", "make", "--top", ""]}[command]
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), command, "--root",
                             str(tmp_project), "--filelist", "top.f", *more], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_an_old_header_in_the_output_directory_does_not_stop_verilator(tmp_project):
    dut = '`include "defs.svh"\n`ifdef FPGA\n`include "vendor.svh"\n`endif\nmodule dut; endmodule\n'
    record = two_headers(tmp_project, "verilator", **{"rtl/dut.sv": dut, "out/defs.svh": "`define FPGA\n"})
    assert record["verdict"] == "PASS"


def test_equal_generated_headers_in_two_output_directories_are_one_case(tmp_project):
    generated = "`define W 5\n"
    two_headers(tmp_project, code=1, **{"out/defs.svh": generated})
    write_files(tmp_project, {"other/tb": "", "other/defs.svh": generated})
    context = "iverilog|tb|||0|||-s tb"
    path, _ = begin_run(tmp_project, "--outdir", str(tmp_project / "other"), "--filelist", "top.f", "--context", context,
                        "--options", context, "--artifact", str(tmp_project / "other/tb"), sources=("sim/tb.sv",))
    finish_run(path, tmp_project)
    assert edited(tmp_project, "rtl/dut.sv") == {"continue": True}


def test_a_pass_without_a_source_of_equal_text_does_not_resolve_a_failed_build(tmp_project):
    unit = "module `UNIT; endmodule\n"
    write_files(tmp_project, {"rtl/a/unit.sv": unit, "rtl/b/unit.sv": unit, "rtl/cfg.sv": "`define UNIT one\n",
                              "rtl/cfg2.sv": "`define UNIT 2bad\n", "sim/tb.sv": "module tb; endmodule\n"})
    context = ("--context", "iverilog|tb|||0|||-s tb")
    names = ("rtl/cfg.sv", "rtl/a/unit.sv", "rtl/cfg2.sv", "rtl/b/unit.sv", "sim/tb.sv")
    path, _ = begin_run(tmp_project, *context, sources=names)
    assert finish_run(path, tmp_project, 1, "--phase", "compile")["failed_before_simulation"]
    path, _ = begin_run(tmp_project, *context, sources=[name for name in names if "/b/" not in name])
    finish_run(path, tmp_project)
    assert "Rerun the unresolved failing case(s): tb." in edited(tmp_project, "rtl/cfg2.sv")["reason"]


UNREAD = {
    "behind an unread header": ("iverilog", "inc/deep.v", {
        "rtl/dut.sv": '`include "defs.v"\nmodule dut; endmodule\n', "rtl/defs.v": "", "out/defs.v": "`define W 2\n",
        "inc/defs.v": '`include "deep.v"\n', "inc/deep.v": ""}),
    "compiled out": ("iverilog", "out/fpga.svh", {
        "rtl/dut.sv": '`ifdef FPGA\n`include "fpga.svh"\n`endif\nmodule dut; endmodule\n', "out/fpga.svh": "",
        "inc/fpga.svh": "`define W 4\n"}),
    "beside a macro include": ("iverilog", "inc/defs.v", {
        "rtl/dut.sv": '`include "defs.v"\nmodule dut; endmodule\n', "rtl/defs.v": "", "out/defs.v": "`define W 2\n",
        "inc/defs.v": "`define W 3\n", "sim/tb.sv": "`include `FILE\nmodule tb; endmodule\n"}),
    "a module that verilator may load": ("verilator", "out/defs.svh", {
        "out/defs.svh": "`define W 3\n", "inc/fifo.sv": "module fifo; endmodule\n",
        "sim/tb.sv": "module tb; wire fifo; dut u_dut (); endmodule\n"}),
}


@pytest.mark.parametrize("tool,name,files", UNREAD.values(), ids=UNREAD.keys())
def test_a_header_that_is_no_input_of_the_run_stays_unverified(tmp_project, tool, name, files):
    two_headers(tmp_project, tool, **files)
    assert name in edited(tmp_project, name)["reason"]


def test_a_missing_include_in_a_copy_does_not_stop_the_run(tmp_project):
    record = two_headers(tmp_project, **{"out/defs.svh": '`ifdef A\n`else\n`include "missing.svh"\n`endif\n'})
    assert record["verdict"] == "PASS"


def test_a_header_name_that_the_locale_cannot_print_does_not_end_a_passing_run(tmp_project):
    name = "\ud5e4\ub354.svh"
    files = {**TWO_HEADERS, "rtl/dut.sv": f'`include "{name}"\nmodule dut; endmodule\n', f"rtl/{name}": "`define W 1\n",
             f"inc/{name}": "`define W 2\n"}
    for file, text in files.items():
        (tmp_project / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_project / file).write_text(text, encoding="utf-8")
    path, _ = begin_run(tmp_project, "--filelist", "top.f", sources=("sim/tb.sv",))
    log = tmp_project / "run.log"
    log.write_text("RAT_SIM_PASS\n")
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "finish", "--snapshot",
                             str(path), "--log", str(log), "--exit-code", "0"], capture_output=True, text=True,
                            env={**os.environ, "PYTHONIOENCODING": "latin-1"})
    assert result.returncode == 0 and "WARNING" in result.stdout and "verdict=PASS" in result.stdout, result.stderr


def test_one_header_under_two_spellings_was_read(tmp_project):
    write_files(tmp_project, {"inc/defs.svh": ""})
    if not (tmp_project / "INC/defs.svh").exists():
        pytest.skip("the file system distinguishes case")
    dut = '`include "../INC/defs.svh"\n' + TWO_HEADERS["rtl/dut.sv"]
    record = two_headers(tmp_project, **{"rtl/dut.sv": dut, "out/defs.svh": "`define W 3\n"})
    assert record["shadowed"] == {"rtl/defs.svh": "out/defs.svh"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_flatten_leaves_an_unreadable_source_to_the_tool(tmp_project):
    write_files(tmp_project, TWO_HEADERS)
    (tmp_project / "rtl/dut.sv").chmod(0)
    result = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "flatten", "--root",
                             str(tmp_project), "--filelist", "top.f"], capture_output=True, text=True)
    (tmp_project / "rtl/dut.sv").chmod(0o644)
    assert result.returncode == 0 and "rtl/dut.sv" in result.stdout, result.stderr


def test_the_gate_shows_the_command_that_repeats_a_run(simulation):
    root, source, run = simulation
    awkward = ["--trace", "--define", "LABEL=a", "--sim-args", "+note='a b' +path=\"x\\y\" +cost=\\$5"]
    assert run(*awkward, SIM_OUTPUT="FAIL: dut").returncode != 0
    index = root / ".rat/state/verify-evidence.json"
    failed, = json.loads(index.read_text())["runs"]
    (root / ".rat/state/rtl-modified-files.txt").write_text("rtl/dut.sv\n")
    reason = stop(root)["reason"]
    assert f"To repeat an earlier run from the project root: `{failed['command']}`. " in reason
    fake = {**os.environ, "PATH": str(root / "fake-bin") + os.pathsep + os.environ["PATH"]}
    for shell in filter(shutil.which, ("/bin/bash", "zsh")):
        again = subprocess.run([shell, "-c", failed["command"]], cwd=root, env=fake, capture_output=True, text=True)
        assert again.returncode == 0, again.stdout + again.stderr
        passed = json.loads(index.read_text())["runs"][-1]
        assert passed["command"] == failed["command"] and passed["runtime_args"] == failed["runtime_args"]
    assert stop(root) == {"continue": True}  # the command was the same case, so its PASS resolves the failure
    source.write_text("module dut; wire changed; endmodule\n")
    (root / ".rat/state/rtl-modified-files.txt").write_text("rtl/dut.sv\n")
    assert f"`{failed['command']}`" in stop(root)["reason"]  # an edit makes every record stale


@pytest.mark.parametrize("shell", ["bash", "/bin/bash"])
@pytest.mark.parametrize("mode", ["block", "notify"])
def test_a_non_ascii_argument_is_shown_and_keeps_the_decision(simulation, shell, mode):
    """bash 3.2 quotes single bytes of a character, which Python cannot print."""
    root, _, _ = simulation
    if not shutil.which(shell):
        pytest.skip(f"no {shell}")
    (root / "rat_config.json").write_text(json.dumps({"verification": {"stop_gate": mode}}))
    env = {**os.environ, "PATH": str(root / "fake-bin") + os.pathsep + os.environ["PATH"], "LC_ALL": "en_US.UTF-8"}
    arguments = ["--sim", "iverilog", "--top", "tb", "--sim-args", "+n=\ud55c\uae00 +bad", "rtl/dut.sv"]
    script = str(REPO_ROOT / "scripts/run_sim.sh")
    subprocess.run([shell, script, *arguments], cwd=root, env={**env, "SIM_OUTPUT": "FAIL: dut"}, capture_output=True)
    record, = json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"]
    assert record["verdict"] == "FAIL" and shlex.split(record["command"]) == [script, *arguments]
    (root / ".rat/state/rtl-modified-files.txt").write_text("rtl/dut.sv\n")
    answer = stop(root)
    if mode == "notify":
        assert answer == {"systemMessage": "Info> Functional verification is pending for 1 RTL file(s) "
                                           "(verification.stop_gate=notify)."}
    else:
        assert f"`{record['command']}`" in answer["reason"]


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
@pytest.mark.parametrize("field", ["command", "runtime_args", "top"])
def test_text_of_a_record_never_stops_the_gate(simulation, field, encoding):
    """Also for a record written by an earlier version, and for a locale without the character."""
    root, _, run = simulation
    assert run(SIM_OUTPUT="FAIL: dut").returncode != 0
    index = root / ".rat/state/verify-evidence.json"
    data = json.loads(index.read_text())
    data["runs"][0][field] = "run $'+n=\udced\\225\\234' \ud55c"
    index.write_text(json.dumps(data))
    (root / ".rat/state/rtl-modified-files.txt").write_text("rtl/dut.sv\n")
    answer = run_hook(REPO_ROOT / "hooks/rtl-verify-stop-gate.sh", {"cwd": str(root)}, env={"PYTHONIOENCODING": encoding})
    assert answer["decision"] == "block" and "needs passing functional verification: rtl/dut.sv" in answer["reason"]
    if field == "command":
        assert f"<the command of run {data['runs'][0]['run_id']} in " in answer["reason"]


@pytest.mark.parametrize("option,variable,shown", [
    ((), "iverilog", "--sim iverilog"), (("--sim", "auto"), "", "--sim iverilog"), (("--sim", "icarus"), "", None)])
def test_the_command_names_the_simulator_that_ran(simulation, option, variable, shown):
    root, source, _ = simulation
    env = {**os.environ, "PATH": str(root / "fake-bin") + os.pathsep + os.environ["PATH"], "SIM": variable}
    result = subprocess.run(["bash", str(REPO_ROOT / "scripts/run_sim.sh"), *option, "--top", "tb", "rtl/dut.sv"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    record, = json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"]
    command = " ".join([str(REPO_ROOT / "scripts/run_sim.sh"), *option, "--top tb rtl/dut.sv", *([shown] if shown else [])])
    assert record["command"] == command


def test_a_run_only_command_cannot_build_an_edited_source(simulation):
    root, _, run = simulation
    assert run().returncode == 0 and run("--run-only").returncode == 0
    first, second = json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"]
    assert "command" in first and "command" not in second


def test_commands_are_ordered_and_bounded(tmp_path):
    index = tmp_path / "verify-evidence.json"

    def shown(*runs, remaining=("a", "b"), unresolved=()):
        records = [{"run_id": str(number), "root": str(tmp_path), "sources": dict.fromkeys(files, ""), "verdict": verdict,
                    "command": command, **more} for number, (command, files, verdict, more) in enumerate(runs)]
        index.write_text(json.dumps({"runs": records}))
        return evidence.rerun_commands(set(remaining), index, [(records[number], None) for number in unresolved])

    old, new = ("old", "a", "PASS", {}), ("new", "ab", "PASS", {})
    assert shown(old, new) == ["new"]
    assert shown(new, old) == ["old", "new"]
    assert shown(("bad", "a", "FAIL", {}), new) == ["bad", "new"]
    assert shown(("bad", "a", "FAIL", {}), ("worse", "a", "FAIL", {}), new, unresolved=[0]) == ["bad", "new"]
    assert shown(("bad", "a", "FAIL", {}), ("bad", "a", "PASS", {}), new) == ["new"]  # the last run of a command counts
    assert shown(*((name, "a", "FAIL", {}) for name in "wxyz"), unresolved=range(4)) == ["z", "y", "x"]
    for other in (("no", "a", "NOT_RUN", {}), ("no", "a", "COMPILED", {"compile_only": True}), (["no"], "a", "PASS", {}),
                  (None, "a", "PASS", {}), ("no", "c", "PASS", {}), ("no", "a", "PASS", {"not_exercised": ["x"], "root": 3})):
        assert shown(old, other) == ["old"]
    long = "x" * 1001
    assert shown((long, "a", "PASS", {}), ("short", "b", "PASS", {})) == ["short", f"<the command of run 0 in {index}>"]
    for hidden in ("\udced", "a\nb"):
        assert shown((hidden, "a", "PASS", {})) == [f"<the command of run 0 in {index}>"]
    assert evidence.rerun_commands({"a"}, tmp_path / "absent.json", []) == []


@pytest.mark.parametrize("argument,printed", [
    ("sim/run.sh", True), ("./a/b", True), ("../x", True), ("--dir=out/x", True), ("{root}/sim", True), ("--ws={root}/sim", True),
    ("{plugin}/scripts/run_regression.sh", True), ("/proj/ws", False), ("--ws=/proj/ws", False), ("-I/proj/ws", False),
    ("host:/proj/ws", False), ("cd /proj/ws && make", False), ("~/ws", False), ("{root}/../ws", False), ("{root}x/ws", False),
    ("a:{root}/x:/proj/ws", False), ("\"/proj/a b\"", False)])
def test_a_verify_run_shows_no_directory_of_a_host(tmp_path, argument, printed):
    argument = argument.format(root=tmp_path, plugin=REPO_ROOT)
    argv = ["./run.sh", "host", argument]
    record = {"run_id": "7", "root": str(tmp_path), "sources": {"a": ""}, "verdict": "FAIL", "origin": "verify-run", "argv": argv,
              "command": shlex.join(["python3", "/cache/eda_runner.py", "verify-run", "--root", ".", "--", *argv])}
    index = tmp_path / "verify-evidence.json"
    index.write_text(json.dumps({"runs": [record]}))
    assert evidence.rerun_commands({"a"}, index, []) == [record["command"] if printed else f"<the command of run 7 in {index}>"]
    assert evidence.failed_case_labels([(record, None)]) == (" ".join(argv) if printed else "verify-run 7 (run.sh)")


def test_the_command_is_no_part_of_the_case(tmp_project):
    write_files(tmp_project, SYSTEM)
    run_sim_record(tmp_project, "iverilog", "tb_sys", SYSTEM_RUN, code=1)
    run_sim_record(tmp_project, "iverilog", "tb_sys", SYSTEM_RUN)
    index = tmp_project / ".rat/state/verify-evidence.json"
    data = json.loads(index.read_text())
    data["runs"][0]["command"], data["runs"][1]["command"] = "one", "two"
    index.write_text(json.dumps(data))
    assert gate(tmp_project, "rtl/cnt.sv") == "open"
