"""Tests for run_sim.sh — Argument parsing and validation."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import SCRIPTS_DIR, run_script

RUN_SIM = SCRIPTS_DIR / "run_sim.sh"

# Like the real tool: only --binary lists a generated main, and the harness path also runs make.
FAKE_VERILATOR = r"""#!/bin/sh
if [ "$1" = --version ]; then echo "Verilator $FAKE_VERSION"; exit 0; fi
mkdir -p vlt
classes=vlt/Vtb_classes.mk
: > "$classes"
[ "$1" != --binary ] || echo "  Vtb__main \\" > "$classes"
printf 'all:\n\t@:\n' > vlt/Vtb.mk
cp "$FAKE_BENCH" vlt/tb
chmod +x vlt/tb
"""


class TestRunSimValidation:
    """Tests for run_sim.sh argument validation."""

    def test_missing_top_exits_error(self):
        result = run_script(RUN_SIM, "dummy.sv")
        assert result.returncode == 1
        assert "--top" in result.stderr

    def test_no_sources_exits_error(self):
        result = run_script(RUN_SIM, "--top", "tb_module")
        assert result.returncode == 1
        assert "No source files" in result.stderr

    def test_unknown_option_exits_error(self):
        result = run_script(RUN_SIM, "--invalid-flag", "--top", "tb_module", "dummy.sv")
        assert result.returncode == 1
        assert "Unknown option" in result.stderr

    def test_help_flag(self):
        result = run_script(RUN_SIM, "--help")
        assert result.returncode == 0
        assert "Usage:" in result.stdout

    def test_legacy_verilator_diagnoses_timed_sv_before_compiling(self, tmp_path):
        tool = tmp_path / "site_verilator"
        calls = tmp_path / "calls"
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$VLT_CALLS"\necho "Verilator 4.038"\n')
        tool.chmod(0o755)
        (tmp_path / "rat_config.json").write_text(json.dumps({
            "execution": {"backend": "local"}, "tools": {"simulators": {"verilator": {"path": str(tool)}}}}))
        (tmp_path / "tb.sv").write_text("module tb; initial #1 $finish; endmodule\n")
        result = run_script(RUN_SIM, "--sim", "verilator", "--top", "tb", "tb.sv",
                            cwd=tmp_path, env={"VLT_CALLS": str(calls)})
        assert result.returncode != 0
        assert "--sim iverilog" in result.stderr and "--cpp-harness" in result.stderr
        assert calls.read_text().splitlines() == ["--version"]

    def test_unsupported_simulator(self, tmp_path):
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        result = run_script(RUN_SIM, "--sim", "nonexistent_sim", "--top", "dummy", str(sv))
        assert result.returncode == 1
        assert "Unsupported simulator" in result.stderr

    def test_missing_filelist_exits_error(self):
        result = run_script(
            RUN_SIM, "--top", "tb_module", "--filelist", "/nonexistent/filelist.f"
        )
        assert result.returncode == 1
        assert "Filelist not found" in result.stderr

    def test_run_only_skips_source_requirement(self, tmp_path):
        """--run-only should not require source files."""
        # Will fail at simulator execution, but should pass argument validation
        result = run_script(RUN_SIM, "--top", "tb_module", "--run-only", "--sim", "iverilog")
        # Should get past validation (no "No source files" error)
        assert "No source files" not in result.stderr


class TestRunSimOutputDir:
    """Tests for output directory creation."""

    def test_outdir_created(self, tmp_path):
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        outdir = tmp_path / "build_output"
        # Will fail at compile (iverilog may not be installed), but outdir should be created
        run_script(
            RUN_SIM, "--top", "dummy", "--outdir", str(outdir),
            "--compile-only", str(sv)
        )
        assert outdir.exists()


class TestRunSimFilelist:
    """Tests for filelist processing."""

    def test_filelist_with_incdir(self, tmp_path):
        """iverilog should convert +incdir+ to -I."""
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        flist = tmp_path / "filelist.f"
        flist.write_text(f"+incdir+{tmp_path}/include\n{sv}\n")

        # Use --verbose to see the command, compile-only to avoid running
        result = run_script(
            RUN_SIM, "--top", "dummy", "--filelist", str(flist),
            "--compile-only", "--verbose"
        )
        # The -I flag should appear in the verbose compile command output
        assert f"-I{tmp_path}/include" in result.stdout or result.returncode != 0

    def test_filelist_comments_stripped(self, tmp_path):
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        flist = tmp_path / "filelist.f"
        flist.write_text(f"// This is a comment\n{sv}\n// Another comment\n")

        result = run_script(
            RUN_SIM, "--top", "dummy", "--filelist", str(flist), "--compile-only"
        )
        # Should not error on comment lines
        assert "comment" not in result.stderr.lower()


class TestRunSimDefinesAndParams:
    """Tests for define and param flag generation."""

    def test_multiple_defines(self, tmp_path):
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        result = run_script(
            RUN_SIM, "--top", "dummy", "--compile-only", "--verbose",
            "--define", "FOO=1", "--define", "BAR=2", str(sv),
        )
        # Both -DFOO=1 and -DBAR=2 should appear in the compile command
        assert "-DFOO=1" in result.stdout
        assert "-DBAR=2" in result.stdout

    def test_param_flag_iverilog(self, tmp_path):
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "dummy", "--compile-only",
            "--verbose", "--param", "WIDTH=8", str(sv),
        )
        # iverilog param format: -Pdummy.WIDTH=8
        assert "-Pdummy.WIDTH=8" in result.stdout

    def test_header_shown(self, tmp_path):
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "dummy",
            "--compile-only", str(sv),
        )
        assert "run_sim.sh" in result.stdout
        assert "iverilog" in result.stdout
        assert "dummy" in result.stdout


class TestRunSimCompileOnly:
    """Tests for --compile-only mode."""

    def test_compile_only_does_not_run(self, tmp_path):
        sv = tmp_path / "dummy.sv"
        sv.write_text("module dummy; endmodule")
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "dummy",
            "--compile-only", str(sv),
        )
        # Should NOT show "--- Run ---" section
        assert "--- Run ---" not in result.stdout


class TestVerilatorDefaults:
    """A run with registers at 1 looks for missing resets; the normal run alone gives the result."""

    # $@ of each start goes to calls.txt, outside the log that the evidence reads.
    PASSES = 'echo RAT_SIM_PASS'
    NEEDS_ZERO = 'case "$*" in *rand+reset+1*) echo "%Error: tb.sv:9: busy after reset"; exit 134 ;; esac; echo RAT_SIM_PASS'

    def simulate(self, root, *args, bench=PASSES, version="5.002", wrapper=(), env=None, **kwargs):
        tool = root / "bin/verilator"
        tool.parent.mkdir(exist_ok=True)
        tool.write_text(FAKE_VERILATOR)
        tool.chmod(0o755)
        (root / "bench").write_text(f'#!/bin/sh\necho "$*" >> "{root}/calls.txt"\necho last > out.txt\n{bench}\n')
        (root / "calls.txt").write_text("")
        (root / "tb.sv").write_text("module tb; endmodule\n")
        (root / "main.cpp").write_text("int main() { return 0; }\n")
        result = subprocess.run(
            [*wrapper, "bash", str(RUN_SIM), "--sim", "verilator", "--top", "tb", *args], cwd=root,
            capture_output=True, text=True, timeout=60, env={
                **os.environ, "FAKE_VERSION": version, "FAKE_BENCH": str(root / "bench"),
                "PATH": f"{tool.parent}{os.pathsep}{os.environ['PATH']}", **(env or {})}, **kwargs)
        return result, [" ".join(line.split()) for line in (root / "calls.txt").read_text().splitlines()]

    def test_result_comes_from_the_unchanged_run(self, tmp_path):
        result, calls = self.simulate(tmp_path, "--seed", "7", "tb.sv", bench=self.NEEDS_ZERO)
        assert result.returncode == 0, result.stdout + result.stderr
        # The normal run goes last, so the files that remain are its own.
        assert calls == ["+verilator+seed+7 +verilator+rand+reset+1 +verilator+noassert",
                         "+verilator+seed+7 +verilator+noassert", "+verilator+seed+7"]
        assert result.stdout.count("WARNING: possible missing reset") == 1
        log, = re.findall(r"See (\S+_from_ones\.log)", result.stdout)
        assert "busy after reset" in Path(log).read_text()
        evidence, = re.findall(r"evidence=(.*)", result.stdout)
        record = json.loads(Path(evidence).read_text())
        assert (record["verdict"], record["runtime_args"], record["seeds"]) == ("PASS", "", ["7"])
        for text in (result.stdout, Path(record["runtime_log"]["path"]).read_text()):
            assert "busy after reset" not in text and "%Error" not in text  # verify-run reads this output
        replay = (tmp_path / "sim/build/replay/run_verilator_replay_latest.sh").read_text()
        assert "rand+reset" not in replay

    def test_no_warning_without_a_difference(self, tmp_path):
        result, calls = self.simulate(tmp_path, "tb.sv")
        assert result.returncode == 0 and len(calls) == 2
        assert "missing reset" not in result.stdout
        result, _ = self.simulate(tmp_path, "tb.sv", bench="echo FAILED; exit 1")
        assert result.returncode != 0 and "verdict=FAIL" in result.stdout
        assert "missing reset" not in result.stdout

    FROM_ONES = 'case "$*" in *rand+reset+1*) %s ;; esac; echo RAT_SIM_PASS'

    @pytest.mark.parametrize("symptom", ["echo RAT_TIMEOUT; exit 1", "echo 1 mismatches; exit 0"])
    def test_a_hang_or_a_quiet_mismatch_is_reported_too(self, tmp_path, symptom):
        result, _ = self.simulate(tmp_path, "tb.sv", bench=self.FROM_ONES % symptom)
        assert "verdict=PASS" in result.stdout and "possible missing reset" in result.stdout

    @pytest.mark.parametrize("bench", [
        # assert(randomize()) does nothing with the assertions off.
        'case "$*" in *noassert*) echo "%Error: bad stimulus"; exit 1 ;; esac; echo RAT_SIM_PASS',
        # The normal run is a FAIL that exits 0.
        FROM_ONES % "exit 1" + '; case "$*" in *noassert*) ;; *) echo "[FAIL] sum" ;; esac',
        # The bench reads its input from a pipe; an extra run must not take it.
        'case "$*" in *rand+reset*) cat; esac; echo RAT_SIM_PASS; case "$*" in "") test "$(cat)" = abc ;; esac',
    ], ids=["needs-assertions", "fails-anyway", "reads-stdin"])
    def test_other_causes_are_not_reported_as_a_missing_reset(self, tmp_path, bench):
        result, _ = self.simulate(tmp_path, "tb.sv", bench=bench, input="abc")
        assert "missing reset" not in result.stdout
        assert ("verdict=PASS" in result.stdout) == ("[FAIL]" not in bench), result.stdout + result.stderr

    def test_a_slow_extra_run_ends_early_and_keeps_an_outer_runner_alive(self, tmp_path):
        config = tmp_path / "rat_config.json"
        config.write_text(json.dumps({"execution": {"stall_seconds": 3}}))
        outer = (sys.executable, str(SCRIPTS_DIR / "eda_runner.py"), "run", "--root", str(tmp_path),
                 "--timeout", "50", "--")
        result, calls = self.simulate(tmp_path, "tb.sv", bench=self.FROM_ONES % "exec sleep 40",
                                      wrapper=outer, env={"RAT_TOOL_TIMEOUT_SECONDS": "5"})
        assert result.returncode == 0 and "verdict=PASS" in result.stdout, result.stdout + result.stderr
        assert "Missing resets not checked" in result.stdout and len(calls) == 2

    @pytest.mark.parametrize("args", [
        ("--sim-args", "+verilator+rand+reset+0"), ("--sim-args", "+verilator+rand+reset+2"),
        ("--tool-args", "-Wno-fatal --x-initial fast"),
    ])
    def test_a_start_value_of_the_user_is_kept(self, tmp_path, args):
        result, calls = self.simulate(tmp_path, *args, "tb.sv")
        assert result.returncode == 0
        assert calls == [args[1] if args[0] == "--sim-args" else ""]

    def test_cpp_harness_keeps_its_own_start_values(self, tmp_path):
        built, calls = self.simulate(tmp_path, "--cpp-harness", "main.cpp", "tb.sv", version="4.028")
        assert built.returncode == 0 and calls == [""], built.stdout + built.stderr
        assert "TIMESCALEMOD" not in built.stdout
        rerun, calls = self.simulate(tmp_path, "--run-only", version="4.028")
        assert rerun.returncode == 0 and calls == [""], rerun.stdout + rerun.stderr

    def test_build_keeps_the_precision_of_the_sources(self, tmp_path):
        result, _ = self.simulate(tmp_path, "--tool-args", "--timescale 1us/1ns", "tb.sv")
        command, = [line for line in result.stdout.splitlines() if line.startswith("$ verilator")]
        # A default --timescale would change the precision of sources that have their own.
        assert "-Wno-TIMESCALEMOD" in command and "--assert" in command
        assert re.findall(r"--timescale \S+", command) == ["--timescale 1us/1ns"]


class TestRunThatNeverStarted:
    """Only the runner can tell a missing tool from a failing one; exit codes overlap."""

    def run(self, root, simulator, *args, tools=None, backend="auto", source="module tb; endmodule\n"):
        folder = root / "bin"
        folder.mkdir(exist_ok=True)
        for name, body in {"docker": 'echo "failed to connect to the docker API"; exit 1', **(tools or {})}.items():
            (folder / name).write_text("#!/bin/sh\n" + body + "\n")
            (folder / name).chmod(0o755)
        (root / "rat_config.json").write_text(json.dumps({"execution": {"backend": backend}}))
        (root / "tb.sv").write_text(source)
        # No other simulator may be found, whatever this machine has installed.
        python = root / "py"
        python.mkdir(exist_ok=True)
        if not (python / "python3").exists():
            (python / "python3").symlink_to(sys.executable)
        env = {**os.environ, "PATH": os.pathsep.join([str(folder), str(python), "/usr/bin", "/bin"])}
        result = subprocess.run(["bash", str(RUN_SIM), "--sim", simulator, "--top", "tb", *args, "tb.sv"],
                                cwd=root, env=env, capture_output=True, text=True, timeout=60)
        evidence, = re.findall(r"evidence=(.*)", result.stdout)
        return result, json.loads(Path(evidence).read_text())

    @pytest.mark.parametrize("backend", ["auto", "local"])
    @pytest.mark.parametrize("simulator", ["xrun", "vcs", "questa", "verilator", "iverilog"])
    def test_missing_tool_is_not_a_design_failure(self, tmp_path, simulator, backend):
        result, record = self.run(tmp_path, simulator, backend=backend)
        assert result.returncode != 0 and record["verdict"] == "NOT_RUN", result.stdout + result.stderr
        assert result.stdout.count("nothing was simulated:") == 1 and "could not be started" in result.stdout

    @pytest.mark.parametrize("code", [1, 2, 5, 126, 127])
    def test_failing_compiler_stays_a_failure(self, tmp_path, code):
        result, record = self.run(tmp_path, "iverilog", tools={"iverilog": f"echo 'tb.sv:1: error: bad'; exit {code}"})
        assert result.returncode == code and record["verdict"] == "FAIL"
        assert record["failed_before_simulation"] is True

    def test_only_a_step_without_a_simulation_is_a_failed_build(self, tmp_path):
        vcs = {"vcs": "echo mismatch; exit 1"}
        _, record = self.run(tmp_path, "vcs", tools=vcs)
        assert record["verdict"] == "FAIL" and record["failed_before_simulation"] is True
        _, record = self.run(tmp_path, "vcs", "--tool-args", "-R", tools=vcs)
        assert record["verdict"] == "FAIL" and "failed_before_simulation" not in record
        tools = {"iverilog": 'while [ "$1" != -o ]; do shift; done; : > "$2"', "vvp": "echo mismatch; exit 1"}
        _, record = self.run(tmp_path, "iverilog", tools=tools)
        assert record["verdict"] == "FAIL" and "failed_before_simulation" not in record

    def test_unknown_top_and_unknown_simulator(self, tmp_path):
        tools = {"iverilog": "echo 'Unable to find the root module'; exit 1"}
        result, record = self.run(tmp_path, "iverilog", tools=tools, source="module other; endmodule\n")
        assert result.returncode == 1 and record["verdict"] == "NOT_RUN" and "contains tb." in result.stdout
        result, record = self.run(tmp_path, "nosim")
        assert result.returncode == 1 and record["verdict"] == "NOT_RUN" and "nosim is not a supported" in result.stdout


class TestTraceArguments:
    # Prints its arguments and writes the output file that run_sim.sh expects.
    ICARUS = {"iverilog": 'while [ "$1" != -o ]; do shift; done; : > "$2"', "vvp": "echo RAT_SIM_PASS"}

    def test_trace_leaves_the_evidence_identity_alone(self, tmp_path):
        """An older failure with --trace must stay resolvable by the same command."""
        result, record = TestRunThatNeverStarted().run(tmp_path, "iverilog", "--trace", tools=self.ICARUS)
        assert result.returncode == 0 and record["context"] == "iverilog|tb|||1|||-s tb"
        assert [Path(name).name for name in record["sources"]] == ["rat_config.json", "tb.sv"]
        assert record["not_exercised"] == [] and record["filelist_defines"] == []

    @pytest.mark.parametrize("harness,option", [
        ('#include "bench.h"', "--trace-fst"), ("VerilatedFstC trace;", "--trace-fst"),
        ("VerilatedVcdC trace;", "--trace"), ("VerilatedVcdC a; VerilatedFstC b;", "--trace-fst")])
    def test_harness_gets_fst_unless_it_names_only_vcd(self, tmp_path, harness, option):
        (tmp_path / "main.cpp").write_text(harness + "\n")
        result, _ = TestRunThatNeverStarted().run(tmp_path, "verilator", "--trace", "--cpp-harness", "main.cpp",
                                                  tools={"verilator": "exit 1"})
        assert re.findall(r" (--trace\S*)", re.search(r"(?m)^\$ verilator .*", result.stdout)[0]) == [option]

    def test_no_dump_is_one_warning_and_keeps_the_verdict(self, tmp_path):
        run = TestRunThatNeverStarted().run
        result, record = run(tmp_path, "iverilog", "--trace", tools=self.ICARUS)
        assert (result.returncode, record["verdict"]) == (0, "PASS")
        assert result.stdout.count("WARNING: no waveform") == 1 and "[run_sim] Waveform:" not in result.stdout
        result, _ = run(tmp_path, "iverilog", tools=self.ICARUS)
        assert "waveform" not in result.stdout.lower()
        vcs = {"vcs": "printf '#!/bin/sh\\necho RAT_SIM_PASS\\n' > \"$PWD/tb\"; chmod +x \"$PWD/tb\""}
        result, _ = run(tmp_path, "vcs", "--trace", tools=vcs)
        assert result.returncode == 0 and "waveform" not in result.stdout.lower(), result.stdout + result.stderr
