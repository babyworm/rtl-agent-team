"""Exercise the installed Make targets with a local stand-in for SSH/LSF."""
import json
import os
import shutil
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


def bench_project(root, *benches):
    """A fresh project with module cnt; the simulator is a script that prints its arguments."""
    install(root)
    (root / "rtl/filelist_cnt.f").write_text("cnt/cnt.sv\n")
    for path in ("rtl/cnt/cnt.sv", *benches):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("")
    executable(root / "scripts/run_sim.sh", '#!/bin/sh\nprintf "<%s>" "$@"\n')


def run_make(root, *args, **env):
    base = {key: value for key, value in os.environ.items() if key not in ("FILELIST", "TB", "TOP", "CPP_HARNESS")}
    return subprocess.run(["make", *args], cwd=root, env={**base, **env}, capture_output=True, text=True, timeout=40)


BENCH, OTHER = "sim/cnt/tb_cnt.sv", "sim/blocks/tb_cnt.sv"


@pytest.mark.parametrize(("benches", "args", "top", "filelist", "tail"), [
    ([BENCH, OTHER], ["TOP=cnt"], "tb_cnt", "cnt", [BENCH]),
    ([BENCH], ["TOP=tb_cnt"], "tb_cnt", "cnt", [BENCH]),
    ([OTHER], ["TOP=cnt"], "tb_cnt", "cnt", [OTHER]),
    # The top of module x is x_top by the naming rule.
    ([BENCH], ["TOP=cnt_top"], "tb_cnt", "cnt", [BENCH]),
    ([BENCH, "sim/cnt/tb_cnt_top.sv"], ["TOP=cnt_top"], "tb_cnt_top", "cnt", ["sim/cnt/tb_cnt_top.sv"]),
    ([BENCH], ["TOP=cnt", "FILELIST=rtl/filelist_top.f"], "tb_cnt", "top", [BENCH]),
    ([], ["TOP=top_module"], "tb_top_module", "top", ["sim/top/tb_top_module.sv"]),  # no filelist_top_module.f
    # What the user names is used as it is.
    ([BENCH], ["TOP=tb_cnt", "FILELIST=rtl/filelist_cnt.f"], "tb_cnt", "cnt", []),
    ([], ["TOP=bench", "FILELIST=rtl/filelist_cnt.f"], "bench", "cnt", []),
    ([BENCH], ["TOP=cnt_top", "FILELIST=rtl/filelist_cnt.f"], "cnt_top", "cnt", []),
    ([BENCH], ["TOP=mine", "TB=sim/a.sv sim/b.sv"], "mine", "top", ["sim/a.sv", "sim/b.sv"]),
    ([BENCH], ["TOP=cnt", "CPP_HARNESS=sim/cnt/main.cpp"], "cnt", "cnt", ["--cpp-harness", "sim/cnt/main.cpp"]),
])
def test_sim_finds_the_filelist_and_the_bench_of_the_module(tmp_path, benches, args, top, filelist, tail):
    root = tmp_path / "with space"
    root.mkdir()
    bench_project(root, *benches)
    result = run_make(root, "sim_verilator", *args)
    assert result.returncode == 0, result.stdout + result.stderr
    expected = ["--sim", "verilator", "--top", top, "-f", f"rtl/filelist_{filelist}.f",
                "--outdir", "sim/build/verilator", *tail]
    lines = result.stdout.strip().splitlines()
    assert "".join(f"<{word}>" for word in expected) == lines[-1]
    # Simulating the bench of another name than the one asked for must be visible.
    assert any("no testbench tb_cnt_top" in line and "tb_cnt" in line for line in lines[:-1]) is (
        args == ["TOP=cnt_top"] and top == "tb_cnt")


def test_a_named_bench_is_never_replaced_by_another_one(tmp_path):
    bench_project(tmp_path, BENCH)
    result = run_make(tmp_path, "sim", "TOP=tb_cnt_top")
    assert result.returncode != 0 and "sim/cnt_top/tb_cnt_top.sv does not exist" in result.stderr, result.stdout


@pytest.mark.parametrize("source", ["environment", "config.mk"])
def test_filelist_of_the_user_wins_over_the_one_of_the_module(tmp_path, source):
    bench_project(tmp_path, BENCH)
    env = {"FILELIST": "rtl/mine.f"} if source == "environment" else {}
    if source == "config.mk":
        (tmp_path / "config.mk").write_text("FILELIST = rtl/mine.f\n")
    result = run_make(tmp_path, "sim_vcs", "TOP=tb_cnt", **env)
    assert "<--top><tb_cnt><-f><rtl/mine.f>" in result.stdout and "tb_cnt.sv" not in result.stdout


@pytest.mark.parametrize("top", ["cnt", "tb_cnt", "cnt_top"])
def test_bench_that_the_filelist_has_is_not_compiled_twice(tmp_path, top):
    bench_project(tmp_path, BENCH)
    (tmp_path / "rtl/filelist_cnt.f").write_text("cnt/cnt.sv\n-f ../sim/bench.f\n")
    (tmp_path / "sim/bench.f").write_text(BENCH + "\n")
    result = run_make(tmp_path, "sim_vcs", f"TOP={top}")
    assert result.returncode == 0 and "<--top><tb_cnt>" in result.stdout, result.stdout + result.stderr
    assert "tb_cnt.sv" not in result.stdout


@pytest.mark.parametrize("bench", [BENCH, "tests/tb_cnt.sv"])
@pytest.mark.parametrize("top", ["cnt", "tb_cnt"])
def test_bench_in_a_filelist_that_make_cannot_resolve(tmp_path, bench, top):
    """The variable is set only where the simulator runs; the include is in an inactive branch."""
    bench_project(tmp_path, bench)
    (tmp_path / "rtl/cnt/cnt.sv").write_text('`ifdef VENDOR_X\n`include "vendor_x_cells.svh"\n`endif\n')
    (tmp_path / "rtl/filelist_cnt.f").write_text(f"$VIP_HOME/vip.sv\ncnt/cnt.sv\n{bench} // the bench\n")
    result = run_make(tmp_path, "sim", f"TOP={top}")
    assert result.returncode == 0 and "<--top><tb_cnt>" in result.stdout, result.stdout + result.stderr
    assert "tb_cnt.sv" not in result.stdout


@pytest.mark.parametrize("bench", [BENCH, "tests/tb_cnt.sv"])
@pytest.mark.parametrize("nested", [None, "all.f", "all.list"])
def test_bench_in_a_filelist_without_a_final_newline(tmp_path, bench, nested):
    bench_project(tmp_path, bench)
    (tmp_path / "rtl/filelist_cnt.f").write_text(f"-f {nested}" if nested else f"cnt/cnt.sv\n{bench}")
    (tmp_path / "rtl" / (nested or "all.f")).write_text(f"cnt/cnt.sv\n{bench}")
    result = run_make(tmp_path, "sim", "TOP=cnt")
    assert result.returncode == 0 and "<--top><tb_cnt>" in result.stdout, result.stdout + result.stderr
    assert "tb_cnt.sv" not in result.stdout


@pytest.mark.parametrize("bench", [BENCH, "tests/tb_cnt.sv"])
def test_bench_in_a_deeply_nested_filelist(tmp_path, bench):
    """No depth limit; a list that another one already read is not read again."""
    bench_project(tmp_path, bench)
    (tmp_path / "rtl/filelist_cnt.f").write_text("cnt/cnt.sv\n-f n0.f\n-f n1.f\n")
    for level in range(12):
        (tmp_path / f"rtl/n{level}.f").write_text(f"-f ../rtl/n{level + 1}.f\n-f n{level + 1}.f\n")
    (tmp_path / "rtl/n12.f").write_text(f"../{bench}\n")
    result = run_make(tmp_path, "sim", "TOP=cnt")
    assert result.returncode == 0 and "<--top><tb_cnt>" in result.stdout, result.stdout + result.stderr
    assert "tb_cnt.sv" not in result.stdout


def test_a_filelist_cycle_ends(tmp_path):
    bench_project(tmp_path, BENCH)
    (tmp_path / "rtl/filelist_cnt.f").write_text("cnt/cnt.sv\n-f ../rtl/a.f\n")
    (tmp_path / "rtl/a.f").write_text("-f ../rtl/filelist_cnt.f\n-f ../rtl/a.f\n")
    assert f"<{BENCH}>" in run_make(tmp_path, "sim", "TOP=cnt").stdout


@pytest.mark.parametrize("text,listed", [
    (f"cnt/cnt.sv\n/* ../{BENCH} */\n", False), (f"/*\n * old\n ../{BENCH}\n */\ncnt/cnt.sv\n", False),
    (f"/* # 1 */\ncnt/cnt.sv\n/* // old.sv */\n../{BENCH}\n", True), (f"/* a\n b */../{BENCH}\n", True),
    (f'cnt/cnt.sv\n+define+DLY="#5"+P="/*" "../{BENCH}"\n', True),
    (f"/**/ cnt/cnt.sv /* the bench */ ../{BENCH}\n", True), (f"cnt/cnt.sv // the DUT\n../{BENCH} // the bench\n", True),
])
def test_comments_in_a_filelist(tmp_path, text, listed):
    bench_project(tmp_path, BENCH)
    (tmp_path / "rtl/filelist_cnt.f").write_text(text)
    result = run_make(tmp_path, "sim", "TOP=cnt")
    assert "<--top><tb_cnt>" in result.stdout, result.stdout + result.stderr
    assert (f"<{BENCH}>" not in result.stdout) == listed


def test_a_similar_name_or_a_comment_is_not_the_bench(tmp_path):
    bench_project(tmp_path, BENCH)
    (tmp_path / "rtl/filelist_cnt.f").write_text("cnt/cnt.sv\n// ../sim/cnt/tb_cnt.sv\ncnt/my_tb_cnt.sv\n-f filelist_cnt.f\n")
    assert f"<{BENCH}>" in run_make(tmp_path, "sim", "TOP=cnt").stdout


@pytest.mark.parametrize("args", [["TOP=cnt"], ["TOP=nolist", "SBY_FILE=formal/cnt.sby"]])
def test_formal_runs_the_config_of_the_module(tmp_path, args):
    bench_project(tmp_path)
    executable(tmp_path / "bin/sby", '#!/bin/sh\nprintf "<%s>" "$@"\n')
    result = run_make(tmp_path, "formal", *args, PATH=f"{tmp_path}/bin:{os.environ['PATH']}")
    assert "<-f><formal/cnt.sby><bmc>" in result.stdout, result.stderr


@pytest.mark.parametrize(("benches", "top", "named"), [
    ([], "cnt", ["sim/cnt/tb_cnt.sv", "TB=", "CPP_HARNESS="]),
    ([], "tb_cnt", ["sim/cnt/tb_cnt.sv", "TB=", "CPP_HARNESS="]),
    ([OTHER, "sim/unit/tb_cnt.sv"], "cnt", [OTHER, "sim/unit/tb_cnt.sv", "TB="]),
])
def test_sim_stops_without_one_bench(tmp_path, benches, top, named):
    bench_project(tmp_path, *benches)
    result = run_make(tmp_path, "sim", f"TOP={top}")
    assert result.returncode != 0 and "<--sim>" not in result.stdout
    assert all(name in result.stderr for name in named), result.stderr


@pytest.mark.parametrize("target", ["sim", "lint", "syn", "cdc", "sim_regression"])
@pytest.mark.parametrize("top", ["$(shell touch pwned)", "$$(touch pwned)", ";touch pwned;", "a b", "../cnt"])
def test_unsafe_top_never_reaches_a_shell(tmp_path, target, top):
    install(tmp_path)
    result = run_make(tmp_path, target, f"TOP={top}")
    assert result.returncode != 0 and "TOP " in result.stderr, result.stdout + result.stderr
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize(("target", "script"), [
    ("lint", "lint/scripts/run_lint.sh"), ("syn", "syn/scripts/run_syn.sh"), ("syn_dc", "syn/scripts/run_syn.sh"),
    ("cdc", "lint/scripts/run_cdc.sh"), ("uvm_regression", "sim/uvm/scripts/run_regression_uvm.sh"),
])
def test_other_targets_read_the_filelist_of_the_module(tmp_path, target, script):
    bench_project(tmp_path)
    executable(tmp_path / script, '#!/bin/sh\nprintf "<%s>" "$@"\n')
    for args, expected in ((["TOP=cnt"], "cnt"), (["TOP=cnt_top"], "cnt"), (["TOP=nolist"], "top"), (["TOP=cnt", "FILELIST=rtl/x.f"], None)):
        result = run_make(tmp_path, target, *args)
        assert f"<rtl/{'x' if expected is None else 'filelist_' + expected}.f>" in result.stdout, result.stderr


@pytest.mark.parametrize(("toplevel", "expected"), [("cnt", "cnt"), ("tb_cnt", "cnt"), ("cnt_top", "cnt"), ("nolist", "top"), ("", "top")])
def test_cocotb_makefile_reads_the_filelist_of_the_module(tmp_path, toplevel, expected):
    bench_project(tmp_path)
    executable(tmp_path / "bin/cocotb-config", f"#!/bin/sh\necho '{tmp_path}/bin'\n")
    (tmp_path / "bin/Makefile.sim").write_text("sim: ; @echo '$(FILELIST)'\n")
    (tmp_path / "sim/cnt").mkdir()
    shutil.copy(REPO_ROOT / "skills/rat-init-project/templates/cocotb-makefile", tmp_path / "sim/cnt/Makefile")
    result = run_make(tmp_path, "-C", "sim/cnt", "--no-print-directory", f"TOPLEVEL={toplevel}",
                      PATH=f"{tmp_path}/bin:{os.environ['PATH']}")
    assert result.stdout.strip() == f"../../rtl/filelist_{expected}.f", result.stderr


def cocotb_bench(root, rules):
    """sim/cnt with the cocotb Makefile of the plugin and a stand-in for the one of cocotb."""
    bench_project(root)
    executable(root / "bin/cocotb-config", f"#!/bin/sh\necho '{root}/bin'\n")
    (root / "bin/Makefile.sim").write_text(rules)
    (root / "sim/cnt").mkdir()
    shutil.copy(REPO_ROOT / "skills/rat-init-project/templates/cocotb-makefile", root / "sim/cnt/Makefile")

    def run(*args, **env):
        result = run_make(root, "-C", "sim/cnt", "--no-print-directory", *args,
                          **{"PATH": f"{root}/bin:{os.environ['PATH']}", "MODULE": "", "COCOTB_TEST_MODULES": "", **env})
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.strip()
    return run


def test_cocotb_makefile_reads_a_filelist_in_a_project_without_setup(tmp_path):
    run = cocotb_bench(tmp_path, "sim: ; @echo '$(notdir $(VERILOG_SOURCES))'\n")
    shutil.rmtree(tmp_path / "lib", ignore_errors=True)
    (tmp_path / "rtl/b.sv").write_text("module b; endmodule\n")
    (tmp_path / "rtl/a.sv").write_text("module a; endmodule\n")
    (tmp_path / "rtl/filelist_cnt.f").write_text("rtl/b.sv\nrtl/a.sv\n")
    makefile = tmp_path / "sim/cnt/Makefile"
    template = makefile.read_text()
    reader = f"FILELIST_READER ?= {REPO_ROOT}/scripts/verify_evidence.py"
    makefile.write_text(template.replace("FILELIST_READER ?= ../../lib/verify_evidence.py", reader))
    assert run("sim", "TOPLEVEL=cnt_top") == "b.sv a.sv"
    makefile.write_text(template)
    assert run("sim", "TOPLEVEL=cnt_top", FILELIST_READER=f"{REPO_ROOT}/scripts/verify_evidence.py") == "b.sv a.sv"


@pytest.mark.parametrize(("args", "expected"), [
    ([], "test_cnt|"), (["MODULE=mine"], "mine|"), (["COCOTB_TEST_MODULES=mine"], "|mine")])
def test_cocotb_test_module_defaults_to_the_name_of_the_bench(tmp_path, args, expected):
    run = cocotb_bench(tmp_path, "sim: ; @echo '$(MODULE)|$(COCOTB_TEST_MODULES)'\n")
    assert run("sim", *args) == expected


def test_every_cocotb_make_runs_the_simulation(tmp_path):
    """cocotb 2 has these two rules. In a parallel make the second one sees the old results file."""
    run = cocotb_bench(tmp_path, """sim: remove regression
remove: ; @sleep 0.3; rm -f results.xml
regression: results.xml
results.xml: model ; @echo simulated; touch $@
.PHONY: sim remove regression
""")
    for name in ("model", "results.xml"):
        (tmp_path / "sim/cnt" / name).write_text("")
    for _ in range(2):
        assert run("sim", MAKEFLAGS="-j4") == "simulated"
        assert (tmp_path / "sim/cnt/results.xml").is_file()


@pytest.mark.parametrize(("args", "env", "expected"), [
    (["COVERAGE=1", "SIM=verilator"], {}, "|--coverage|sim_build/cov/obj"),
    (["COVERAGE=1", "SIM=verilator", "SIM_BUILD=mine"], {}, "|--coverage|mine"),
    (["COVERAGE=1", "SIM=verilator"], {"COCOTB_USER_COVERAGE": "1"}, "1|--coverage|sim_build/cov/obj"),
    (["COVERAGE=", "SIM=verilator"], {}, "unset||sim_build"),
])
def test_cocotb_coverage_has_its_own_build_and_no_python_coverage(tmp_path, args, env, expected):
    run = cocotb_bench(tmp_path, """SIM_BUILD ?= sim_build
ifneq ($(COVERAGE),)
COCOTB_USER_COVERAGE := $(COVERAGE)
endif
sim: ; @echo "$${COCOTB_USER_COVERAGE-unset}|$(strip $(EXTRA_ARGS))|$(SIM_BUILD)"
""")
    assert run("sim", *args, **env) == expected


@pytest.mark.parametrize("simulator", ["vcs", "xrun"])
def test_uvm_compile_names_the_bench_top(tmp_path, simulator):
    """No commercial simulator runs here; this checks the arguments only."""
    bench_project(tmp_path)
    executable(tmp_path / "bin" / simulator, '#!/bin/sh\nprintf "<%s>" "$@"\n')
    result = run_make(tmp_path, "uvm_compile", "TOP=cnt", f"UVM_SIM={simulator}",
                      PATH=f"{tmp_path}/bin:{os.environ['PATH']}")
    assert result.returncode == 0 and "<-top><tb_top>" in result.stdout, result.stdout + result.stderr
