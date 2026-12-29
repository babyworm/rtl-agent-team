"""What every session pays for: injected context, agent descriptions, per-tool hook work."""

import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from tests.conftest import REPO_ROOT, session_start_context

# Claude Code saves a hook's additionalContext to a file once it passes 10,000 characters
# and gives the model a 2 KB preview, so an oversized export loses the routing table.
CONTEXT_LIMIT = 9_500
AGENT_DESCRIPTION_LIMIT = 160


def test_session_start_context_reaches_the_model_whole():
    context = session_start_context()
    size = len(context.encode("utf-8"))
    assert size <= CONTEXT_LIMIT, (
        f"SessionStart context is {size} B (ceiling {CONTEXT_LIMIT}). Claude Code replaces hook "
        "context over 10,000 characters with a 2 KB preview; shorten the export block."
    )


def test_agent_descriptions_stay_within_the_routing_budget():
    over, total = [], 0
    for path in sorted((REPO_ROOT / "agents").glob("*.md")):
        match = re.search(r"^description:\s*(.*)$", path.read_text(encoding="utf-8"), re.M)
        assert match, f"{path.stem} has no description"
        description = match.group(1).strip().strip('"')
        assert description, f"{path.stem} has an empty description"
        total += len(path.stem) + len(description)
        if len(description) > AGENT_DESCRIPTION_LIMIT:
            over.append(f"{path.stem} ({len(description)})")
    assert not over, f"agent descriptions over {AGENT_DESCRIPTION_LIMIT} characters: {over}"
    assert total <= 14_500, f"agent name+description total is {total} characters (ceiling 14500)"


@pytest.fixture
def tracker(tmp_path):
    """Run the edit tracker and return how many interpreters it started."""
    if not shutil.which("jq"):
        pytest.skip("without jq the JSON parser itself starts Python")
    project = tmp_path / "project"
    (project / ".rat/state").mkdir(parents=True)
    (project / "rtl").mkdir()
    (project / "rtl/a.sv").write_text("module a; endmodule\n")
    (project / "README.md").write_text("readme\n")
    log = tmp_path / "starts"
    python = tmp_path / "python"
    python.write_text(f'#!/bin/sh\necho start >> "{log}"\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)

    def run(event, tool, tool_input):
        log.write_text("")
        payload = {"session_id": "s", "cwd": str(project), "hook_event_name": event, "tool_name": tool,
                   "tool_use_id": "t1", "tool_input": tool_input}
        result = subprocess.run(["sh", str(REPO_ROOT / "hooks/rtl-edit-tracker.sh")], input=json.dumps(payload),
                                text=True, capture_output=True, timeout=30, cwd=project,
                                env={**os.environ, "RAT_PYTHON": str(python), "CLAUDE_PROJECT_DIR": str(project)})
        assert result.returncode == 0, result.stderr
        json.loads(result.stdout)
        return len(log.read_text().split())

    run.project = project
    return run


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse"])
def test_non_hdl_edit_starts_no_interpreter(tracker, event):
    assert tracker(event, "Edit", {"file_path": str(tracker.project / "README.md")}) == 0


def test_bash_call_starts_one_interpreter_per_event(tracker):
    assert tracker("PreToolUse", "Bash", {"command": "ls"}) == 1
    assert tracker("PostToolUse", "Bash", {"command": "ls"}) == 1


def test_edit_through_a_non_hdl_symlink_is_still_measured(tracker):
    # The name says .txt, but the edit lands in an HDL file.
    link = tracker.project / "alias.txt"
    link.symlink_to(tracker.project / "rtl/a.sv")
    tracker("PreToolUse", "Edit", {"file_path": str(link)})
    (tracker.project / "rtl/a.sv").write_text("module a; wire b; endmodule\n")
    tracker("PostToolUse", "Edit", {"file_path": str(link)})
    assert "rtl/a.sv" in (tracker.project / ".rat/state/rtl-modified-files.txt").read_text()


def test_measurement_never_imports_from_the_project(tracker):
    (tracker.project / "json.py").write_text("raise SystemExit(9)\n")
    # One start: importing it would end the first interpreter and reach the fallback.
    assert tracker("PreToolUse", "Bash", {"command": "ls"}) == 1
    assert list((tracker.project / ".rat/state/rtl-tool-snapshots").glob("*.json"))


def test_failed_measurement_is_not_retried(tracker):
    # No PreToolUse snapshot: the script says so once, and the tracker takes its fallback.
    assert tracker("PostToolUse", "Bash", {"command": "ls"}) == 1


# exit 1: a broken install. The second one is an interpreter that reports version 3.8.
@pytest.mark.parametrize("default", [
    "exit 1",
    f'''for a; do shift; case "$a" in *"import sys"*) a="import sys; sys.version_info = (3, 8)
$a";; esac; set -- "$@" "$a"; done; exec "{sys.executable}" "$@"''',
], ids=["broken", "below-floor"])
def test_unusable_default_interpreter_falls_back_to_a_working_one(tracker, tmp_path, default):
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for name, body in (("python3", default), ("python", f'exec "{sys.executable}" "$@"')):
        (fakes / name).write_text(f"#!/bin/sh\n{body}\n")
        (fakes / name).chmod(0o755)
    payload = {"session_id": "s", "cwd": str(tracker.project), "hook_event_name": "PreToolUse",
               "tool_name": "Bash", "tool_use_id": "t2", "tool_input": {"command": "ls"}}
    env = {key: value for key, value in os.environ.items() if key != "RAT_PYTHON"}
    env.update(PATH=f"{fakes}:{env['PATH']}", CLAUDE_PROJECT_DIR=str(tracker.project))
    subprocess.run(["sh", str(REPO_ROOT / "hooks/rtl-edit-tracker.sh")], input=json.dumps(payload), text=True,
                   capture_output=True, timeout=30, cwd=tracker.project, env=env, check=True)
    assert list((tracker.project / ".rat/state/rtl-tool-snapshots").glob("*.json"))


def test_macos_install_stub_is_never_started():
    """The tracker asks rat_python_stub before it starts the default interpreter."""
    hook = (REPO_ROOT / "hooks/rtl-edit-tracker.sh").read_text()
    body = hook.split("measure_changes() {", 1)[1].split("\n}", 1)[0]
    assert body.index("rat_python_stub") < body.index('| "$_MEASURE_PY"')
