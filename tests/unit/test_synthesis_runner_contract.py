"""Contract tests for synthesis runner filelist and tool-option handling."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.conftest import SKILLS_DIR, run_script

RUN_SYN = SKILLS_DIR / "rat-init-project" / "templates" / "run_syn.sh"


def _make_fake_tool(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(exist_ok=True)
    tool = bin_dir / name
    tool.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n")
    tool.chmod(0o755)
    return tool


def _env(fake_bin: Path) -> dict[str, str]:
    return {"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}


def _write_filelist_project(project: Path) -> Path:
    (project / "cells.db").write_text("fixture compiled standard-cell library\n")
    (project / "cells.lib").write_text("library (fixture) {}\n")
    (project / "rat_config.json").write_text(json.dumps({"technology": {
        "db": str(project / "cells.db"), "liberty": str(project / "cells.lib")}}))
    (project / "rtl" / "include").mkdir(parents=True)
    (project / "rtl" / "common").mkdir(parents=True)
    (project / "rtl" / "common" / "helper.sv").write_text("module helper; endmodule\n")
    (project / "rtl" / "common" / "other.sv").write_text("module other; endmodule\n")
    (project / "rtl" / "leaf.sv").write_text("module leaf; endmodule\n")
    (project / "rtl" / "top.sv").write_text("module top; leaf u_leaf(); endmodule\n")
    (project / "rtl" / "nested.f").write_text("rtl/leaf.sv\n")
    top_f = project / "rtl" / "top.f"
    top_f.write_text(
        "+incdir+rtl/include\n"
        "+define+FEATURE=1\n"
        "-f rtl/nested.f\n"
        "rtl/common/helper.sv\n"
        "rtl/top.sv\n"
    )
    return top_f


@pytest.fixture()
def dc_project(tmp_path):
    _write_filelist_project(tmp_path)
    probe = tmp_path / "site_dc"
    probe.write_text("""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import stat
import sys
import time

args = sys.argv[1:]
calls = Path(os.environ["DC_CALLS"])
if args == ["-no_home_init", "-no_local_init", "-x", "exit"]:
    cwd = Path.cwd()
    assert cwd.parent == Path(os.environ["RAT_PROJECT_ROOT"]) / "build"
    calls.write_text(json.dumps([str(cwd), stat.S_IMODE(cwd.stat().st_mode), os.listdir(cwd)]) + "\\n")
    (cwd / "command.log").touch()
    if "DC_PEER" in os.environ:
        peer = Path(os.environ["DC_PEER"])
        for _ in range(100):
            if peer.exists():
                break
            time.sleep(0.05)
        assert peer.exists(), "concurrent probe did not start"
    sys.exit(int(os.environ["DC_STARTUP_CODE"]))
if args == ["-help"]:
    sys.exit(1)
if len(args) == 3 and args[:2] == ["-64bit", "-f"] and Path(args[2]).is_file():
    with calls.open("a") as log:
        print("synthesis", file=log)
else:
    sys.exit(2)
""")
    probe.chmod(0o755)
    config = tmp_path / "rat_config.json"
    settings = json.loads(config.read_text())
    # A site setup can change back to the project directory before DC starts.
    settings["tools"] = {"synthesis": {"dc_shell": {"path": str(probe), "env_source": 'cd "$RAT_PROJECT_ROOT"'}}}
    config.write_text(json.dumps(settings))
    return tmp_path


def _check_probe_record(calls, project):
    first, *later = calls.read_text().splitlines()
    directory, mode, contents = json.loads(first)
    probe_dir = Path(directory)
    assert probe_dir.parent == project / "build"
    assert mode == 0o700 and contents == []
    assert not probe_dir.exists()
    return probe_dir, later


@pytest.mark.parametrize("startup_code", [0, 1])
def test_dc_preflight_starts_the_configured_shell(dc_project, startup_code):
    tmp_path = dc_project
    calls = tmp_path / "dc.calls"
    result = run_script(RUN_SYN, "--tool", "dc_shell", "--top", "top", "-f", "rtl/top.f",
                        cwd=tmp_path, env={"DC_CALLS": str(calls), "DC_STARTUP_CODE": str(startup_code)})
    assert result.returncode == startup_code, result.stderr
    _, later = _check_probe_record(calls, tmp_path)
    assert later == (["synthesis"] if startup_code == 0 else [])
    assert ("license check failed" in result.stderr) == bool(startup_code)


def test_dc_preflight_isolates_concurrent_invocations(dc_project):
    first, second = (dc_project / name for name in ("user1.calls", "user2.calls"))
    runner = RUN_SYN.parent / "lib" / "tool-runner.sh"

    def launch(calls, peer):
        return run_script("-c", 'source "$1" && check_tool_licensed dc_shell', "probe", str(runner),
                          cwd=dc_project, env={"DC_CALLS": str(calls), "DC_PEER": str(peer), "DC_STARTUP_CODE": "0"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        probes = [pool.submit(launch, first, second), pool.submit(launch, second, first)]
        for probe in probes:
            result = probe.result()
            assert result.returncode == 0, result.stderr
    assert _check_probe_record(first, dc_project)[0] != _check_probe_record(second, dc_project)[0]


def test_filelist_options_reach_dc_generated_script(tmp_path: Path) -> None:
    flist = _write_filelist_project(tmp_path)
    outdir = tmp_path / "syn_out"
    fake_bin = tmp_path / "bin"
    _make_fake_tool(fake_bin, "dc_shell", 'echo DC_FAKE "$@"')

    result = run_script(
        RUN_SYN,
        "--tool",
        "dc_shell",
        "--top",
        "top",
        "-f",
        str(flist),
        "--outdir",
        str(outdir),
        env=_env(fake_bin),
        cwd=tmp_path,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    script = next((outdir / "scr").glob("dc_syn_top_*.tcl")).read_text()
    setup = (outdir / "scr" / ".synopsys_dc.setup").read_text()
    assert f"set_app_var search_path [concat [get_app_var search_path] [list \"{tmp_path / 'rtl' / 'include'}\"]]" in setup
    assert [line for line in script.splitlines() if line.startswith("analyze ")] == [
        f'analyze -format sverilog -define {{FEATURE=1}} "{tmp_path / "rtl" / name}"'
        for name in ("leaf.sv", "common/helper.sv", "top.sv")
    ]


def test_filelist_options_reach_genus_generated_script(tmp_path: Path) -> None:
    flist = _write_filelist_project(tmp_path)
    outdir = tmp_path / "syn_out"
    fake_bin = tmp_path / "bin"
    _make_fake_tool(fake_bin, "genus", 'echo GENUS_FAKE "$@"')

    result = run_script(
        RUN_SYN,
        "--tool",
        "genus",
        "--top",
        "top",
        "-f",
        str(flist),
        "--outdir",
        str(outdir),
        env=_env(fake_bin),
        cwd=tmp_path,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    script = next((outdir / "scr").glob("genus_syn_top_*.tcl")).read_text()
    assert f"set_db init_hdl_search_path [list \"{tmp_path / 'rtl' / 'include'}\"]" in script
    assert [line for line in script.splitlines() if line.startswith("read_hdl ")] == [
        f'read_hdl -sv -define {{FEATURE=1}} "{tmp_path / "rtl" / name}"'
        for name in ("leaf.sv", "common/helper.sv", "top.sv")
    ]


@pytest.mark.parametrize("base", ["project root", "filelist"])
def test_filelist_options_reach_sv2v_and_yosys_script(tmp_path: Path, base: str) -> None:
    flist = _write_filelist_project(tmp_path)
    if base == "filelist":
        flist.write_text(flist.read_text().replace("rtl/", ""))
        (tmp_path / "rtl/nested.f").write_text("../rtl/leaf.sv\n")
    outdir = tmp_path / "syn_out"
    fake_bin = tmp_path / "bin"
    args_file = tmp_path / "sv2v.args"
    _make_fake_tool(
        fake_bin,
        "sv2v",
        'printf "%s\\n" "$@" > "$SV2V_ARGS_FILE"; '
        'for arg in "$@"; do case "$arg" in --write=*) : > "${arg#--write=}" ;; esac; done',
    )
    _make_fake_tool(fake_bin, "yosys", 'echo YOSYS_FAKE "$@"')

    result = run_script(
        RUN_SYN,
        "--tool",
        "yosys",
        "--top",
        "top",
        "-f",
        str(flist),
        "--outdir",
        str(outdir),
        env={**_env(fake_bin), "SV2V_ARGS_FILE": str(args_file)},
        cwd=tmp_path,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    args = args_file.read_text().splitlines()
    assert f"--write={outdir / 'temp' / 'top_sv2v.v'}" in args
    assert ["-I", str(tmp_path / "rtl" / "include")] == args[0:2]
    assert ["-D", "FEATURE=1"] == args[2:4]
    assert [arg for arg in args if arg.endswith(".sv")] == [
        str(tmp_path / "rtl" / name) for name in ("leaf.sv", "common/helper.sv", "top.sv")
    ]
    ys = next((outdir / "scr").glob("synth_top_*.ys")).read_text()
    assert f"read_verilog \"{outdir / 'temp' / 'top_sv2v.v'}\"" in ys


def test_unsupported_filelist_token_fails(tmp_path: Path) -> None:
    (tmp_path / "rtl" / "lib").mkdir(parents=True)
    (tmp_path / "rtl" / "top.sv").write_text("module top; endmodule\n")
    flist = tmp_path / "rtl" / "bad.f"
    flist.write_text("-y rtl/lib\nrtl/top.sv\n")
    fake_bin = tmp_path / "bin"
    _make_fake_tool(fake_bin, "dc_shell", 'echo DC_FAKE "$@"')

    result = run_script(
        RUN_SYN,
        "--tool",
        "dc_shell",
        "--top",
        "top",
        "-f",
        str(flist),
        "--outdir",
        str(tmp_path / "syn_out"),
        env=_env(fake_bin),
        cwd=tmp_path,
        timeout=20,
    )

    assert result.returncode != 0
    assert "take no library search (-y" in result.stderr


def test_wildcard_filelist_token_is_rejected_before_expansion(tmp_path: Path) -> None:
    rtl = tmp_path / "rtl"
    rtl.mkdir()
    (rtl / "top.sv").write_text("module top; endmodule\n")
    flist = rtl / "wild.f"
    flist.write_text("rtl/*.sv\n")
    fake_bin = tmp_path / "bin"
    _make_fake_tool(fake_bin, "dc_shell", 'echo DC_FAKE "$@"')

    result = run_script(
        RUN_SYN,
        "--tool",
        "dc_shell",
        "--top",
        "top",
        "-f",
        str(flist),
        "--outdir",
        str(tmp_path / "syn_out"),
        env=_env(fake_bin),
        cwd=tmp_path,
        timeout=20,
    )

    assert result.returncode != 0
    assert "takes no wildcard: rtl/*.sv" in result.stderr
    assert not list((tmp_path / "syn_out" / "scr").glob("dc_syn_top_*.tcl"))


def test_recursive_filelist_cycle_fails(tmp_path: Path) -> None:
    rtl = tmp_path / "rtl"
    rtl.mkdir()
    first = rtl / "a.f"
    second = rtl / "b.f"
    first.write_text("-f rtl/b.f\n")
    second.write_text("-f rtl/a.f\n")
    fake_bin = tmp_path / "bin"
    _make_fake_tool(fake_bin, "dc_shell", 'echo DC_FAKE "$@"')

    result = run_script(
        RUN_SYN,
        "--tool",
        "dc_shell",
        "--top",
        "top",
        "-f",
        str(first),
        "--outdir",
        str(tmp_path / "syn_out"),
        env=_env(fake_bin),
        cwd=tmp_path,
        timeout=20,
    )

    assert result.returncode != 0
    assert "recursive filelist" in result.stderr


def test_summary_says_which_constraints_were_used(tmp_path: Path) -> None:
    flist = _write_filelist_project(tmp_path)
    fake_bin = tmp_path / "bin"
    _make_fake_tool(fake_bin, "dc_shell", "exit 0")
    (tmp_path / "own.tcl").write_text("exit\n")

    def sdc_line(*options):
        result = run_script(RUN_SYN, "--tool", "dc_shell", "--top", "top", "-f", str(flist), *options,
                            env=_env(fake_bin), cwd=tmp_path, timeout=20)
        assert result.returncode == 0, result.stderr
        line, = [line for line in result.stdout.splitlines() if line.startswith("SDC:")]
        return line

    default = tmp_path / "syn/constraints/design.sdc"
    assert sdc_line() == f"SDC:      MISSING ({default}); timing is unconstrained"
    assert sdc_line("--script", "own.tcl") == f"SDC:      as set in {tmp_path / 'own.tcl'}"
    default.parent.mkdir(parents=True)
    default.write_text("create_clock -period 1 [get_ports clk]\n")
    assert sdc_line() == f"SDC:      {default}"
