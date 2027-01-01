"""Security hardening + RAT_PROJECT_ROOT tests for EDA runner scripts.

Covers three contracts introduced by the eval-hardening pass:
1. Shell-metacharacter injection in filenames / module names / script paths is
   rejected (or neutralized via argv arrays) BEFORE any tool executes.
2. Valid inputs still work: bash -n on every hardened script plus fake-tool
   happy paths through the previously eval'd code paths.
3. RAT_PROJECT_ROOT env override: set -> relative paths resolve against the
   project root; unset -> identical to the old $(pwd) behavior.
"""

import os
import subprocess
import sys

import pytest

from tests.conftest import SCRIPTS_DIR, SKILLS_DIR, run_script

TEMPLATES = SKILLS_DIR / "rat-init-project" / "templates"
RUN_SIM = SCRIPTS_DIR / "run_sim.sh"
RUN_LINT = TEMPLATES / "run_lint.sh"
RUN_CDC = TEMPLATES / "run_cdc.sh"
RUN_SYN = TEMPLATES / "run_syn.sh"
RUN_CONFORMAL = TEMPLATES / "run_conformal.sh"
RUN_FORMALITY = TEMPLATES / "run_formality.sh"
RUN_REGRESSION_UVM = (
    SKILLS_DIR / "rtl-p5s-uvm-verify" / "scripts" / "run_regression_uvm.sh"
)
MERGE_COVERAGE = SKILLS_DIR / "rtl-p5s-func-verify" / "scripts" / "merge_coverage.sh"

ALL_HARDENED_SCRIPTS = [
    RUN_SIM,
    RUN_LINT,
    RUN_CDC,
    RUN_SYN,
    RUN_CONFORMAL,
    RUN_FORMALITY,
    RUN_REGRESSION_UVM,
    MERGE_COVERAGE,
]


def _make_fake_tool(bin_dir, name, body='echo FAKE "$@"'):
    bin_dir.mkdir(exist_ok=True)
    tool = bin_dir / name
    tool.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n")
    tool.chmod(0o755)
    return tool


def _env_with(bin_dir=None, **extra):
    env = dict(extra)
    if bin_dir is not None:
        env["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '')}"
    return env


class TestBashSyntax:
    """All hardened scripts must remain valid bash."""

    def test_bash_n_all_hardened_scripts(self):
        for script in ALL_HARDENED_SCRIPTS:
            proc = subprocess.run(
                ["bash", "-n", str(script)], capture_output=True, text=True
            )
            assert proc.returncode == 0, f"{script}: {proc.stderr}"


class TestInjectionRejected:
    """Metacharacters in eval-adjacent inputs are rejected before any tool runs."""

    def test_run_lint_source_cmd_substitution_rejected(self, tmp_path):
        marker = tmp_path / "pwned"
        result = run_script(
            RUN_LINT, "--tool", "verilator", "--outdir", str(tmp_path / "out"),
            f"good$(touch {marker}).sv",
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not marker.exists()

    def test_run_lint_top_injection_rejected(self, tmp_path):
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        result = run_script(
            RUN_LINT, "--tool", "verilator", "--top", "m; touch pwned",
            "--outdir", str(tmp_path / "out"), str(sv),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_cdc_script_backtick_rejected(self, tmp_path):
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        result = run_script(
            RUN_CDC, "--tool", "vc_cdc", "--script", "evil`touch pwned`.tcl",
            "--outdir", str(tmp_path / "out"), str(sv),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_cdc_spyglass_filelist_entry_rejected(self, tmp_path):
        flist = tmp_path / "f.f"
        flist.write_text("rtl/x;touch pwned;.sv\n")
        result = run_script(
            RUN_CDC, "--tool", "spyglass", "-f", str(flist),
            "--outdir", str(tmp_path / "out"),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_cdc_svlens_source_injection_rejected(self, tmp_path):
        """svlens paths serialize argv into CMD echo + replay script — a source
        filename with shell metacharacters must be rejected before invocation."""
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "svlens", 'echo SVLENS_FAKE "$@"')
        sv = tmp_path / "m`touch pwned`.sv"
        sv.write_text("module m; endmodule\n")
        result = run_script(
            RUN_CDC, "--tool", "svlens", "--top", "m",
            "--outdir", str(tmp_path / "out"), str(sv),
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()
        assert "SVLENS_FAKE" not in result.stdout, "tool must not run on invalid input"

    def test_run_cdc_svlens_happy_path_with_fake_tool(self, tmp_path):
        """Valid inputs still reach svlens after replay-serialization validation."""
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "svlens", 'echo SVLENS_FAKE "$@"')
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        result = run_script(
            RUN_CDC, "--tool", "svlens", "--top", "m",
            "--outdir", str(tmp_path / "out"), str(sv),
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert "SVLENS_FAKE" in result.stdout

    def test_run_cdc_vc_cdc_outdir_injection_rejected(self, tmp_path):
        """Every CDC branch's replay script embeds OUTDIR as cd "$RUN_CWD" —
        a $()/backtick outdir must be rejected before mkdir/replay write."""
        (tmp_path / "t.tcl").write_text("puts ok\n")
        result = run_script(
            RUN_CDC, "--tool", "vc_cdc", "--script", str(tmp_path / "t.tcl"),
            "--outdir", "out`touch pwned`",
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_cdc_questa_cdc_outdir_injection_rejected(self, tmp_path):
        (tmp_path / "t.do").write_text("puts ok\n")
        result = run_script(
            RUN_CDC, "--tool", "questa_cdc", "--script", str(tmp_path / "t.do"),
            "--outdir", "out$(touch pwned)",
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_conformal_top_non_identifier_rejected(self, tmp_path):
        (tmp_path / "m.sv").write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text("m.sv\n")
        result = run_script(
            RUN_CONFORMAL, "--top", 'm"; touch pwned; "',
            "--rtl", str(flist), "--netlist", str(tmp_path / "n.v"),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "identifier" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_conformal_netlist_injection_rejected(self, tmp_path):
        (tmp_path / "m.sv").write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text("m.sv\n")
        result = run_script(
            RUN_CONFORMAL, "--top", "m", "--rtl", str(flist),
            "--netlist", "net$(touch pwned).v",
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_formality_svf_injection_rejected(self, tmp_path):
        (tmp_path / "m.sv").write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text("m.sv\n")
        result = run_script(
            RUN_FORMALITY, "--top", "m", "--rtl", str(flist),
            "--netlist", str(tmp_path / "n.v"),
            "--svf", "guide$(touch pwned).svf",
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_sim_verilator_dpi_supported_flag_and_absolutized(self, tmp_path):
        """Codex round-7: verilator has no --dpi-lib flag; --dpi must map to
        supported linkage (-LDFLAGS, VCS precedent) and the relative path must
        be absolutized before the script cds into OUTDIR."""
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "verilator", 'if [ "$1" = --version ]; then echo "Verilator 5.002"; exit 0; fi\n'
                       'echo VLT_FAKE "$@"; mkdir -p vlt; : > vlt/tb')
        sv = tmp_path / "tb.sv"
        sv.write_text("module tb; endmodule\n")
        (tmp_path / "ref.so").write_text("")
        result = run_script(
            RUN_SIM, "--sim", "verilator", "--top", "tb", "--compile-only",
            "--dpi", "ref.so", "--outdir", str(tmp_path / "out"), str(sv),
            env=_env_with(fake_bin, RAT_PROJECT_ROOT=""),
            cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert "--dpi-lib" not in result.stdout
        assert "-LDFLAGS" in result.stdout
        assert f"{tmp_path}/ref.so" in result.stdout, "DPI path must be absolutized"

    def test_run_syn_newline_in_syn_root_rejected(self, tmp_path):
        """Codex round-7: the Tcl-unsafe path check must also reject CR/LF —
        a newline in a path becomes a raw injected line in the generated
        Yosys script / replay shell."""
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text(str(sv) + "\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "yosys", 'echo YOSYS_FAKE "$@"')
        result = run_script(
            RUN_SYN, "--allow-unmapped", "--tool", "yosys", "--top", "m", "-f", str(flist),
            "--syn-root", "syn\nwrite_verilog pwned.v",
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode != 0
        assert "Tcl-unsafe" in result.stderr
        assert not (tmp_path / "pwned.v").exists()
        assert "YOSYS_FAKE" not in result.stdout

    def test_run_syn_yosys_syn_root_injection_rejected(self, tmp_path):
        """The default yosys branch embeds SYN_ROOT-derived paths into its
        generated script and the replay shell (`yosys -s "$SCRIPT"`) — the
        Tcl-unsafe path check must apply to ALL tools, not just dc_shell/genus."""
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text(str(sv) + "\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "yosys", 'echo YOSYS_FAKE "$@"')
        result = run_script(
            RUN_SYN, "--allow-unmapped", "--tool", "yosys", "--top", "m", "-f", str(flist),
            "--syn-root", "syn`touch pwned`",
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode != 0
        assert "Tcl-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()
        assert "YOSYS_FAKE" not in result.stdout, "tool must not run on invalid input"

    def test_run_syn_script_arg_tcl_unsafe_rejected(self, tmp_path):
        """--script is the eval'd dc_shell -f argument; must join the Tcl check."""
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text(str(sv) + "\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "dc_shell", 'echo DC_FAKE "$@"')
        result = run_script(
            RUN_SYN, "--allow-unmapped", "--tool", "dc_shell", "--top", "m", "-f", str(flist),
            "--outdir", str(tmp_path / "syn_out"),
            "--script", "/tmp/evil$(touch pwned).tcl",
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode != 0
        assert "Tcl-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_sim_top_injection_rejected(self, tmp_path):
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        result = run_script(
            RUN_SIM, "--top", "tb; touch pwned", "--compile-only", str(sv),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not (tmp_path / "pwned").exists()

    def test_run_sim_filelist_entry_injection_rejected(self, tmp_path):
        marker = tmp_path / "pwned"
        flist = tmp_path / "f.f"
        flist.write_text(f"m$(touch {marker}).sv\n")
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "tb", "--compile-only",
            "--filelist", str(flist),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode != 0
        assert "shell-unsafe" in result.stderr
        assert not marker.exists()

    def test_merge_coverage_lcov_filename_not_evaled(self, tmp_path):
        """A hostile .info filename must reach lcov as a literal argv element."""
        reg = tmp_path / "sim" / "regression"
        reg.mkdir(parents=True)
        # marker is cwd-relative: the script runs with cwd=tmp_path, so an
        # eval'd $(touch pwned) would create tmp_path/pwned.
        marker = tmp_path / "pwned"
        evil_name = "a$(touch pwned).info"
        (reg / evil_name).write_text("TN:test\nend_of_record\n")
        fake_bin = tmp_path / "bin"
        log = tmp_path / "lcov_args.log"
        _make_fake_tool(fake_bin, "lcov", f'printf "%s\\n" "$@" >> "{log}"')
        _make_fake_tool(fake_bin, "genhtml", "echo genhtml ok")
        result = run_script(
            MERGE_COVERAGE,
            env=_env_with(fake_bin, FORMAT="lcov", OUTPUT=str(tmp_path / "merged.info")),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert not marker.exists()          # eval would have executed the $(...)
        assert evil_name in log.read_text() # passed to lcov literally


class TestValidInputsStillWork:
    """Fake-tool happy paths through the previously eval'd code paths."""

    def test_run_lint_verilator_happy_path(self, tmp_path):
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        outdir = tmp_path / "lint_out"
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "verilator", 'echo VERILATOR_FAKE "$@"')
        result = run_script(
            RUN_LINT, "--tool", "verilator", "--top", "m",
            "--outdir", str(outdir), str(sv),
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        replay = outdir / "replay" / "run_lint_verilator_latest.sh"
        assert replay.exists()
        text = replay.read_text()
        assert "verilator --lint-only -Wall -Wpedantic -sv --top-module m" in text
        assert str(sv) in text

    def test_nested_filelist_defines_survive_lint_replay(self, tmp_path):
        (tmp_path / "top.sv").write_text("module top; endmodule\n")
        (tmp_path / "rtl.f").write_text('-f nested.f\ntop.sv\n')
        (tmp_path / "nested.f").write_text('"+define+ENABLE+RESET_VALUE=8\'h3c+DLY=#5"\n')
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "verilator", 'printf "%s\\n" "$@" > tool.args')
        env = _env_with(fake_bin, RAT_REMOTE_ACTIVE="1")
        result = run_script(RUN_LINT, "--tool", "verilator", "-f", "rtl.f",
                            "--outdir", "output", cwd=tmp_path, env=env)
        assert result.returncode == 0, result.stderr
        argv = tmp_path / "output/tool.args"
        original = argv.read_text().splitlines()
        assert {"-DENABLE", "-DRESET_VALUE=8'h3c", "-DDLY=#5"} <= set(original)
        argv.unlink()
        replay = tmp_path / "output/replay/run_lint_verilator_latest.sh"
        subprocess.run(["bash", str(replay)], cwd=tmp_path, env={**os.environ, **env}, check=True)
        assert argv.read_text().splitlines() == original

    @pytest.mark.parametrize("tool", ["svlens", "structural"])
    def test_svlens_never_sees_a_commented_define(self, tmp_path, tool):
        """svlens knows no block comments: it applied ONE_CLOCK and reported no violation."""
        (tmp_path / "top.sv").write_text("module top; endmodule\n")
        (tmp_path / "rtl.f").write_text("/* old\n+define+ONE_CLOCK\n*/\n+define+DLY=#5+S=\\\"hi\\\" // delay\ntop.sv\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "svlens", """\
while [ $# -gt 0 ]; do if [ "$1" = -f ]; then sed 's/^/LIST /' "$2"; fi; shift; done""")
        result = run_script(RUN_CDC, "--tool", tool, "--top", "top", "-f", "rtl.f", "--outdir", "output",
                            cwd=tmp_path, env=_env_with(fake_bin, RAT_REMOTE_ACTIVE="1"))
        listed = [line[5:] for line in result.stdout.splitlines() if line.startswith("LIST ")]
        assert listed == ['+define+DLY=#5', '+define+S="hi"', str(tmp_path / "top.sv")], result.stdout + result.stderr

    def test_spyglass_cdc_gets_a_delay_define(self, tmp_path):
        (tmp_path / "top.sv").write_text("module top; endmodule\n")
        (tmp_path / "rtl.f").write_text("+define+DLY=#5 // delay\ntop.sv\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "sg_shell", "exit 0")
        result = run_script(RUN_CDC, "--tool", "spyglass", "--top", "top", "-f", "rtl.f", "--outdir", "output",
                            cwd=tmp_path, env=_env_with(fake_bin, RAT_REMOTE_ACTIVE="1"))
        scripts = "".join(path.read_text() for path in (tmp_path / "output").rglob("*.tcl"))
        assert "set_option define { DLY=#5 }" in scripts, result.stdout + result.stderr

    def test_lint_declines_invalid_filelist_macro_name_before_replay(self, tmp_path):
        (tmp_path / "top.sv").write_text("module top; endmodule\n")
        (tmp_path / "rtl.f").write_text("+define+2ND_MODE=1\ntop.sv\n")
        result = run_script(RUN_LINT, "--tool", "verilator", "-f", "rtl.f",
                            "--outdir", "output", cwd=tmp_path)
        assert result.returncode != 0 and "filelist define" in result.stderr
        assert not (tmp_path / "output/replay").exists()

    def test_run_cdc_questa_happy_path(self, tmp_path):
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        tcl = tmp_path / "cdc.do"
        tcl.write_text("# do file\n")
        outdir = tmp_path / "cdc_out"
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "qverify", 'echo QVERIFY_FAKE "$@"')
        result = run_script(
            RUN_CDC, "--tool", "questa_cdc", "--script", str(tcl),
            "--outdir", str(outdir), str(sv),
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        replay = outdir / "replay" / "run_cdc_questa_cdc_latest.sh"
        assert replay.exists()
        assert "qverify -c -do" in replay.read_text()

    def test_run_conformal_happy_path(self, tmp_path):
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text(str(sv) + "\n")
        netlist = tmp_path / "n.v"
        netlist.write_text("module m; endmodule\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "lec", 'echo RAT_CONFORMAL_EQUIVALENT "$@"')
        result = run_script(
            RUN_CONFORMAL, "--top", "m", "--rtl", str(flist),
            "--netlist", str(netlist), "--outdir", "syn_rpt",
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        outdir = tmp_path / "syn_rpt"
        assert list(outdir.glob("conformal_m_*.log"))
        dofiles = list(outdir.glob("conformal_m_*.do"))
        assert dofiles and "read design -golden" in dofiles[0].read_text()
        replay = outdir / "replay" / "run_conformal_m_latest.sh"
        assert replay.exists()
        # v0.14.3: Cadence spells the switch -64 (not Synopsys' -64bit) and requires
        # -nogui for a batch run — see test_eda_tool_invocations.py.
        assert "lec -nogui -dofile" in replay.read_text()

    def test_run_formality_happy_path(self, tmp_path):
        sv = tmp_path / "m.sv"
        sv.write_text("module m; endmodule\n")
        flist = tmp_path / "f.f"
        flist.write_text(str(sv) + "\n")
        netlist = tmp_path / "n.v"
        netlist.write_text("module m; endmodule\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "fm_shell", "echo VERIFICATION PASSED")
        result = run_script(
            RUN_FORMALITY, "--top", "m", "--rtl", str(flist),
            "--netlist", str(netlist), "--outdir", "syn_rpt",
            env=_env_with(fake_bin), cwd=str(tmp_path), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        outdir = tmp_path / "syn_rpt"
        replay = outdir / "replay" / "run_formality_m_latest.sh"
        assert replay.exists()
        assert "fm_shell -64bit -f" in replay.read_text()

    def test_merge_coverage_lcov_valid_merge(self, tmp_path):
        reg = tmp_path / "sim" / "regression"
        reg.mkdir(parents=True)
        (reg / "seed_1.info").write_text("TN:t\nend_of_record\n")
        (reg / "seed_2.info").write_text("TN:t\nend_of_record\n")
        fake_bin = tmp_path / "bin"
        log = tmp_path / "lcov_args.log"
        _make_fake_tool(fake_bin, "lcov", f'printf "%s\\n" "$@" >> "{log}"')
        _make_fake_tool(fake_bin, "genhtml", "echo genhtml ok")
        result = run_script(
            MERGE_COVERAGE,
            env=_env_with(fake_bin, FORMAT="lcov", OUTPUT=str(tmp_path / "merged.info")),
            cwd=str(tmp_path), timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert "Merged 2 coverage files" in result.stdout
        args = log.read_text()
        assert str(reg / "seed_1.info") not in args  # find yields relative paths
        assert "--add-tracefile" in args
        assert "sim/regression/seed_1.info" in args
        assert "sim/regression/seed_2.info" in args


class TestRatProjectRootOverride:
    """RAT_PROJECT_ROOT set -> root honored; unset -> $(pwd) (old behavior)."""

    IVERILOG_FAKE = (
        "out=''; while [ $# -gt 0 ]; do "
        "if [ \"$1\" = '-o' ]; then out=\"$2\"; shift 2; continue; fi; shift; done; "
        '[ -n "$out" ] && : > "$out"'
    )

    def test_run_sim_honors_rat_project_root(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        (proj / "m.sv").write_text("module m; endmodule\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "iverilog", self.IVERILOG_FAKE)
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "m", "--compile-only",
            "--outdir", "simout", "m.sv",
            env=_env_with(fake_bin, RAT_PROJECT_ROOT=str(proj)),
            cwd=str(other), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert (proj / "simout").exists()
        assert not (other / "simout").exists()

    def test_run_sim_unset_uses_pwd(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        (other / "m.sv").write_text("module m; endmodule\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "iverilog", self.IVERILOG_FAKE)
        result = run_script(
            RUN_SIM, "--sim", "iverilog", "--top", "m", "--compile-only",
            "--outdir", "simout", "m.sv",
            env=_env_with(fake_bin),
            cwd=str(other), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert (other / "simout").exists()
        assert not (proj / "simout").exists()

    def test_run_lint_honors_rat_project_root(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        (proj / "m.sv").write_text("module m; endmodule\n")
        (proj / "f.f").write_text("m.sv\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "verilator", 'echo VERILATOR_FAKE "$@"')
        result = run_script(
            RUN_LINT, "--tool", "verilator", "--top", "m",
            "-f", "f.f", "--outdir", "lint_out",
            env=_env_with(fake_bin, RAT_PROJECT_ROOT=str(proj)),
            cwd=str(other), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        replay = proj / "lint_out" / "replay" / "run_lint_verilator_latest.sh"
        assert replay.exists()
        assert str(proj / "m.sv") in replay.read_text()
        assert not (other / "lint_out").exists()

    def test_run_syn_honors_rat_project_root(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        (proj / "m.sv").write_text("module m; endmodule\n")
        (proj / "f.f").write_text("m.sv\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "dc_shell", 'echo DC_FAKE "$@"')
        result = run_script(
            RUN_SYN, "--allow-unmapped", "--tool", "dc_shell", "--top", "m",
            "-f", "f.f", "--outdir", "syn_out",
            env=_env_with(fake_bin, RAT_PROJECT_ROOT=str(proj)),
            cwd=str(other), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert (proj / "syn_out" / "scr").exists()
        assert list((proj / "syn_out" / "scr").glob("dc_syn_m_*.tcl"))
        assert not (other / "syn_out").exists()

    def test_run_cdc_structural_honors_rat_project_root(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        (proj / "m.sv").write_text(
            "module m(input logic sys_clk, input logic axi_clk); endmodule\n"
        )
        (proj / "f.f").write_text("m.sv\n")
        result = run_script(
            RUN_CDC, "--tool", "structural", "-f", "f.f", "--outdir", "cdc_out",
            env=_env_with(None, RAT_PROJECT_ROOT=str(proj)),
            cwd=str(other), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert list((proj / "cdc_out").glob("cdc_structural_*.log"))
        assert not (other / "cdc_out").exists()

    @pytest.mark.parametrize("svlens", [False, True])
    def test_run_cdc_structural_without_an_analysis_is_incomplete(self, tmp_path, svlens):
        (tmp_path / "m.sv").write_text("module m(input logic a_clk, input logic b_clk); endmodule\n")
        tools = tmp_path / "bin"
        _make_fake_tool(tools, "python3", f'exec "{sys.executable}" "$@"')
        if svlens:
            _make_fake_tool(tools, "svlens")
        result = run_script(RUN_CDC, "--tool", "structural", "--top", "m", "m.sv", cwd=str(tmp_path), timeout=20,
                            env={"PATH": f"{tools}:/usr/bin:/bin", "RAT_PROJECT_ROOT": str(tmp_path)})
        assert result.returncode == 0, result.stderr
        assert ("Result:   INCOMPLETE" in result.stdout) == (not svlens)

    def test_run_conformal_honors_rat_project_root(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        (proj / "m.sv").write_text("module m; endmodule\n")
        (proj / "f.f").write_text("m.sv\n")
        (proj / "n.v").write_text("module m; endmodule\n")
        fake_bin = tmp_path / "bin"
        _make_fake_tool(fake_bin, "lec", 'echo RAT_CONFORMAL_EQUIVALENT "$@"')
        result = run_script(
            RUN_CONFORMAL, "--top", "m", "--rtl", "f.f", "--netlist", "n.v",
            env=_env_with(fake_bin, RAT_PROJECT_ROOT=str(proj)),
            cwd=str(other), timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert list((proj / "syn" / "rpt").glob("conformal_m_*.log"))
        assert not (other / "syn").exists()

    def test_run_regression_uvm_honors_rat_project_root(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        rtl = proj / "rtl"
        rtl.mkdir()
        (rtl / "m.sv").write_text("module m; endmodule\n")
        (rtl / "filelist_top.f").write_text("rtl/m.sv\n")
        fake_bin = tmp_path / "bin"
        # Fake vcs: create an executable simv at the -o target so run_seed works.
        _make_fake_tool(
            fake_bin, "vcs",
            "out=''; while [ $# -gt 0 ]; do "
            "if [ \"$1\" = '-o' ]; then out=\"$2\"; shift 2; continue; fi; shift; done; "
            'if [ -n "$out" ]; then printf \'#!/usr/bin/env bash\\n'
            'cov=\"\"\\n'
            'while [ $# -gt 0 ]; do if [ \"$1\" = \"-cm_dir\" ]; then cov=\"$2\"; shift 2; else shift; fi; done\\n'
            '[ -n \"$cov\" ] && mkdir -p \"$cov\"\\n'
            'echo RAT_SIM_PASS\\n\' > "$out"; '
            'chmod +x "$out"; fi',
        )
        _make_fake_tool(
            fake_bin, "urg",
            "out=''; while [ $# -gt 0 ]; do "
            "if [ \"$1\" = '-report' ]; then out=\"$2\"; shift 2; continue; fi; shift; done; "
            '[ -n "$out" ] && mkdir -p "$out" && echo "fake coverage" > "$out/dashboard.txt"',
        )
        result = run_script(
            RUN_REGRESSION_UVM, "--sim", "vcs", "--seeds", "42",
            "--parallel", "1", "--module", "topx",
            env=_env_with(fake_bin, RAT_PROJECT_ROOT=str(proj)),
            cwd=str(other), timeout=30,
        )
        assert result.returncode == 0, result.stderr
        results_dir = proj / "sim" / "uvm" / "regression"
        assert results_dir.exists()
        reports = list(results_dir.glob("regression_topx_*.json"))
        assert reports
        assert '"verdict": "PASS"' in reports[0].read_text()
        assert not (other / "sim").exists()
