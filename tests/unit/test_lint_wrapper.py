"""One lint path: exit status, counts and prompts that agree with the tools.

The stand-in tools print the diagnostics the real ones print, so these checks run
without an EDA install. tests/integration/test_lint_live.py uses the real tools.
"""
import json
import os
import re
import shutil
import subprocess

import pytest

from tests.conftest import REPO_ROOT, SKILLS_DIR, run_script

TEMPLATES = SKILLS_DIR / "rat-init-project" / "templates"
RUN_LINT = TEMPLATES / "run_lint.sh"
CLEAN = {
    "verilator": "exit 0",
    "verible-verilog-lint": "exit 0",
    "slang": "echo 'Build succeeded: 0 errors, 0 warnings'",
}
SYNTAX_ERROR = """echo "%Error: rtl/m.sv:3:1: syntax error, unexpected endmodule, expecting ';'"
echo '%Error: Cannot continue'; echo '%Error: Exiting due to 1 error(s)'; exit 1"""


def fake_tools(tmp_path, **bodies):
    """Put a stand-in for every linter on PATH; None configures a missing binary."""
    folder = tmp_path / "bin"
    folder.mkdir()
    config = {"execution": {"backend": "local"}, "tools": {"lint": {}}}
    for name, body in {**CLEAN, **bodies}.items():
        if body is None:
            config["tools"]["lint"][name] = {"path": str(tmp_path / "missing" / name)}
            continue
        tool = folder / name
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$0.args"\n' + body + "\n")
        tool.chmod(0o755)
    (tmp_path / "rat_config.json").write_text(json.dumps(config))
    return {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}


def lint(tmp_path, tool, env, *args):
    source = tmp_path / "rtl" / "m.sv"
    source.parent.mkdir(exist_ok=True)
    source.write_text("module m; endmodule\n")
    return run_script(RUN_LINT, "--tool", tool, "--outdir", "out", *args, "rtl/m.sv", env=env, cwd=tmp_path)


def counts(result):
    return tuple(int(re.search(rf"^{name}: +(\d+)$", result.stdout, re.M)[1]) for name in ("Errors", "Warnings"))


@pytest.mark.parametrize(("tool", "binary", "body", "status", "expected"), [
    ("slang", "slang", CLEAN["slang"], 0, (0, 0)),
    ("slang", "slang", """echo 'rtl/error.sv:2:19: error: implicit conversion truncates [-Wwidth-trunc]'
echo '  assign o_error = warning_i;'
echo "rtl/error.sv:9:3: warning: unused error port 'i_warning' [-Wunused-port]"
echo 'rtl/error.sv:1:1: note: warning declared here'
echo 'Build failed: 1 error, 1 warning'; exit 5""", 5, (1, 1)),
    ("verilator", "verilator", SYNTAX_ERROR, 1, (1, 0)),
    ("verilator", "verilator", """echo '%Warning-WIDTHTRUNC: rtl/m.sv:2:3: Operator ASSIGNW expects 4 bits'
echo '                ... For warning description see https://verilator.org/warn/WIDTHTRUNC'
echo '                ... Use "/* verilator lint_off WIDTHTRUNC */" to disable this message.'
echo '%Error: Exiting due to 1 warning(s)'; exit 1""", 1, (0, 1)),
    ("verible", "verible-verilog-lint", """echo 'rtl/m.sv:1:9-12: Remove trailing spaces. [Style: trailing-spaces] [no-trailing-spaces]'
echo 'rtl/m.sv:3:1-9: syntax error at token "endmodule"'; exit 1""", 1, (1, 1)),
])
def test_summary_counts_diagnostics_not_words(tmp_path, tool, binary, body, status, expected):
    result = lint(tmp_path, tool, fake_tools(tmp_path, **{binary: body}))
    assert result.returncode == status, result.stdout + result.stderr
    assert counts(result) == expected, result.stdout
    assert ("Result:   PASS" if status == 0 else "Result:   FAIL") in result.stdout


def test_missing_tool_is_not_run_instead_of_clean(tmp_path):
    result = lint(tmp_path, "slang", fake_tools(tmp_path, slang=None))
    assert result.returncode == 127
    assert "Result:   NOT RUN" in result.stdout
    assert "Errors:   0" not in result.stdout


def docker_only(tmp_path, body):
    """slang is not installed, so the runner falls back to this stand-in docker."""
    env = fake_tools(tmp_path, slang=None, docker=body)
    config = json.loads((tmp_path / "rat_config.json").read_text())
    config["execution"]["backend"] = "auto"
    (tmp_path / "rat_config.json").write_text(json.dumps(config))
    return env


@pytest.mark.parametrize(("docker", "status", "result_line"), [
    # Docker 29 returns 1 when its daemon is stopped; older versions return 125.
    ("echo 'failed to connect to the docker API at unix:///docker.sock' >&2; exit 1", 127, "NOT RUN"),
    ("echo 'permission denied while trying to connect' >&2; exit 1", 127, "NOT RUN"),
    ("[ $1 = ps ] || exit 125", 127, "NOT RUN"),
    # The container ran slang, so its status is a lint result.
    ("[ $1 = ps ] || { echo 'rtl/m.sv:1:1: error: bad'; exit 1; }", 1, "FAIL"),
], ids=["daemon-stopped", "no-permission", "no-image", "slang-found-an-error"])
def test_docker_that_cannot_start_the_tool_is_not_run(tmp_path, docker, status, result_line):
    result = lint(tmp_path, "slang", docker_only(tmp_path, docker))
    assert result.returncode == status, result.stdout + result.stderr
    assert f"Result:   {result_line}" in result.stdout


def test_installed_tool_never_asks_docker(tmp_path):
    env = fake_tools(tmp_path, verilator=SYNTAX_ERROR, docker="exit 1")
    assert lint(tmp_path, "verilator", env).returncode == 1
    assert not (tmp_path / "bin/docker.args").exists()


@pytest.mark.parametrize("backend", ["local", "auto"])
@pytest.mark.parametrize("body", [SYNTAX_ERROR, SYNTAX_ERROR.replace("exit 1", "exit 126"), "echo 'internal error'; exit 1"],
                         ids=["defect", "defect-126", "crash"])
def test_site_setup_that_does_not_answer_again_keeps_the_failure(tmp_path, backend, body):
    """After a failure the setup is asked once more, under a short limit; no answer is not 'never ran'."""
    env = fake_tools(tmp_path, verilator=body, docker="exit 1")
    config = json.loads((tmp_path / "rat_config.json").read_text())
    config["execution"]["backend"] = backend
    config["tools"]["lint"]["verilator"] = {  # the second setup fails, like one that runs into the limit
        "path": str(tmp_path / "bin/verilator"), "env_source": f"mkdir '{tmp_path}/setup-done' 2>/dev/null"}
    (tmp_path / "rat_config.json").write_text(json.dumps(config))
    result = lint(tmp_path, "verilator", env)
    assert result.returncode not in (0, 127), result.stdout + result.stderr
    assert "Result:   FAIL" in result.stdout
    assert not (tmp_path / "bin/docker.args").exists()


def test_broken_installed_tool_is_a_failure(tmp_path):
    result = lint(tmp_path, "verilator", fake_tools(tmp_path, verilator="echo 'perl: not found'; exit 127"))
    assert result.returncode == 1
    assert "Result:   FAIL" in result.stdout


def test_verilator_counts_are_not_cut_off(tmp_path):
    assert lint(tmp_path, "verilator", fake_tools(tmp_path)).returncode == 0
    assert "--error-limit\n0\n" in (tmp_path / "bin/verilator.args").read_text()


def test_rtl_mode_ignores_folders_above_the_project(tmp_path):
    env = fake_tools(tmp_path)
    project = tmp_path / "rtl" / "p"
    for folder, mode in (("sim", "Mode: TB"), ("rtl", "Mode: RTL strict"), ("ip/rtl", "Mode: RTL strict")):
        source = project / folder / "m.sv"
        source.parent.mkdir(parents=True)
        source.write_text("module m; endmodule\n")
        result = run_script(RUN_LINT, "--tool", "slang", "--outdir", "out", f"{folder}/m.sv", env=env, cwd=project)
        assert result.returncode == 0 and mode in result.stdout, result.stdout + result.stderr


def test_slang_defect_errors_and_opt_out(tmp_path):
    env = fake_tools(tmp_path)
    argv = tmp_path / "bin/slang.args"
    checks = ["inferred-latch", "width-trunc", "unassigned-variable", "static-init-value"]
    assert lint(tmp_path, "slang", env).returncode == 0
    assert [a[8:] for a in argv.read_text().split() if a.startswith("-Werror=")] == checks
    assert "color" not in argv.read_text()

    relaxed = lint(tmp_path, "slang", env, "--no-error", "width-trunc,static-init-value")
    assert relaxed.returncode == 0
    assert [a[8:] for a in argv.read_text().split() if a.startswith("-Werror=")] == checks[0:1] + checks[2:3]
    assert "width-trunc" in relaxed.stdout  # the relaxed gate stays visible

    typo = lint(tmp_path, "slang", env, "--no-error", "width-truncate")
    assert typo.returncode != 0 and "width-truncate" in typo.stderr


def test_slang_without_a_check_reports_it_and_still_lints(tmp_path):
    result = lint(tmp_path, "slang", fake_tools(tmp_path, slang="""
echo "warning: unknown warning option '-Werror=static-init-value' [-Wunknown-warning-option]"
echo 'Build succeeded: 0 errors, 1 warning'"""))
    assert result.returncode == 0
    assert re.search(r"NOTE: .*does not know.*static-init-value", result.stdout)


def make_lint(tmp_path, env, *args):
    for source, target in ((TEMPLATES / "Makefile", "Makefile"), (RUN_LINT, "lint/scripts/run_lint.sh")):
        (tmp_path / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, tmp_path / target)
    (tmp_path / "lint/scripts/run_lint.sh").chmod(0o755)
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/m.sv").write_text("module m; endmodule\n")
    (tmp_path / "rtl/filelist_top.f").write_text("rtl/m.sv\n")
    env = {**os.environ, **env, "RAT_RUNTIME_LIB": str(TEMPLATES / "lib/tool-runner.sh")}
    return subprocess.run(["make", "lint", *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)


STYLE = "echo 'rtl/m.sv:1:9: Remove trailing spaces. [Style: trailing-spaces] [no-trailing-spaces]'; exit 1"


@pytest.mark.parametrize(("tools", "passes", "line"), [
    ({}, True, "lint: PASS"),
    ({"verible-verilog-lint": STYLE}, True, "advisory findings: verible"),
    ({"verilator": SYNTAX_ERROR}, False, "lint: FAIL (verilator)"),
    ({"slang": "echo 'rtl/m.sv:2:3: error: latch [-Winferred-latch]'; exit 5"}, False, "lint: FAIL (slang)"),
    ({"slang": None}, True, "not run: slang"),
    ({"slang": None, "verilator": None}, False, "lint: FAIL (neither verilator nor slang ran)"),
])
def test_make_lint_status(tmp_path, tools, passes, line):
    result = make_lint(tmp_path, fake_tools(tmp_path, **tools))
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    assert line in result.stdout
    for heading in ("Verilator", "Verible", "slang"):  # a failure does not hide the later tools
        assert f"=== {heading} Lint ===" in result.stdout


LATCH = "echo 'rtl/m.sv:2:3: error: latch [-Winferred-latch]'; exit 5"


@pytest.mark.parametrize(("tools", "status", "line"), [
    ({}, 0, "lint: PASS (verilator slang)"),
    ({"verilator": SYNTAX_ERROR}, 1, "lint: FAIL (verilator)"),
    ({"slang": LATCH}, 1, "lint: FAIL (slang)"),
    ({"slang": None}, 0, "lint: PASS (verilator); not run: slang"),
    ({"slang": None, "verilator": LATCH}, 1, "lint: FAIL (verilator); not run: slang"),
    ({"slang": None, "verilator": None}, 127, "lint: NOT RUN (neither verilator nor slang is available)"),
])
def test_both_engines_give_one_result(tmp_path, tools, status, line):
    result = lint(tmp_path, "both", fake_tools(tmp_path, **tools), "--no-error", "width-trunc")
    assert (result.returncode, result.stdout.splitlines()[-1]) == (status, line), result.stdout + result.stderr
    # A failure of the first engine does not hide the findings of the second.
    assert "=== Verilator Lint ===" in result.stdout and "=== slang Lint ===" in result.stdout


def test_both_engines_share_an_experiment(tmp_path):
    """Only bash 4 and later show a lock that the engines cannot take; macOS has 3.2."""
    env = {**fake_tools(tmp_path), "RAT_EXPERIMENT_ID": "five"}
    result = lint(tmp_path, "both", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1] == "lint: PASS (verilator slang)"


@pytest.mark.parametrize("option", ["--tool", "--top", "-f", "--no-error"])
def test_an_option_without_a_value_is_an_error(tmp_path, option):
    result = subprocess.run(["/bin/bash", str(RUN_LINT), "rtl/m.sv", option], cwd=tmp_path,
                            env={**os.environ, **fake_tools(tmp_path)}, capture_output=True, text=True, timeout=60)
    assert result.returncode == 64 and f"{option} needs a value" in result.stderr


def test_the_preference_names_one_tool(tmp_path):
    env = fake_tools(tmp_path)
    (tmp_path / "rat_config.json").write_text('{"preferences": {"lint": "both"}}')
    result = lint(tmp_path, "auto", env)
    assert result.returncode == 64 and "use --tool both" in result.stderr


def test_both_engines_stop_once_on_a_usage_error(tmp_path):
    result = lint(tmp_path, "both", fake_tools(tmp_path), "-f", "rtl/nofile.f")
    assert result.returncode == 64 and result.stderr.count("nofile.f") == 1, result.stderr


def test_make_lint_does_not_blame_a_tool_that_never_ran(tmp_path):
    env = fake_tools(tmp_path)
    result = make_lint(tmp_path, env, "FILELIST=rtl/nofile.f")
    assert result.returncode != 0
    assert "nofile.f" in result.stderr
    assert "lint: could not start verilator" in result.stdout
    assert "FAIL" not in result.stdout and "findings" not in result.stdout
    assert not (tmp_path / "bin/verilator.args").exists()

    spaced = tmp_path / "sp ace"
    spaced.mkdir()
    result = make_lint(spaced, env)
    assert result.returncode != 0 and "lint: could not start verilator" in result.stdout
    assert result.stderr.count("shell-unsafe") == 1


def test_make_lint_fails_when_a_gating_tool_is_broken(tmp_path):
    result = make_lint(tmp_path, fake_tools(tmp_path, verilator="exit 127"))
    assert result.returncode != 0
    assert "lint: FAIL (verilator)" in result.stdout


def test_make_lint_without_top_accepts_several_roots(tmp_path):
    assert make_lint(tmp_path, fake_tools(tmp_path)).returncode == 0
    assert "-Wno-MULTITOP" in (tmp_path / "bin/verilator.args").read_text()


def test_make_lint_passes_the_opt_out(tmp_path):
    assert make_lint(tmp_path, fake_tools(tmp_path), "LINT_NO_ERROR=width-trunc").returncode == 0
    argv = (tmp_path / "bin/slang.args").read_text()
    assert "-Werror=inferred-latch" in argv and "-Werror=width-trunc" not in argv


# A per-file run cannot see the packages and include paths of the module, so it fails
# on correct RTL. Only commands that name a source are rejected; "-Wall clean" is not.
# A pipe hides the status of the linter.
PER_FILE_LINT = re.compile(r"(?:verilator[^\n`]*--lint-only|\bslang |verible-verilog-lint )[^\n`]*\.sv\b"
                           r"|make lint MODULE=|slang --lint-only|(?:--lint-only|run_lint\.sh)[^\n`]*\|")


@pytest.mark.parametrize("path", [
    REPO_ROOT / "agents/rtl-coder.md",
    REPO_ROOT / "agents/p4s-refactor-orchestrator.md",
    REPO_ROOT / "agents/p4-block-worker.md",
    TEMPLATES / "guides/rtl-guide.md",
    TEMPLATES / "rules/rtl-verification-gate.md",
    REPO_ROOT / "agents/eda-runner.md",
    REPO_ROOT / "agents/integration-verifier.md",
    SKILLS_DIR / "rtl-ip-instantiate/SKILL.md",
], ids=lambda path: path.name)
def test_lint_commands_use_the_filelist_wrapper(path):
    text = path.read_text()
    assert not PER_FILE_LINT.findall(text)
    assert re.search(r"run_lint\.sh --tool (?:auto|both) --top \S+ -f rtl/filelist_", text)


@pytest.mark.parametrize("command", [
    "verilator --lint-only -Wall rtl/*/*.sv 2>&1 | grep WIDTH", "slang rtl/*/*.sv --top <top>", "slang -Wall rtl/a.sv",
    "verible-verilog-lint rtl/a.sv && slang rtl/a.sv", "lint/scripts/run_lint.sh --tool both -f rtl/a.f | grep WIDTH",
])
def test_the_prompt_scan_finds_direct_lint_commands(command):
    assert PER_FILE_LINT.search(command)


SIM_COMMAND = re.compile(r"run_sim\.sh --sim (?:[^`]|\\`)*?(?=`|\n\n|\n[({A-Z]|\n- |\. )")


every_prompt = pytest.mark.parametrize("path", [
    *sorted((REPO_ROOT / "agents").glob("*.md")), *sorted(SKILLS_DIR.glob("*/SKILL.md")), TEMPLATES / "guides/sim-guide.md",
], ids=lambda path: f"{path.parent.name}/{path.name}")


@every_prompt
def test_simulation_commands_pass_a_filelist_and_not_its_sources(path):
    """The sources of a module need its packages, and a source that is also in the filelist is a duplicate."""
    for command in SIM_COMMAND.findall(path.read_text()):
        if "--top" in command:  # "run_sim.sh --sim auto" in prose names the tool only
            assert re.search(r"(?:-f|--filelist) \S*filelist", command), command
            assert not re.search(r"\srtl/\S+\.sv\b", command), command
            assert re.search(r"\.sv\b|tb_file", command), command
        assert "--dpi" not in command or "--sim auto" not in command, command  # auto can pick Icarus, which has no DPI-C


@every_prompt
def test_prompts_use_the_wrappers_and_their_waveform(path):
    text = path.read_text()
    assert "verilator --lint-only -Wall" not in text
    assert not re.search(r"(?:verilator --binary|iverilog)[^\n`]*\brtl/\S*\.sv\b", text)
    assert not re.search(r"make sim(?:_(?!example|regression)\w+)?\b(?! TOP=)[ `]", text)
    for line in text.splitlines():
        assert "--trace-fst" not in line or re.search("--tool-args|EXTRA_ARGS", line), line
    traced = {f"{command[2]}/{command[1]}.vcd" for command in
              re.finditer(r"run_sim\.sh --sim \S+ --top (\S+)[\s\\]+--outdir (\S+)[\s\\]+--trace", text)}
    if traced:
        assert set(re.findall(r"\bsim/\S+\.vcd\b", text)) <= traced


def test_lint_policy_gates_on_the_result_not_on_the_error_count():
    """Verilator -Wall findings count as warnings, so a failing lint has errors == 0."""
    text = (REPO_ROOT / "agents/lint-checker.md").read_text()
    assert "Gate decision is based on normalized `Result: PASS` with exit status 0" in text
    assert "--no-error" in text
