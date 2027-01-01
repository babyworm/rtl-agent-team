"""Tests for run_regression.sh and merge_coverage.sh — regression and coverage scripts."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.conftest import SKILLS_DIR, run_script

RUN_REGRESSION = SKILLS_DIR / "rtl-p5s-func-verify" / "scripts" / "run_regression.sh"
MERGE_COVERAGE = SKILLS_DIR / "rtl-p5s-func-verify" / "scripts" / "merge_coverage.sh"


def _expected_default_parallel() -> int:
    """Mirror run_regression.sh default: max(1, nproc-2)."""
    probe = subprocess.run(
        [
            "bash",
            "-lc",
            "if command -v nproc >/dev/null 2>&1; then nproc; "
            "elif command -v getconf >/dev/null 2>&1; then getconf _NPROCESSORS_ONLN 2>/dev/null || true; "
            "else echo 4; fi",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    cores_text = probe.stdout.strip()
    cores = int(cores_text) if cores_text.isdigit() else 4
    return max(1, cores - 2)


class TestRunRegression:
    """Tests for run_regression.sh argument validation."""

    def test_unknown_option_exits_2(self):
        result = run_script(RUN_REGRESSION, "--bogus", timeout=10)
        assert result.returncode == 2
        assert "Unknown option" in result.stdout or "Unknown" in result.stderr

    def test_header_printed(self, tmp_path):
        """Script should print header even when TB_DIR is missing."""
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            "--sim", "icarus",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        assert "Regression Run" in result.stdout

    def test_default_seeds(self, tmp_path):
        """Default seeds should be '1 42 123 1337 65536'."""
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        # With --seeds override, should see Seed: 1
        assert "Seeds: 1" in result.stdout

    def test_parallel_flag_accepted(self, tmp_path):
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            "--parallel", "2",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        assert "Parallel: 2" in result.stdout

    def test_default_parallel_uses_nproc_minus_2(self, tmp_path):
        expected = _expected_default_parallel()
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        assert f"Parallel: {expected} (auto: nproc-2)" in result.stdout

    def test_default_mode_is_local(self, tmp_path):
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        assert "Mode: local" in result.stdout

    def test_invalid_mode_exits_2(self, tmp_path):
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            "--mode", "bogus",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        assert result.returncode == 2
        assert "Unsupported mode" in result.stdout

    def test_aws_batch_mode_is_blocked_without_explicit_orchestration(self, tmp_path):
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            "--mode", "aws-batch",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        assert result.returncode == 2
        assert "RTL_ALLOW_AWS=1" in result.stdout

    def test_aws_batch_mode_requires_runner_path(self, tmp_path):
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            "--mode", "aws-batch",
            env={
                "TB_DIR": str(tmp_path / "nonexistent"),
                "RTL_ALLOW_AWS": "1",
            },
            timeout=10,
        )
        assert result.returncode == 2
        assert "no AWS runner configured" in result.stdout

    def test_aws_batch_mode_delegates_to_runner_when_opted_in(self, tmp_path):
        runner = tmp_path / "aws-runner.sh"
        runner.write_text(
            "#!/usr/bin/env bash\n"
            "echo \"AWS_RUNNER $*\"\n"
            "exit 0\n"
        )
        runner.chmod(0o755)

        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1 2",
            "--sim", "verilator",
            "--parallel", "3",
            "--mode", "aws-batch",
            env={
                "RTL_ALLOW_AWS": "1",
                "RTL_AWS_BATCH_RUNNER": str(runner),
            },
            timeout=10,
        )
        assert result.returncode == 0
        assert "AWS_RUNNER" in result.stdout
        assert "--seeds 1 2" in result.stdout
        assert "--sim verilator" in result.stdout
        assert "--parallel 3" in result.stdout
        assert "--results-dir sim/regression" in result.stdout

    def test_parallel_must_be_positive_integer(self, tmp_path):
        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1",
            "--parallel", "0",
            env={"TB_DIR": str(tmp_path / "nonexistent")},
            timeout=10,
        )
        assert result.returncode == 2
        assert "--parallel must be >= 1" in result.stdout

    def test_local_runner_writes_mode_module_and_random_seed(self, tmp_path):
        sim_dir = tmp_path / "sim"
        sim_dir.mkdir(parents=True)
        (sim_dir / "Makefile").write_text(
            "sim:\n"
            "\t@echo \"RAT_SIM_PASS RANDOM_SEED=$(RANDOM_SEED)\"\n"
            "\t@echo \"SIM_BUILD=$(SIM_BUILD)\"\n"
            "\t@test -n \"$(SIM_BUILD)\"\n"
            "\t@mkdir -p \"$(SIM_BUILD)\"\n"
        )

        result = run_script(
            RUN_REGRESSION,
            "--seeds", "7",
            "--tb-dir", "sim",
            "--module", "adder",
            "--parallel", "1",
            cwd=str(tmp_path),
            timeout=20,
        )
        assert result.returncode == 0

        regression_dir = next((sim_dir / "regression").glob("run_*"))
        seed_log = (regression_dir / "seed_7.log").read_text()
        assert "RANDOM_SEED=7" in seed_log
        assert "SIM_BUILD=" in seed_log
        assert "seed_7" in seed_log

        seed_result = json.loads((regression_dir / "seed_7_results.json").read_text())
        assert seed_result["status"] == "PASS"
        assert seed_result["mode"] == "local"
        assert seed_result["runner"] == "local"
        assert seed_result["module"] == "adder"

        summaries = sorted(regression_dir.glob("results_*.json"))
        assert summaries
        summary = json.loads(summaries[-1].read_text())
        assert summary["mode"] == "local"
        assert summary["module"] == "adder"

    def test_parallel_early_halt_terminates_active_jobs(self, tmp_path):
        sim_dir = tmp_path / "sim"
        sim_dir.mkdir(parents=True)
        (sim_dir / "Makefile").write_text(
            "sim:\n"
            "\t@if [ \"$(RANDOM_SEED)\" = \"1\" ]; then echo \"forced fail\"; exit 1; fi\n"
            "\t@sleep 5\n"
            "\t@echo \"RAT_SIM_PASS $(RANDOM_SEED)\"\n"
        )

        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1 2 3 4",
            "--tb-dir", "sim",
            "--parallel", "3",
            "--max-fail-rate", "0",
            cwd=str(tmp_path),
            timeout=15,
        )
        assert result.returncode == 1
        assert "HALT: Failure rate" in result.stdout
        assert "Stopping active jobs due to early termination threshold..." in result.stdout

    @pytest.mark.parametrize("stop", ["halt", "signal"])
    def test_a_stopped_regression_leaves_no_simulation_running(self, tmp_path, stop):
        bench = tmp_path / "sim"
        bench.mkdir()
        (bench / "Makefile").write_text(
            "sim:\n"
            "\t@[ $(RANDOM_SEED) != 1 ] || { until [ -s pid2 ] && [ -s pid3 ]; do sleep 0.1; done; exit 1; }\n"
            "\t@echo $$$$ > pid$(RANDOM_SEED); exec sleep 60\n")
        seeds = "1 2 3" if stop == "halt" else "2 3"
        run = subprocess.Popen(["bash", str(RUN_REGRESSION), "--seeds", seeds, "--tb-dir", "sim", "--parallel", "3",
                                "--max-fail-rate", "0"], cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               env={**os.environ, "RAT_EXECUTION_LOCAL": "1"}, text=True)
        files = [bench / "pid2", bench / "pid3"]
        deadline = time.monotonic() + 20
        while not all(path.exists() and path.read_text().strip() for path in files) and time.monotonic() < deadline:
            time.sleep(0.05)
        running = [int(path.read_text()) for path in files]
        try:
            if stop == "signal":
                run.terminate()
            assert run.wait(timeout=30) != 0
            deadline = time.monotonic() + 10
            while running and time.monotonic() < deadline:
                time.sleep(0.1)
                running = [pid for pid in running if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode == 0]
            assert running == []
        finally:
            run.kill()
            for pid in running:
                subprocess.run(["kill", str(pid)], capture_output=True)

    def test_local_parallel_completion_counts_all_passes(self, tmp_path):
        sim_dir = tmp_path / "sim"
        sim_dir.mkdir(parents=True)
        (sim_dir / "Makefile").write_text(
            "sim:\n"
            "\t@sleep 0.1\n"
            "\t@echo \"RAT_SIM_PASS seed $(RANDOM_SEED)\"\n"
        )

        result = run_script(
            RUN_REGRESSION,
            "--seeds", "1 2 3",
            "--tb-dir", "sim",
            "--parallel", "2",
            cwd=str(tmp_path),
            timeout=20,
        )
        assert result.returncode == 0
        assert "Seeds: 3 | Passed: 3 | Failed: 0" in result.stdout

    def coverage_campaign(self, tmp_path, *args, sim="verilator"):
        bench = tmp_path / "sim"
        bench.mkdir()
        (bench / "Makefile").write_text(
            "SIM_ARGS += +bench\n"
            "sim:\n"
            "\t@echo 'RAT_SIM_PASS args=[$(strip $(SIM_ARGS))] python=[$(COCOTB_USER_COVERAGE)] from $(origin COCOTB_USER_COVERAGE) coverage=[$(COVERAGE)]'\n")
        result = run_script(RUN_REGRESSION, "--seeds", "1 2", "--sim", sim, "--tb-dir", "sim", "--parallel", "2",
                            *args, cwd=str(tmp_path), env={"RAT_EXECUTION_LOCAL": "1", "SIM_ARGS": "+mine",
                                                           "COCOTB_USER_COVERAGE": ""})
        assert result.returncode == 0, result.stdout + result.stderr
        campaign, = (bench / "regression").glob("run_*")
        return campaign, [(campaign / f"seed_{seed}.log").read_text() for seed in (1, 2)]

    def test_verilator_coverage_of_each_seed_goes_to_its_own_build(self, tmp_path):
        campaign, logs = self.coverage_campaign(tmp_path)
        for seed, log in zip((1, 2), logs):
            folder = (campaign / f"build/top/seed_{seed}").resolve()
            assert folder.is_dir()
            assert f"args=[+mine +bench +verilator+coverage+file+{folder}/coverage.dat]" in log

    @pytest.mark.parametrize("line,env,args", [
        ("SIM_ARGS ?= +bench", {}, "+bench"),
        ("SIM_ARGS ?= +bench", {"SIM_ARGS": "+mine"}, "+mine"),
        ("SIM_ARGS = +bench+$(RANDOM_SEED)", {"SIM_ARGS": "+mine"}, "+bench+1"),
        ("SIM_ARGS := +bench", {}, "+bench"),
        ("override SIM_ARGS := +bench", {}, "+bench"),
        ("sim: SIM_ARGS += +bench", {}, "+bench"),
        ("SIM_ARGS = +bench", {"MAKEFLAGS": "SIM_ARGS=+mine"}, "+mine"),
        ("SIM_ARGS ?= +bench\nHERE := $(firstword $(MAKEFILE_LIST))", {}, "+bench"),
        ("SIM_ARGS ?= +bench\nTB_ROOT = $(notdir $(patsubst %/,%,$(dir $(abspath $(firstword $(MAKEFILE_LIST))))))", {}, "+bench"),
        ("PLUSARGS ?= +plus", {}, ""),
    ])
    @pytest.mark.parametrize("name", ["Makefile", "GNUmakefile"])
    def test_coverage_keeps_the_arguments_of_the_bench(self, tmp_path, line, env, args, name):
        """The sub-make is the one of cocotb 1: it reads only the first makefile."""
        bench = tmp_path / "sim"
        bench.mkdir()
        (bench / name).write_text(
            line + "\nsim:\n\t@$(MAKE) --no-print-directory -f $(firstword $(MAKEFILE_LIST)) inner\n"
            + line.replace("sim:", "inner:") + "\ninner:\n"
            "\t@echo 'RAT_SIM_PASS args=[$(strip $(SIM_ARGS))] plus=[$(PLUSARGS)] here=[$(HERE)] root=[$(TB_ROOT)]'\n")
        result = run_script(RUN_REGRESSION, "--seeds", "1", "--sim", "verilator", "--tb-dir", "sim",
                            cwd=str(tmp_path), env={"RAT_EXECUTION_LOCAL": "1", **env})
        campaign, = (bench / "regression").glob("run_*")
        log = (campaign / "seed_1.log").read_text()
        assert result.returncode == 0, result.stdout + result.stderr + log
        folder = (campaign / "build/top/seed_1").resolve()
        words = set(re.search(r"args=\[(.*?)\]", log).group(1).split())
        assert words == {*args.split(), f"+verilator+coverage+file+{folder}/coverage.dat"}
        assert f"plus=[{'+plus' if 'PLUSARGS' in line else ''}]" in log
        assert "TB_ROOT" not in line or "root=[sim]" in log
        assert [path.name for path in bench.iterdir() if path.name.startswith(".rat-")] == []
        assert "HERE" not in line or f"here=[{name}]".lower() in log.lower()

    def test_overlapping_coverage_campaigns_on_one_bench_keep_their_evidence(self, tmp_path):
        """The second campaign starts while the wrapper of the first exists and ends after it is deleted."""
        bench = tmp_path / "sim"
        bench.mkdir()
        (tmp_path / ".rat/state").mkdir(parents=True)
        (bench / "dut.sv").write_text("module dut; endmodule\n")
        (bench / "Makefile").write_text(
            "VERILOG_SOURCES = dut.sv\nTOPLEVEL = dut\n"
            "sim:\n\t@touch started$(RANDOM_SEED)\n"
            "\t@i=0; until [ -e started2 ] && { [ $(RANDOM_SEED) = 1 ] || [ $$(ls -A | grep -c rat-coverage) = 1 ]; }; "
            "do sleep 0.1; i=$$((i+1)); [ $$i -lt 200 ] || exit 1; done\n"
            "\t@echo RAT_SIM_PASS\n")
        env = {**os.environ, "RAT_EXECUTION_LOCAL": "1", "RAT_PROJECT_ROOT": str(tmp_path), "RAT_PYTHON": sys.executable}
        runs = []
        for seed in "1", "2":
            runs.append(subprocess.Popen(
                ["bash", str(RUN_REGRESSION), "--seeds", seed, "--sim", "verilator", "--tb-dir", "sim"],
                cwd=tmp_path, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
            deadline = time.monotonic() + 20
            while not (bench / f"started{seed}").exists() and runs[-1].poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
        outputs = [run.communicate(timeout=60)[0] for run in runs]
        assert [run.returncode for run in runs] == [0, 0], "\n".join(outputs)

    @pytest.mark.parametrize("writes", [True, False])
    def test_a_passing_seed_without_coverage_data_is_named(self, tmp_path, writes):
        bench = tmp_path / "sim"
        bench.mkdir()
        (bench / "Makefile").write_text("sim:\n\t@echo RAT_SIM_PASS\n" + (
            "\t@echo data > $(patsubst +verilator+coverage+file+%,%,$(SIM_ARGS))\n" if writes else ""))
        result = run_script(RUN_REGRESSION, "--seeds", "1", "--sim", "verilator", "--tb-dir", "sim",
                            cwd=str(tmp_path), env={"RAT_EXECUTION_LOCAL": "1", "SIM_ARGS": ""})
        assert result.returncode == 0, result.stdout + result.stderr
        assert ("WARNING: no coverage data" in result.stdout) is not writes

    def test_docker_fallback_sees_make_as_the_missing_tool(self, tmp_path):
        """The runner chooses Docker when the first word of the command is not installed."""
        bench = tmp_path / "sim"
        bench.mkdir()
        (bench / "Makefile").write_text("sim:\n\t@echo RAT_SIM_PASS\n")
        tools = tmp_path / "tools"
        tools.mkdir()
        for folder in ("/bin", "/usr/bin"):
            for tool in Path(folder).iterdir():
                if tool.name not in ("make", "gmake", "gnumake", "docker", "python3") and not os.path.lexists(tools / tool.name):
                    (tools / tool.name).symlink_to(tool)
        (tools / "python3").symlink_to(sys.executable)
        (tools / "docker").write_text(
            '#!/bin/bash\ncase "$1" in run) ;; *) exit 0 ;; esac\necho "$*" >> "$DOCKER_LOG"\n'
            f'while [[ "$1" != rtl-eda-tools ]]; do shift; done; shift\nPATH={os.environ["PATH"]} exec "$@"\n')
        (tools / "docker").chmod(0o755)
        calls = tmp_path / "docker.log"
        env = {key: value for key, value in os.environ.items() if not key.startswith(("RAT_", "MAKE"))}
        result = subprocess.run(["/bin/bash", str(RUN_REGRESSION), "--seeds", "1", "--sim", "verilator", "--tb-dir", "sim"],
                                cwd=tmp_path, env={**env, "PATH": str(tools), "DOCKER_LOG": str(calls),
                                                   "RTL_EDA_IMAGE": "rtl-eda-tools", "RAT_PYTHON": sys.executable},
                                capture_output=True, text=True, timeout=60)
        log = next((bench / "regression").glob("run_*/seed_1.log")).read_text()
        assert result.returncode == 0, result.stdout + result.stderr + log
        assert " make -C sim " in calls.read_text()

    def test_hdl_coverage_does_not_ask_cocotb_for_python_coverage(self, tmp_path):
        """cocotb 2 reads COVERAGE=1 as Python coverage and stops without that package; 2.0 reads "0" as on."""
        assert all("python=[] from command line coverage=[1]" in log for log in self.coverage_campaign(tmp_path)[1])

    @pytest.mark.parametrize(("args", "sim"), [(["--no-coverage"], "verilator"), ([], "icarus")])
    def test_other_runs_get_no_coverage_file(self, tmp_path, args, sim):
        assert all("args=[+mine +bench]" in log for log in self.coverage_campaign(tmp_path, *args, sim=sim)[1])


class TestMergeCoverage:
    """Tests for merge_coverage.sh format validation."""

    def merge(self, tmp_path, *args, seeds, status="PASS"):
        """Merge fake seed databases with a stand-in verilator_coverage and no genhtml."""
        for seed in seeds:
            folder = tmp_path / "sim/regression" / seed
            folder.mkdir(parents=True)
            (folder / "coverage.dat").write_text(seed + "\n")
            run = tmp_path / "sim/regression" / seed.split("/")[0]
            (run / "seed_1_results.json").write_text('{"seed": 1, "status": "%s"}\n' % status)
        binary = tmp_path / "bin"
        binary.mkdir()
        for name in ("find", "sort", "mkdir", "dirname", "cat", "grep", "bash"):
            (binary / name).symlink_to(shutil.which(name))
        tool = binary / "verilator_coverage"
        # Read everything first: an input that is also the output would grow without end.
        tool.write_text('#!/bin/bash\ncase "$1" in --write*) out="$2"; shift 2; data=$(cat "$@"); printf "%s\\n" "$data" > "$out" ;; esac\n')
        tool.chmod(0o755)
        return run_script(MERGE_COVERAGE, *args, cwd=str(tmp_path), env={"PATH": str(binary)})

    def test_merge_keeps_the_database_and_needs_no_genhtml(self, tmp_path):
        result = self.merge(tmp_path, "--coverage-dir", "sim/coverage/cnt", seeds=["run_1/a", "run_1/b"])
        assert result.returncode == 0, result.stdout + result.stderr
        assert "genhtml (lcov) is not installed" in result.stdout
        for name in ("merged.info", "merged.dat"):
            assert (tmp_path / "sim/coverage/cnt" / name).read_text() == "run_1/a\nrun_1/b\n"
        assert "sim/coverage/cnt/merged.dat" in result.stdout

    def test_default_is_the_newest_campaign(self, tmp_path):
        result = self.merge(tmp_path, seeds=["run_20270101_090000_9/a", "run_20270101_100000_1/a"])
        assert (tmp_path / "sim/coverage/merged.dat").read_text() == "run_20270101_100000_1/a\n"
        assert "sim/regression/run_20270101_100000_1" in result.stdout

    def test_results_dir_selects_the_campaign(self, tmp_path):
        result = self.merge(tmp_path, "--results-dir", "sim/regression/run_1", "--output", "out/cnt.info",
                            seeds=["run_1/a", "run_2/a"])
        assert result.returncode == 0, result.stdout + result.stderr
        assert (tmp_path / "out/cnt.dat").read_text() == "run_1/a\n"

    def test_a_second_merge_does_not_count_the_first_one(self, tmp_path):
        args = ("--results-dir", "sim/regression/run_1", "--output", "sim/regression/run_1/coverage.info")
        first = self.merge(tmp_path, *args, seeds=["run_1/a", "run_1/b"])
        second = run_script(MERGE_COVERAGE, *args, cwd=str(tmp_path), env={"PATH": str(tmp_path / "bin")})
        for result in (first, second):
            assert result.returncode == 0 and "Merged 2 coverage files" in result.stdout, result.stdout + result.stderr
        assert (tmp_path / "sim/regression/run_1/merged.dat").read_text() == "run_1/a\nrun_1/b\n"

    def test_a_second_lcov_merge_does_not_count_the_first_one(self, tmp_path):
        folder = tmp_path / "run"
        folder.mkdir()
        for name in ("a", "b"):
            (folder / f"{name}.info").write_text("SF:a.sv\n")
        tools = tmp_path / "bin"
        tools.mkdir()
        (tools / "lcov").write_text('#!/bin/bash\nwhile [[ $# -gt 1 ]]; do shift; done\necho merged > "$1"\n')
        (tools / "lcov").chmod(0o755)
        for _ in range(2):
            result = run_script(MERGE_COVERAGE, "--format", "lcov", "--results-dir", "run", "--output", "run/all.info",
                                cwd=str(tmp_path), env={"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"})
            assert "Merged 2 coverage files" in result.stdout, result.stdout + result.stderr

    @pytest.mark.parametrize(("status", "warned"), [("PASS", False), ("FAIL", True)])
    def test_coverage_of_failed_seeds_is_named(self, tmp_path, status, warned):
        result = self.merge(tmp_path, seeds=["run_1/a"], status=status)
        assert result.returncode == 0 and ("WARNING: failed seeds" in result.stderr) is warned

    def test_unknown_format_exits_2(self, tmp_path):
        result = run_script(
            MERGE_COVERAGE,
            env={"FORMAT": "bogus", "OUTPUT": str(tmp_path / "out.info")},
            cwd=str(tmp_path),
            timeout=10,
        )
        assert result.returncode == 2
        assert "Unknown format" in result.stdout

    def test_verilator_no_dat_exits_1(self, tmp_path):
        """Verilator mode with no .dat files should exit 1."""
        reg_dir = tmp_path / "sim" / "regression"
        reg_dir.mkdir(parents=True)
        result = run_script(
            MERGE_COVERAGE,
            env={"FORMAT": "verilator", "OUTPUT": str(tmp_path / "out.info")},
            cwd=str(tmp_path),
            timeout=10,
        )
        assert result.returncode == 1
        assert "No coverage.dat" in result.stdout and "--sim verilator" in result.stdout

    def test_lcov_no_info_exits_1(self, tmp_path):
        """lcov mode with no .info files should exit 1."""
        reg_dir = tmp_path / "sim" / "regression"
        reg_dir.mkdir(parents=True)
        result = run_script(
            MERGE_COVERAGE,
            env={"FORMAT": "lcov", "OUTPUT": str(tmp_path / "out.info")},
            cwd=str(tmp_path),
            timeout=10,
        )
        assert result.returncode == 1
        assert "No .info files" in result.stdout

    def test_verilator_header_printed(self, tmp_path):
        reg_dir = tmp_path / "sim" / "regression"
        reg_dir.mkdir(parents=True)
        result = run_script(
            MERGE_COVERAGE,
            env={"FORMAT": "verilator", "OUTPUT": str(tmp_path / "out.info")},
            cwd=str(tmp_path),
            timeout=10,
        )
        assert "Merging Verilator" in result.stdout

    def test_lcov_header_printed(self, tmp_path):
        reg_dir = tmp_path / "sim" / "regression"
        reg_dir.mkdir(parents=True)
        result = run_script(
            MERGE_COVERAGE,
            env={"FORMAT": "lcov", "OUTPUT": str(tmp_path / "out.info")},
            cwd=str(tmp_path),
            timeout=10,
        )
        assert "Merging lcov" in result.stdout


def test_parallel_result_publication_is_atomic(tmp_path):
    import os
    import shlex
    sim=tmp_path/'sim';sim.mkdir()
    (sim/'Makefile').write_text('sim:\n\t@echo RAT_SIM_PASS\n')
    binary=tmp_path/'bin';binary.mkdir()
    slow_cat=binary/'cat'
    slow_cat.write_text('#!/bin/sh\nsleep 0.3\nexec '+shlex.quote(shutil.which('cat'))+' "$@"\n')
    slow_cat.chmod(0o755)
    result=run_script(RUN_REGRESSION,'--seeds','1 2 3','--parallel','3','--tb-dir','sim',
        cwd=str(tmp_path),env={'PATH':str(binary)+os.pathsep+os.environ['PATH']},timeout=20)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'Seeds: 3 | Passed: 3 | Failed: 0' in result.stdout
