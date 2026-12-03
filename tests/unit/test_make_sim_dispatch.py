"""Exercise the installed Make targets with a local stand-in for SSH/LSF."""
import json
import os
import subprocess

import pytest

from tests.conftest import REPO_ROOT
from tests.unit.test_eda_runner import executable, remote_project  # noqa: F401 (pytest fixture)


def install(root):
    script = REPO_ROOT / "skills/rat-init-project/scripts/install_project_templates.sh"
    subprocess.run(["bash", str(script), str(root)], check=True, capture_output=True)


def make(root, *args, env=None):
    result = subprocess.run(["make", *args], cwd=root, env={**os.environ, **(env or {})},
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.mark.parametrize("tool", ["iverilog", "verilator", "xrun", "vcs", "questa"])
def test_explicit_sim_target_dispatches_the_named_tool(tmp_path, tool):
    install(tmp_path)
    executable(tmp_path / "scripts/run_sim.sh", '#!/bin/sh\nprintf "<%s>\\n" "$@"\n')
    output = make(tmp_path, "sim_" + tool, "TOP=tb", "FILELIST=rtl/project.f", "TB=sim/tb.sv")
    assert f"<--sim>\n<{tool}>\n<--top>\n<tb>\n<-f>\n<rtl/project.f>" in output
    assert "<sim/tb.sv>" in output


def test_preferred_sim_uses_remote_vcs_with_relocated_nested_filelist(remote_project):
    root, remote, _, env = remote_project
    install(root)
    compiler = executable(remote.parent / "vendor/vcs", """#!/usr/bin/env python3
import os, shlex, sys
from pathlib import Path
assert os.environ['RAT_REMOTE_ACTIVE'] == '1' and os.environ['VCS_SITE'] == 'ready'
args = sys.argv[1:]
inputs = shlex.split(Path(args[args.index('-f') + 1]).read_text())
root = Path(os.environ['RAT_PROJECT_ROOT'])
assert inputs.index(str(root/'rtl/include/project_pkg.sv')) < inputs.index(str(root/'rtl/top/top_module.sv'))
assert all(Path(p).is_file() for p in inputs if p.endswith('.sv'))
assert '+incdir+' + str(root/'rtl/include') in inputs
simv = Path(args[args.index('-o') + 1])
simv.write_text('#!/bin/sh\\necho RAT_SIM_PASS\\n')
simv.chmod(0o755)
""")
    (root / "rat_config.json").write_text(json.dumps({
        "execution": {"backend": "ssh", "host": "fixture", "workspace": str(remote)},
        "preferences": {"simulator": "vcs"},
        "tools": {"simulators": {"vcs": {"path": str(compiler), "env_source": "export VCS_SITE=ready"}}},
    }))
    make(root, "sim", "TOP=tb_top_module", "TB=sim/top/tb_top_module.sv", env=env)
    assert any("RAT_SIM_PASS" in p.read_text() for p in (root / "experiment").rglob("*_run.log"))


@pytest.mark.parametrize(("block_args", "bench", "top"), [
    (["BLK=block"], "block", "from_makefile"),
    (["BLK=block", "TOP=dut"], "block", "dut"),
    (["TOP=dut"], "dut", "dut"),
])
def test_regression_uses_block_bench_top_and_configured_lsf_tool(remote_project, block_args, bench, top):
    root, remote, _, env = remote_project
    install(root)
    tb = root / "sim" / bench
    tb.mkdir()
    (tb / "Makefile").write_text("""TOPLEVEL ?= from_makefile
VERILOG_SOURCES = ../../rtl/$(TOPLEVEL).sv
sim:
	@test "$$RAT_REMOTE_ACTIVE" = 1 && test "$$SIM_SITE" = ready
	@test "$(SIM)" = xcelium && test "$(MODULE)" = test_block
	@echo "RAT_SIM_PASS top=$(TOPLEVEL) seed=$(RANDOM_SEED)"
""")
    (root / f"rtl/{top}.sv").write_text(f"module {top}; endmodule\n")
    (root / "rat_config.json").write_text(json.dumps({
        "execution": {"backend": "lsf", "host": "fixture", "workspace": str(remote)},
        "preferences": {"simulator": "xrun"},
        "tools": {"simulators": {"xrun": {"env_source": "export SIM_SITE=ready"}}},
    }))
    make(root, "sim_regression", *block_args, "SEEDS=7 11", "MODULE=test_block", env=env)
    campaign, = (root / "experiment").glob("*/sim/regression/run_*")
    for seed in (7, 11):
        assert f"RAT_SIM_PASS top={top} seed={seed}" in (campaign / f"seed_{seed}.log").read_text()
    receipt, = remote.glob(".rat/experiments/*/work/.rat/state/verify-runs/*.json")
    evidence = json.loads(receipt.read_text())
    assert evidence["top"] == top
    assert json.loads(evidence["runtime_args"])["COCOTB_TEST_MODULES"] == "test_block"
