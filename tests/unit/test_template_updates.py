"""Exercise template lifecycle without overwriting user edits or dry-run targets."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT


@pytest.fixture
def installation(tmp_path):
    plugin = tmp_path / "plugin"
    shutil.copytree(REPO_ROOT / "skills/rat-init-project", plugin / "skills/rat-init-project")
    memory_models = Path("skills/systemverilog/templates")
    (plugin / memory_models).mkdir(parents=True)
    for filename in ("spreg.sv", "tpreg.sv", "dpreg.sv"):
        shutil.copy2(REPO_ROOT / memory_models / filename, plugin / memory_models / filename)
    for relative in ["scripts/run_sim.sh", "scripts/verify_evidence.py", "scripts/eda_runner.py", "scripts/eda_setup.py", "scripts/regression_evidence.py", "scripts/merge_coverpoint_logs.py", "hooks/lib/python-util.sh", "skills/rtl-p5s-func-verify/scripts/run_regression.sh", "skills/rtl-p5s-uvm-verify/scripts/run_regression_uvm.sh"]:
        target = plugin / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / relative, target)
    workspace = tmp_path / "project with spaces"
    workspace.mkdir()
    installer = plugin / "skills/rat-init-project/scripts/install_project_templates.sh"
    env = {**os.environ, "HOME": str(tmp_path / "home")}

    def install(*flags):
        return subprocess.run(["bash", str(installer), *flags, str(workspace)],
                              capture_output=True, text=True, env=env, check=True)

    return plugin, workspace, install


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def test_dry_run_leaves_empty_workspace_untouched(installation):
    _, workspace, install = installation
    result = install("--dry-run")
    assert "CREATE scripts/run_sim.sh" in result.stdout
    assert "CREATE rtl/filelist_top.f" in result.stdout
    assert list(workspace.iterdir()) == []


def test_new_project_gets_editable_starter_sources(installation):
    plugin, workspace, install = installation
    install()
    for filename in ("spreg.sv", "tpreg.sv", "dpreg.sv"):
        model = plugin / "skills/systemverilog/templates" / filename
        assert (workspace / "rtl/common" / filename).read_bytes() == model.read_bytes()
    assert list((workspace / "rtl/include").glob("*.svh"))
    top_list = workspace / "rtl/filelist_top.f"
    for filelist in [top_list, workspace / "rtl/filelist_module_a.f"]:
        result = subprocess.run(
            [sys.executable, "lib/verify_evidence.py", "inputs", "--root", ".",
             "--filelist", str(filelist)],
            cwd=workspace, check=True, capture_output=True, text=True,
        )
        sources = [Path(line.split("\t", 1)[1]) for line in result.stdout.splitlines()
                   if line.startswith("sources\t")]
        assert any(path.parent == workspace / "rtl/module_a" for path in sources)
    testbench = workspace / "sim/top/tb_top_module.sv"
    assert testbench.is_file()

    top_list.write_text("rtl/my_design.sv\n")
    testbench.unlink()
    for flags in [(), ("--update",)]:
        install(*flags)
        assert top_list.read_text() == "rtl/my_design.sv\n"
        assert not testbench.exists()


@pytest.mark.parametrize("existing", ["rtl/chip.sv", "rtl/filelist_chip.f", "sim/top/tb_chip.sv"])
def test_existing_project_keeps_its_own_design(installation, existing):
    _, workspace, install = installation
    path = workspace / existing
    path.parent.mkdir(parents=True)
    path.write_text("// user design\n")
    install()
    assert path.read_text() == "// user design\n"
    assert not (workspace / "rtl/filelist_top.f").exists()
    assert not (workspace / "rtl/common/spreg.sv").exists()
    assert not (workspace / "sim/top/tb_top_module.sv").exists()


def test_update_only_does_not_seed_an_empty_design(installation):
    _, workspace, install = installation
    install("--update")
    assert not (workspace / "rtl/filelist_top.f").exists()
    assert not (workspace / "rtl/common/spreg.sv").exists()


def test_installed_experiment_directory_is_ignored_by_git(installation):
    _, workspace, install = installation
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    install()
    for relative, ignored in [("experiment/trial-a/report.json", True), ("specs/design.json", False)]:
        result = subprocess.run(["git", "check-ignore", "--no-index", "-q", relative], cwd=workspace)
        assert result.returncode == (0 if ignored else 1)


def test_root_gitignore_hides_generated_files_only(installation):
    _, workspace, install = installation
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    assert "CREATE .gitignore" in install().stdout

    def ignored(*paths):
        return subprocess.run(["git", "check-ignore", "--no-index", *paths],
                              cwd=workspace, capture_output=True, text=True).stdout.split()

    generated = ["sim/build/verilator/tb.log", "lint/lint/replay/run_lint_latest.sh", "lint/cdc/cdc_structural_1.log",
                 "lint/cdc/.rat-inputs.f", "syn/log/yosys_m_20270101_100000.log", "syn/rpt/syn_result.json",
                 "syn/scr/synth_m_20270101_100000.ys", "syn/scr/dc_syn_m_20270101_100000.tcl",
                 ".rat/state/verify-evidence.json", "sim/fifo/tb_fifo.vcd", "sim/fifo/sim_build/Vtop.mk"]
    assert ignored(*generated) == generated
    # Sources, reports that agents write, and files that a remote run must send.
    assert ignored("rtl/fifo/fifo.sv", "rtl/filelist_fifo.f", "sim/fifo/tb_fifo.sv", "syn/svf/m.svf", "syn/vnet/m.v",
                   "syn/scr/dc-ppa-wrapper.tcl", "syn/constraints/design.sdc", "refc/build/libref.so",
                   "lint/cdc/spyglass_cdc.tcl", "sim/coverage/coverage_gaps.md", ".rat/template-hashes.tsv",
                   "Makefile", "rat_config.json") == []


@pytest.mark.parametrize("linked", [False, True])
def test_gitignore_of_the_user_is_left_alone(installation, linked):
    _, workspace, install = installation
    own = workspace / ("shared.ignore" if linked else ".gitignore")
    own.write_text("*.tmp\n")
    if linked:
        (workspace / ".gitignore").symlink_to(own.name)
    for flags in [(), ("--update",)]:
        result = install(*flags)
        assert "KEEP .gitignore" in result.stdout and "REVIEW .gitignore" not in result.stdout
        assert own.read_text() == "*.tmp\n"


def test_managed_script_and_guide_update_together(installation):
    plugin, workspace, install = installation
    install()
    for relative in ["run_syn.sh", "guides/docs-guide.md"]:
        source = plugin / "skills/rat-init-project/templates" / relative
        source.write_text(re.sub(r"rat-version: (\d+)\.(\d+)\.(\d+)", lambda m: "rat-version: "+m[1]+"."+m[2]+"."+str(int(m[3])+1), source.read_text()) + "\nupdated template\n")
    before = snapshot(workspace)
    install("--update", "--dry-run")
    assert snapshot(workspace) == before
    install("--update")
    assert "updated template" in (workspace / "syn/scripts/run_syn.sh").read_text()
    assert "updated template" in (workspace / "docs/CLAUDE.md").read_text()


def test_user_edit_survives_repeated_updates(installation):
    plugin, workspace, install = installation
    install()
    target = workspace / ".claude/rules/rtl-verification-gate.md"
    target.write_text(target.read_text() + "\nproject-specific verification\n")
    source = plugin / "skills/rat-init-project/templates/rules/rtl-verification-gate.md"
    source.write_text(re.sub(r"rat-version: (\d+)\.(\d+)\.(\d+)", lambda m: "rat-version: "+m[1]+"."+m[2]+"."+str(int(m[3])+1), source.read_text()))
    original = target.read_bytes()
    for _ in range(2):
        result = install("--update")
        assert "REVIEW .claude/rules/rtl-verification-gate.md" in result.stdout
        assert target.read_bytes() == original
    candidate = workspace / ".rat/template-updates/.claude/rules/rtl-verification-gate.md"
    assert candidate.read_bytes() == source.read_bytes()


@pytest.mark.parametrize("previous_version", ["1.0.0-pre20", "2.0.22", "2.0.0-pre18"])
def test_release_upgrades_a_managed_prerelease_template(installation, previous_version):
    plugin, workspace, install = installation
    source = plugin / "scripts/eda_runner.py"
    original = source.read_text()
    match = re.search(r"^# rat-version: (\d+\.\d+\.\d+(?:-pre\d+)?)$", original, re.M)
    assert match is not None
    current_ver = match.group(1)
    previous = original.replace(f"rat-version: {current_ver}", f"rat-version: {previous_version}", 1)
    source.write_text(previous)
    install()
    installed = workspace / "lib/eda_runner.py"
    assert installed.read_text() == previous
    source.write_text(original)
    result = install("--update")
    assert "UPDATE lib/eda_runner.py" in result.stdout
    assert installed.read_text() == original


def test_unrecognized_legacy_copy_is_preserved(installation):
    _, workspace, install = installation
    target = workspace / "scripts/run_sim.sh"
    target.parent.mkdir()
    target.write_text("#!/bin/bash\n# rat-version: 0.1.0\necho user script\n")
    original = target.read_bytes()
    install("--update")
    assert target.read_bytes() == original
    assert (workspace / ".rat/template-updates/scripts/run_sim.sh").exists()


def test_installer_does_not_follow_workspace_escape(installation, tmp_path):
    _, workspace, install = installation
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "scripts").symlink_to(outside, target_is_directory=True)
    with pytest.raises(subprocess.CalledProcessError):
        install()
    assert list(outside.iterdir()) == []
