"""The bug fix flow shows its test failing on unmodified RTL, then passing on the fix."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from tests.conftest import HOOKS_DIR, REPO_ROOT, SKILLS_DIR, run_hook

POLICY = REPO_ROOT / "plugin_docs/agent-lib/policies/rtl-p4s-bugfix-policy.md"
AGENT = REPO_ROOT / "agents/p4s-bugfix-orchestrator.md"
FIX_SKILL = SKILLS_DIR / "rtl-p4s-bugfix/SKILL.md"
REPRO = SKILLS_DIR / "rtl-bug-repro"
EXAMPLE = REPRO / "examples/bug-042-cabac-bypass"
FLOW = (POLICY, AGENT, FIX_SKILL, REPRO / "SKILL.md")


def offset(text: str, pattern: str) -> int:
    match = re.search(pattern, text)
    assert match, pattern
    return match.start()


def documented_command(path: Path, start: str, **values) -> list[str]:
    """The command line a prompt gives for a script, with its placeholders filled in."""
    line = re.search(re.escape(start) + r"[^\n`\"]*", path.read_text())
    assert line, start
    command = line[0]
    for name, value in values.items():
        command = command.replace("{" + name + "}", value)
    assert "{" not in command, command
    return command.split()


@pytest.mark.parametrize("path", [POLICY, AGENT], ids=["policy", "agent"])
def test_pre_fix_run_comes_before_the_fix(path):
    text = path.read_text()
    steps = text[text.index("# RTL Bug Fix Policy"):]
    fail, fix, rerun = (offset(steps, rf"(?m)^\d\. \*\*{name}") for name in ("Fail", "Fix", "Pass"))
    assert fail < fix < rerun
    assert "unmodified RTL" in steps[fail:fix] and "not reproduced" in steps[fail:fix]
    assert re.search(r"CDC or formal", steps[fail:fix])


def test_orchestrator_simulates_before_it_delegates_the_fix():
    workflow = AGENT.read_text().split("<!-- RAT_POLICIES_BEGIN")[0]
    pattern = r'Task\(subagent_type="rtl-agent-team:%s"'
    for section in (workflow, workflow[workflow.index("## Parallel UNIT_FIX Pattern"):]):
        bench, run, fix = (offset(section, pattern % name) for name in ("testbench-dev", "eda-runner", "rtl-coder"))
        assert bench < run < fix
        assert re.search(pattern % "eda-runner", section[fix:])
    result = workflow[offset(workflow, pattern % "eda-runner"):offset(workflow, pattern % "rtl-coder")]
    assert re.search(r'PASS → report "not reproduced" and stop; do not change RTL', result)


def test_phase_policies_describe_the_same_order():
    stale = [path.name for folder in ("plugin_docs/agent-lib/policies", "agents")
             for path in (REPO_ROOT / folder).glob("*.md") if re.search(r"analyze ?→ ?fix", path.read_text())]
    assert not stale


@pytest.mark.parametrize("path", FLOW, ids=lambda path: path.parent.name + "/" + path.name)
def test_flow_names_only_things_a_user_project_has(path):
    text = path.read_text()
    assert not re.search(r"verify-done|verification-done", text, re.I)
    assert not re.search(r"dut\.sys_|sys_clk/sys_rst_n|sys_clk, sys_rst_n", text)
    for name in re.findall(r"rtl-agent-team:([a-z0-9-]+)", text):
        assert (REPO_ROOT / "agents" / f"{name}.md").is_file() or (SKILLS_DIR / name / "SKILL.md").is_file(), name
    for name in re.findall(r"(?<![\w/-])(rtl-(?:p\d|bug)[a-z0-9-]*)(?!\S*\.md)", text):
        assert (SKILLS_DIR / name / "SKILL.md").is_file(), name
    for name in re.findall(r"\{plugin_root\}/([\w./-]*\w)", text):
        assert name.startswith("domain-packages") or (REPO_ROOT / name).exists(), name
    assert not re.search(r"verilator --lint-only -Wall|exit code 0", text)


@pytest.fixture
def starter(tmp_path):
    """A fresh starter project, and simulator stand-ins that see exactly the sources they are given."""
    subprocess.run(["bash", str(SKILLS_DIR / "rat-init-project/scripts/install_project_templates.sh"), str(tmp_path)],
                   check=True, capture_output=True)
    (tmp_path / ".rat/state").mkdir(parents=True, exist_ok=True)
    tools = tmp_path / "fake-bin"
    tools.mkdir()
    (tools / "iverilog").write_text(
        '#!/bin/sh\nsources=\nwhile [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift ;; *.sv) sources="$sources $1" ;; esac\n'
        'shift; done\ncat $sources > "$out"\n')
    (tools / "vvp").write_text(
        '#!/bin/sh\ngrep -q "module tb_top_module" "$1" || exit 9\n'
        'if grep -q "o_index + 2" "$1"; then echo "FATAL: address 1 mismatch"; exit 1; fi\necho RAT_SIM_PASS\n')
    (tools / "verilator").write_text(
        '#!/bin/sh\ncase "$*" in *project_pkg.sv*module_a_top.sv*) exit 0 ;; esac\n'
        'echo "%Error: project_pkg not found"; exit 1\n')
    for tool in tools.iterdir():
        tool.chmod(0o755)
    env = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}

    def run(command):
        return subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)

    return tmp_path, run


def track_edit(root, path, text):
    """Write a file between the edit tracker's Pre and Post events."""
    for event in ("PreToolUse", "PostToolUse"):
        if event == "PostToolUse":
            path.write_text(text)
        run_hook(HOOKS_DIR / "rtl-edit-tracker.sh", {
            "hook_event_name": event, "tool_name": "Edit", "tool_use_id": "edit", "session_id": "s",
            "cwd": str(root), "tool_input": {"file_path": str(path)}})


def test_documented_commands_replay_fail_fix_block_pass_continue(starter):
    root, run = starter
    rtl = root / "rtl/module_a/module_a_write_index.sv"
    good = rtl.read_text()
    buggy = good.replace("o_index + 1'b1", "o_index + 2'd2")
    assert buggy != good
    rtl.write_text(buggy)
    bench = documented_command(AGENT, "scripts/run_sim.sh", tb_top="tb_top_module", module="top",
                               filelist="rtl/filelist_top.f", tb_file="sim/top/tb_top_module.sv")
    stop = HOOKS_DIR / "rtl-verify-stop-gate.sh"

    def last_verdict():
        return json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"][-1]["verdict"]

    before = run(bench)
    assert before.returncode != 0 and "address 1 mismatch" in before.stdout, before.stdout + before.stderr
    assert last_verdict() == "FAIL"
    assert run_hook(stop, {"cwd": str(root)}) == {"continue": True}  # the pre-fix run leaves nothing to verify

    track_edit(root, rtl, good)
    lint = run(documented_command(AGENT, "lint/scripts/run_lint.sh", top="module_a_top",
                                  filelist="rtl/filelist_module_a.f"))
    assert lint.returncode == 0, lint.stdout + lint.stderr
    blocked = run_hook(stop, {"cwd": str(root)})
    assert blocked.get("decision") == "block" and "module_a_write_index.sv" in blocked["reason"]

    after = run(bench)
    assert after.returncode == 0, after.stdout + after.stderr
    assert last_verdict() == "PASS"
    assert run_hook(stop, {"cwd": str(root)}) == {"continue": True}


def test_not_reproduced_closes_the_completion_loop_without_a_fix(starter):
    root, run = starter
    gate = HOOKS_DIR / "rtl-skill-completion-gate.sh"
    run_hook(HOOKS_DIR / "rtl-skill-activation.sh", {
        "hook_event_name": "PostToolUse", "tool_name": "Skill", "session_id": "s", "cwd": str(root),
        "tool_input": {"skill": "rtl-agent-team:rtl-p4s-bugfix"}})
    before = run(documented_command(AGENT, "scripts/run_sim.sh", tb_top="tb_top_module", module="top",
                                    filelist="rtl/filelist_top.f", tb_file="sim/top/tb_top_module.sv"))
    assert before.returncode == 0, before.stdout + before.stderr
    assert run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(root)}) == {"continue": True}
    # The gate cannot tell this result from an unfixed bug, so the skill has to say how to close it.
    blocked = run_hook(gate, {"cwd": str(root)})
    assert blocked.get("decision") == "block" and "fix-applied" in blocked["reason"]

    text = FIX_SKILL.read_text()
    assert "## Not reproduced" in text
    closing, otherwise = text.split("## Not reproduced")[1].split("</Delegation>")[0].split("In every other case")
    path, = re.findall(r"`(\.rat/state/[\w.-]+)`", closing)
    state = json.loads((root / path).read_text())
    assert "set `all_complete` to true" in closing
    assert f"its `skill` is `{state['skill']}`" in closing  # a parent pipeline's loop is not this skill's to close
    assert re.findall(r"`(\w+-\w+)`", otherwise) == state["pending"].split("|")
    (root / path).write_text(json.dumps({**state, "all_complete": True}))
    assert run_hook(gate, {"cwd": str(root)}) == {"continue": True}


def test_repro_skill_explains_the_stop_gate_on_its_failing_bench(starter):
    root, run = starter
    bench = root / "sim/bugs/BUG-1/repro_tb.sv"
    bench.parent.mkdir(parents=True)
    track_edit(root, bench, "module repro_tb; endmodule\n")  # the stand-in simulator fails it
    result = run(documented_command(REPRO / "SKILL.md", "scripts/run_sim.sh", bug_id="BUG-1", module="module_a"))
    assert result.returncode != 0
    stop = run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(root)})
    assert stop.get("decision") == "block" and "sim/bugs/BUG-1/repro_tb.sv" in stop["reason"]
    advice = re.search(r"[^\n]*Stop gate[^\n]*", (REPRO / "SKILL.md").read_text())
    assert advice and "rtl-p4s-bugfix" in advice[0]
    assert "do not edit the bench or the RTL" in advice[0]


CABAC = """module cabac_encoder (
  input  logic sys_clk, sys_rst_n, i_bin_valid, i_bin, i_bypass_en,
  output logic o_bit_valid, o_bin_val
);
  logic bypass_ctx;
  always_ff @(posedge sys_clk or negedge sys_rst_n)
    if (!sys_rst_n) begin
      bypass_ctx <= 1'b0; o_bit_valid <= 1'b0; o_bin_val <= 1'b0;
    end else begin
      o_bit_valid <= i_bin_valid && i_bypass_en;
      if (i_bin_valid && !i_bypass_en) bypass_ctx <= i_bin;
      o_bin_val <= DRIVER;
    end
endmodule
"""


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_repro_example_fails_on_the_bug_and_passes_on_the_fix(tmp_path):
    dut = tmp_path / "rtl/cabac_encoder/cabac_encoder.sv"
    bug_dir = tmp_path / "sim/bugs/BUG-042"
    for folder in (dut.parent, bug_dir):
        folder.mkdir(parents=True)
    shutil.copy(EXAMPLE / "repro_tb.sv", bug_dir)
    (tmp_path / "rtl/filelist_cabac_encoder.f").write_text("rtl/cabac_encoder/cabac_encoder.sv\n")
    commands = [
        documented_command(EXAMPLE / "root_cause.md", "scripts/run_sim.sh"),
        documented_command(REPRO / "SKILL.md", "scripts/run_sim.sh", bug_id="BUG-042", module="cabac_encoder"),
    ]
    for driver, message, passed in (("bypass_ctx", "BUG REPRODUCED", False),
                                    ("i_bypass_en ? i_bin : bypass_ctx", "RAT_SIM_PASS", True)):
        dut.write_text(CABAC.replace("DRIVER", driver))
        for command in commands:
            result = subprocess.run(["bash", str(REPO_ROOT / command[0]), *command[1:]],
                                    cwd=tmp_path, capture_output=True, text=True)
            assert message in result.stdout, result.stdout + result.stderr
            assert (result.returncode == 0) is passed, result.stdout + result.stderr
            assert (bug_dir / "repro_tb.vcd").is_file()
            (bug_dir / "repro_tb.vcd").unlink()


def test_repro_scaffold_ends_failed_until_its_check_is_written():
    text = (REPRO / "templates/repro-tb-template.sv").read_text()
    assert "$finish(0)" not in text and "$finish(1)" not in text
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    assert "RAT_SIM_PASS" in text and "RAT_SIM_PASS" not in code
    assert "$finish" not in code
    assert "sim/bugs/" not in code  # the runner starts the simulator inside --outdir
