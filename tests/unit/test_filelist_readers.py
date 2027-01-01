"""Synthesis and equivalence scripts read a filelist as simulation, lint and CDC do."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, SKILLS_DIR, run_script

TEMPLATES = SKILLS_DIR / "rat-init-project" / "templates"
TOOLS = ("dc_shell", "genus", "lec", "fm_shell")


@pytest.fixture()
def project(tmp_path):
    (tmp_path / "bin").mkdir()
    for name in TOOLS:
        tool = tmp_path / "bin" / name
        tool.write_text("#!/bin/sh\necho RAT_CONFORMAL_EQUIVALENT\n")
        tool.chmod(0o755)
    (tmp_path / "rtl/sub").mkdir(parents=True)
    (tmp_path / "rtl/inc").mkdir()
    for name in ("rtl/top.sv", "rtl/sub/child.sv", "child.sv", "n.v"):
        (tmp_path / name).write_text("module m; endmodule\n")
    return tmp_path


def read(project: Path, tool: str, text: str, **env):
    """The run, and the sources, include directories and macros that the tool gets."""
    (project / "top.f").write_text(text)
    out = project / ("out_" + tool)
    if tool in ("dc_shell", "genus"):
        command = [TEMPLATES / "run_syn.sh", "--allow-unmapped", "--tool", tool, "-f", "top.f"]
    else:
        script = {"lec": "run_conformal.sh", "fm_shell": "run_formality.sh"}[tool]
        command = [TEMPLATES / script, "--rtl", "top.f", "--netlist", "n.v"]
    result = run_script(*command, "--top", "top", "--outdir", out.name, cwd=project, timeout=30,
                        env={"PATH": f"{project / 'bin'}:{os.environ['PATH']}", "RAT_PROJECT_ROOT": "", **env})
    generated = "".join(path.read_text() for path in sorted(out.rglob("*"))
                        if path.suffix in (".tcl", ".do") or path.name == ".synopsys_dc.setup")
    if tool in ("dc_shell", "genus"):
        lines = re.findall(r'^(?:analyze|read_hdl) .*?(?:-define \{(.*)\} )?"(.*)"$', generated, re.M)
        sources = [source for _, source in lines]
        macros = lines[0][0].split() if lines else []
        found = re.search(r"^set_(?:app_var search_path \[concat .*|db init_hdl_search_path )\[list (.*?)\]", generated, re.M)
        includes = re.findall('"(.*?)"', found[1]) if found else []
    else:
        line = re.search(r"^read(?: design -golden|_sverilog).*", generated, re.M)
        words = re.findall('"(.*?)"', line[0]) if line else []
        sources = [word for word in words if word[0] != "+"]
        includes = [word[8:] for word in words if word.startswith("+incdir+")]
        macros = [word[8:] for word in words if word.startswith("+define+")]
    return result, [os.path.relpath(path, project) for path in sources], includes, macros


@pytest.mark.parametrize("tool", TOOLS)
def test_comments_and_macros_are_read_as_in_simulation(project, tool):
    result, sources, includes, macros = read(project, tool, """\
/* old
+define+OLD
rtl/old.sv */
+define+DLY=#5+W=8'h3c // delay and width
+incdir+rtl/inc+rtl/sub  # headers
.//rtl//top.sv rtl/sub/child.sv // DUT
""")
    assert result.returncode == 0, result.stderr
    assert macros == ["DLY=#5", "W=8'h3c"]
    assert includes == [str(project / "rtl/inc"), str(project / "rtl/sub")]
    assert sources == ["rtl/top.sv", "rtl/sub/child.sv"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_nested_list_names_the_files_beside_it(project, tool):
    (project / "rtl/sub/n.f").write_text("child.sv\n")
    result, sources, _, _ = read(project, tool, "-f rtl/sub/n.f\n-frtl/sub/n.f\n${SUB}/child.sv\nrtl/top.sv\n",
                                 SUB="rtl/sub")
    assert result.returncode == 0, result.stderr
    assert sources == ["rtl/sub/child.sv", "rtl/top.sv"]


@pytest.mark.parametrize("tool", TOOLS)
def test_every_macro_of_an_entry_is_defined_with_its_last_value(project, tool):
    result, _, _, macros = read(project, tool, "+define+A=1+B=2\n+define+A=1\n+define+B=3+B=2+C\nrtl/top.sv\n")
    assert result.returncode == 0, result.stderr
    assert macros == ["A=1", "B=2", "C"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_linked_source_is_read_at_its_target(project, tool):
    (project / "links").mkdir()
    (project / "links/top.sv").symlink_to(project / "rtl/top.sv")
    result, sources, _, _ = read(project, tool, "links/top.sv\n")
    assert result.returncode == 0, result.stderr
    assert sources == ["rtl/top.sv"]  # as in simulation: its `include files are searched there


def test_a_macro_that_svlens_would_cut_stops_cdc(project):
    for text, reason in (('+define+U=\\"http://x\\"\nrtl/top.sv\n', "ends a line at //"),
                         ('+define+T="1 + 2"\nrtl/top.sv\n', "a value cannot contain +")):
        (project / "top.f").write_text(text)
        result = run_script(TEMPLATES / "run_cdc.sh", "--tool", "structural", "-f", "top.f", "--outdir", "cdc",
                            cwd=project, timeout=30, env={"RAT_PROJECT_ROOT": str(project)})
        assert result.returncode != 0 and reason in result.stderr


def test_a_macro_with_korean_text_reaches_verilator_unchanged(project):
    (project / "top.f").write_text('+define+T="\\"\uac00 \ub098\\""\nrtl/top.sv\n', encoding="utf-8")
    result = subprocess.run([sys.executable, REPO_ROOT / "scripts/verify_evidence.py", "inputs", "--root", project,
                             "--filelist", "top.f", "--relocate-filelist", project / "out.f"],
                            capture_output=True, text=True, timeout=30)
    assert "\uac00 \ub098" in (project / "out.f").read_text(encoding="utf-8"), result.stderr


@pytest.mark.parametrize("tool", TOOLS)
def test_a_linked_filelist_names_the_files_beside_its_target(project, tool):
    (project / "links").mkdir()
    (project / "links/child.sv").write_text("module other; endmodule\n")
    (project / "rtl/sub/n.f").write_text("child.sv\n")
    (project / "links/n.f").symlink_to(project / "rtl/sub/n.f")
    result, sources, _, _ = read(project, tool, "-f links/n.f\n")
    assert result.returncode == 0, result.stderr
    assert sources == ["rtl/sub/child.sv"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_comment_in_any_encoding_is_ignored(project, tool):
    (project / "n.f").write_bytes(b"rtl/top.sv // caf\xe9 \xc7\xd1\n")
    result, sources, _, _ = read(project, tool, "-f n.f\n")
    assert result.returncode == 0, result.stderr
    assert sources == ["rtl/top.sv"]


@pytest.mark.parametrize("folder", ["my proj", "R&D", "\uc124\uacc4"])
@pytest.mark.parametrize("tool", TOOLS)
def test_the_folder_of_the_project_may_have_any_name(project, tool, folder):
    root = project / folder
    root.mkdir()
    for name in ("bin", "rtl", "n.v"):
        (project / name).rename(root / name)
    (project / "good").symlink_to(root)
    (root / "link.f").symlink_to(root / "list.f")
    (root / "list.f").write_text("+incdir+rtl/inc+.\nrtl/top.sv\n")
    result, sources, _, _ = read(project / "good", tool, "-f link.f\n")
    assert result.returncode == 0, result.stderr
    assert [Path(source).name for source in sources] == ["top.sv"]
    result, sources, _, _ = read(root, tool, "-f link.f\n")
    assert result.returncode == 0, result.stderr
    assert {Path(source).name for source in sources} == {"top.sv"}


@pytest.mark.parametrize("tool", ["lec", "fm_shell"])
def test_an_include_directory_with_a_plus_stops_equivalence(project, tool):
    (project / "rtl/a+b").mkdir()
    result, sources, _, _ = read(project, tool, "-I rtl/a+b\nrtl/top.sv\n")
    assert result.returncode != 0 and not sources and "+incdir+ cannot name" in result.stderr


@pytest.mark.parametrize("tool", ["lec", "fm_shell"])
def test_equivalence_takes_a_relative_project_root(project, tool):
    (project / "top.f").write_text("rtl/top.sv\n")
    script = {"lec": "run_conformal.sh", "fm_shell": "run_formality.sh"}[tool]
    result = run_script(TEMPLATES / script, "--rtl", "top.f", "--netlist", "n.v", "--top", "top", "--outdir", "out",
                        cwd=project.parent, timeout=30, env={"PATH": f"{project / 'bin'}:{os.environ['PATH']}",
                                                             "RAT_PROJECT_ROOT": project.name})
    assert result.returncode == 0, result.stderr


def test_synthesis_takes_a_file_once_from_the_list_and_the_command_line(project):
    (project / "top.f").write_text("./rtl/top.sv\n")
    result = run_script(TEMPLATES / "run_syn.sh", "--allow-unmapped", "--tool", "dc_shell", "--top", "top", "-f", "top.f",
                        "--outdir", "out", "rtl/../rtl/top.sv", cwd=project, timeout=30,
                        env={"PATH": f"{project / 'bin'}:{os.environ['PATH']}", "RAT_PROJECT_ROOT": str(project)})
    assert result.returncode == 0, result.stderr
    assert next((project / "out/scr").glob("*.tcl")).read_text().count("analyze ") == 1


def test_an_old_helper_is_named(project):
    (project / "lib").mkdir()
    for name in ("tool-runner.sh", "python-util.sh"):
        for source in (TEMPLATES / "lib" / name, REPO_ROOT / "hooks/lib" / name):
            if source.is_file():
                (project / "lib" / name).write_text(source.read_text())
    (project / "lib/eda_runner.py").write_text((REPO_ROOT / "scripts/eda_runner.py").read_text())
    for name in ("rat_compat.py", "eda_setup.py", "regression_evidence.py"):
        (project / "lib" / name).write_text((REPO_ROOT / "scripts" / name).read_text())
    helper = (REPO_ROOT / "scripts/verify_evidence.py").read_text()
    (project / "lib/verify_evidence.py").write_text(helper.replace("def flatten(", "def old_flatten(").replace(
        '"flatten": flatten', '"flatten": old_flatten').replace("header_conflicts(", "old_conflicts("))
    for tool in TOOLS:
        result, sources, _, _ = read(project, tool, "rtl/top.sv\n", RAT_RUNTIME_LIB=str(project / "lib/tool-runner.sh"))
        assert result.returncode == 2 and not sources and "update the project templates" in result.stderr, result.stderr


def test_slang_and_svlens_get_the_last_value_of_a_macro(project):
    (project / "bin/slang").write_text("#!/bin/sh\necho SLANG \"$@\"\n")
    (project / "bin/slang").chmod(0o755)
    (project / "top.f").write_text("+define+A=1+B\n+define+A=2\nrtl/top.sv\n")
    env = {"PATH": f"{project / 'bin'}:{os.environ['PATH']}", "RAT_PROJECT_ROOT": str(project)}
    result = run_script(TEMPLATES / "run_lint.sh", "--tool", "slang", "-f", "top.f", "--outdir", "lint", cwd=project,
                        timeout=30, env=env)
    assert re.findall(r"-D(\S+)", re.search("^SLANG.*", result.stdout, re.M)[0]) == ["A=2", "B"], result.stderr
    run_script(TEMPLATES / "run_cdc.sh", "--tool", "structural", "-f", "top.f", "--outdir", "cdc", cwd=project,
               timeout=30, env=env)
    assert (project / "cdc/.rat-inputs.f").read_text().splitlines()[:2] == ["+define+A=2", "+define+B"]


def test_svlens_gets_one_entry_a_line_without_quoting(project):
    (project / "rtl/my inc").mkdir()
    (project / "top.f").write_text('+define+S=\\"a\\"+T="1 << 2"\n-I rtl/inc "+incdir+rtl/my inc"\n-y rtl/sub -v child.sv\nrtl/top.sv\n')
    result = run_script(TEMPLATES / "run_cdc.sh", "--tool", "structural", "-f", "top.f", "--outdir", "cdc", cwd=project,
                        timeout=30, env={"PATH": f"{project / 'bin'}:{os.environ['PATH']}", "RAT_PROJECT_ROOT": str(project)})
    lines = (project / "cdc/.rat-inputs.f").read_text().replace(f"{project}/", "").splitlines()
    assert lines == ['+define+S="a"', "+define+T=1 << 2", "+incdir+rtl/inc", "+incdir+rtl/my inc", "+incdir+rtl/sub",
                     "-y rtl/sub", "child.sv", "rtl/top.sv"], result.stderr


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("text, reason", [
    ("rtl/typo.sv\nrtl/top.sv\n", "rtl/typo.sv"),
    ("-f typo.f\nrtl/top.sv\n", "typo.f"),
    ("rtl/top.sv\n-f\n", "-f needs a path"),
    ("rtl/*.sv\n", "wildcard"),
    ("-y rtl/sub\nrtl/top.sv\n", "-y"),
    ("-v rtl/sub/child.sv\nrtl/top.sv\n", "-v"),
    ("+libext+.sv\nrtl/top.sv\n", "+libext+.sv"),
    ("-f top.f\n", "recursive filelist"),
    ("+define+CHECK//note\nrtl/top.sv\n", "put a space before the comment"),
    ("+define+2ND=1\nrtl/top.sv\n", "2ND=1"),
    ('+define+S=\\"a;b\\"\nrtl/top.sv\n', "S="),
    ("// nothing\n", "No source files"),
    ("rtl/top.sv rtl\n", "not a source file"),
    ("+define+W=1\0002\nrtl/top.sv\n", "control character"),
    ("/* open\nrtl/top.sv\n", "/*"),
])
def test_an_entry_that_cannot_be_used_stops_before_the_tool(project, tool, text, reason):
    result, sources, _, _ = read(project, tool, text)
    assert result.returncode != 0 and not sources
    assert reason in result.stderr and "Traceback" not in result.stderr


def test_no_script_has_its_own_filelist_reader():
    for script in sorted(TEMPLATES.glob("run_*.sh")) + [REPO_ROOT / "scripts/run_sim.sh"]:
        assert not re.search(r"%%(?://|#)\*", script.read_text()), script.name


NOTE = ('WARNING: by default, `include "defs.vh" in rtl/top.sv is a different file for different tools: '
        "inc/defs.vh for Icarus, Verilator; rtl/defs.vh for slang, sv2v, Yosys and svlens. ")


@pytest.mark.parametrize("tool", TOOLS)
def test_a_header_that_tools_find_in_different_places_is_named(project, tool):
    (project / "inc").mkdir()
    (project / "rtl/top.sv").write_text('`include "defs.vh"\nmodule top; endmodule\n')
    (project / "rtl/defs.vh").write_text("`define W 8\n")
    (project / "inc/defs.vh").write_text("`define W 9\n")
    result, sources, _, _ = read(project, tool, "+incdir+inc\nrtl/top.sv\n")
    assert result.returncode == 0 and sources == ["rtl/top.sv"] and result.stderr.count(NOTE) == 1, result.stderr
    (project / "inc/defs.vh").write_text("`define W 8\n")
    assert "WARNING: by default" not in read(project, tool, "+incdir+inc\nrtl/top.sv\n")[0].stderr


def test_synthesis_checks_the_headers_of_command_line_files(project):
    (project / "inc").mkdir()
    (project / "rtl/top.sv").write_text('`include "defs.vh"\nmodule top; endmodule\n')
    (project / "rtl/defs.vh").write_text("`define W 8\n")
    (project / "inc/defs.vh").write_text("`define W 9\n")
    (project / "top.f").write_text("+incdir+inc\nchild.sv\n")
    result = run_script(TEMPLATES / "run_syn.sh", "--allow-unmapped", "--tool", "dc_shell", "--top", "top", "-f", "top.f",
                        "--outdir", "out", "rtl/top.sv", cwd=project, timeout=30,
                        env={"PATH": f"{project / 'bin'}:{os.environ['PATH']}", "RAT_PROJECT_ROOT": str(project)})
    assert result.returncode == 0 and NOTE in result.stderr, result.stderr
    assert next((project / "out/scr").glob("*.tcl")).read_text().count("analyze ") == 2


def test_lint_names_a_header_that_tools_find_in_different_places(project):
    (project / "bin/slang").write_text("#!/bin/sh\n")
    (project / "bin/slang").chmod(0o755)
    (project / "inc").mkdir()
    (project / "rtl/top.sv").write_text('`include "defs.vh"\nmodule top; endmodule\n')
    (project / "rtl/defs.vh").write_text("`define W 8\n")
    (project / "inc/defs.vh").write_text("`define W 9\n")
    (project / "top.f").write_text("+incdir+inc\nrtl/top.sv\n")
    result = run_script(TEMPLATES / "run_lint.sh", "--tool", "slang", "-f", "top.f", "--outdir", "lint", cwd=project,
                        timeout=30, env={"PATH": f"{project / 'bin'}:{os.environ['PATH']}", "RAT_PROJECT_ROOT": str(project)})
    assert result.returncode == 0 and NOTE in result.stderr, result.stdout + result.stderr


def test_synthesis_names_a_header_that_only_simulation_gets_from_the_settings(project):
    (project / "inc").mkdir()
    (project / "rtl/top.sv").write_text('`include "defs.vh"\nmodule top; endmodule\n')
    (project / "rtl/defs.vh").write_text("`define W 8\n")
    (project / "inc/defs.vh").write_text("`define W 9\n")
    settings = project / "rat_config.json"
    settings.write_text('{"verification": {"include_dirs": ["missing", "inc"]}}')
    helper = [sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "flatten", "--root", str(project)]
    (project / "top.f").write_text("rtl/top.sv\n")
    result = subprocess.run([*helper, "--filelist", "top.f"], capture_output=True, text=True)
    assert result.returncode == 0 and NOTE in result.stderr and "includes" not in result.stdout
    settings.write_text("{")
    assert subprocess.run([*helper, "--filelist", "top.f"], capture_output=True).returncode == 0
