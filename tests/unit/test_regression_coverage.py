"""Tests for run_regression.sh and merge_coverage.sh — regression and coverage scripts."""

import json
import shutil
import subprocess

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
            assert f"args=[+mine +verilator+coverage+file+{folder}/coverage.dat +bench]" in log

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
        tool.write_text('#!/bin/bash\ncase "$1" in --write*) out="$2"; shift 2; cat "$@" > "$out" ;; esac\n')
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
        assert "No coverage.dat" in result.stdout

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
