"""Tests for parse_yosys_stat.py — Yosys synthesis output parser."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# Add script to path
SCRIPT_DIR = Path(__file__).resolve().parent.parent.parent / "skills" / "rtl-synth-check" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from parse_yosys_stat import parse_stat_output, generate_verdict


# 'stat -liberty' of Yosys 0.68 for two instances of an 8-bit latch and an 8-bit register.
LIBERTY_STAT = """\
13. Printing statistics.

=== h ===

        +----------Local Count, excluding submodules.
        |        +-Local Area, excluding submodules.
        |        | 
       31        - wires
       66        - wire bits
       32     50.4 cells
        8       36   DFF_X1
       16        8   INV_X1
        8      6.4   NAND2_X1
        2        - submodules
        2        -   lat

   Area for cell type $_DLATCH_P_ is unknown!

   Chip area for module '\\h': 50.400000
     of which used for sequential elements: 36.000000 (71.43%)

=== lat ===

        4        - wires
       18        - wire bits
        8        - cells
        8        -   $_DLATCH_P_

   Area for cell type $_DLATCH_P_ is unknown!

=== design hierarchy ===

       48     50.4 h
        8        - lat

       39        - wires
      102        - wire bits
        -        - memories
        -        - processes
       48     50.4 cells
       16        -   $_DLATCH_P_
        8       36   DFF_X1
       16        8   INV_X1
        8      6.4   NAND2_X1
        2        - submodules
        2        -   lat

   Area for cell type $_DLATCH_P_ is unknown!

   Chip area for top module '\\h': 50.400000
     of which used for sequential elements: 36.000000 (71.43%)
"""


class TestParseStatOutput:
    """Tests for parse_stat_output()."""

    def test_area_column_of_a_mapped_report(self):
        result = parse_stat_output(LIBERTY_STAT)
        assert result["wires"] == 39 and result["wire_bits"] == 102
        assert result["total_cells"] == 48
        assert result["cells"] == {"$_DLATCH_P_": 16, "DFF_X1": 8, "INV_X1": 16, "NAND2_X1": 8}
        assert result["latches_found"] == 16
        assert result["area_um2"] == pytest.approx(50.4)
        assert generate_verdict(result) == "FAIL: 16 inferred latch(es) detected"

    def test_cell_without_a_library_area_is_named(self):
        text = LIBERTY_STAT.replace("$_DLATCH_P_", "$_TBUF_")
        result = parse_stat_output(text)
        assert result["cells_without_area"] == ["$_TBUF_"]
        assert generate_verdict(result).startswith("WARN") and "$_TBUF_" in generate_verdict(result)
        assert generate_verdict(parse_stat_output(
            "\n".join(line for line in text.splitlines() if "unknown" not in line))) == "PASS"

    @pytest.mark.parametrize("name", ["$scopeinfo", "$print", "$check", "$assert"])
    def test_bookkeeping_cells_are_not_hardware(self, name):
        """'--flatten' leaves one $scopeinfo per instance, $display leaves $print."""
        text = f"""\
=== top ===
       10       36 cells
        2        -   {name}
        8       36   DFF_X1

   Area for cell type {name} is unknown!

   Chip area for module '\\top': 36.000000
"""
        result = parse_stat_output(text)
        assert result["total_cells"] == 8 and result["cells"] == {"DFF_X1": 8}
        assert generate_verdict(result) == "PASS"
        empty = "\n".join(line for line in text.splitlines() if "DFF" not in line).replace("10       36", "2        -")
        assert generate_verdict(parse_stat_output(empty)).startswith("FAIL: no cells")

    @pytest.mark.parametrize("area", ["", "       72"])
    def test_submodule_is_not_a_cell(self, area):
        name = r"$paramod\lat_ctrl_latch\W=s32'00000000000000000000000000010000"
        result = parse_stat_output(f"""\
=== design hierarchy ===
       16{area} d_top
       16{area} {name}

       16{area} cells
       16{area}   DFF
        1{area} submodules
        1{area}   {name}

   Chip area for top module '\\d_top': 72.000000
""")
        assert result["cells"] == {"DFF": 16} and result["concerns"] == []
        assert generate_verdict(result) == "PASS"

    def test_old_report_names_a_submodule_as_a_cell_without_area(self):
        text = """\
=== ffs ===

   Number of cells:                  2
     DFF_X1                          2

   Chip area for module '\\ffs': 9.000000

=== top ===

   Number of cells:                  1
     ffs                             1

   Area for cell type \\ffs is unknown!

=== design hierarchy ===

   top                               1
     ffs                             1

   Number of cells:                  2
     DFF_X1                          2

   Chip area for top module '\\top': 9.000000
"""
        assert generate_verdict(parse_stat_output(text)) == "PASS"
        # A macro has no table of its own.
        assert parse_stat_output(text.replace("type \\ffs", "type \\sram"))["cells_without_area"] == ["\\sram"]

    def test_last_table_of_an_old_hierarchical_report(self):
        """Older Yosys lists submodules among the cells of a module, and the whole design last."""
        result = parse_stat_output("""\
13. Printing statistics.

=== d_top ===

   Number of wires:                  4
   Number of cells:                  3
     DFF_X1                          1
     lat_ctrl_latch                  2

   Chip area for module '\\d_top': 4.500000

=== lat_ctrl_latch ===

   Number of wires:                  3
   Number of cells:                 17
     $_TBUF_                         1
     DFF_X1                         16

   Area for cell type $_TBUF_ is unknown!

   Chip area for module '\\lat_ctrl_latch': 72.000000

=== design hierarchy ===

   d_top                             1
     lat_ctrl_latch                  2

   Number of wires:                 10
   Number of cells:                 35
     $_TBUF_                         2
     DFF_X1                         33

   Chip area for top module '\\d_top': 148.500000
""")
        assert result["cells"] == {"$_TBUF_": 2, "DFF_X1": 33}
        assert result["total_cells"] == 35 and result["latches_found"] == 0
        assert generate_verdict(result).startswith("WARN") and result["cells_without_area"] == ["$_TBUF_"]

    def test_basic_cells_parsed(self, yosys_stat_output):
        result = parse_stat_output(yosys_stat_output)
        assert result["cells"]["$_DFF_P_"] == 16
        assert result["cells"]["$_DFF_PN1_"] == 8
        assert result["cells"]["$add"] == 4
        assert result["cells"]["$mux"] == 12
        assert result["cells"]["$not"] == 2

    def test_total_cells(self, yosys_stat_output):
        result = parse_stat_output(yosys_stat_output)
        assert result["total_cells"] == 16 + 8 + 4 + 12 + 2

    def test_current_yosys_count_first_statistics_are_parsed(self):
        # Given: the statistics format emitted by Yosys 0.63.
        text = """\
6. Printing statistics.

=== adder ===

        +----------Local Count, excluding submodules.
        |
       43 wires
       65 wire bits
        3 public wires
       25 public wire bits
        3 ports
       25 port bits
       49 cells
       15   $_ANDNOT_
        2   $_AND_
        7   $_NAND_
"""

        # When: the current report is parsed.
        result = parse_stat_output(text)

        # Then: aggregate and per-type counts come from the report.
        assert result["wires"] == 43
        assert result["wire_bits"] == 65
        assert result["total_cells"] == 49
        assert result["cells"] == {
            "$_ANDNOT_": 15,
            "$_AND_": 2,
            "$_NAND_": 7,
        }

    def test_current_yosys_design_hierarchy_latch_is_parsed(self):
        # Given: local module counts followed by the aggregate hierarchy block.
        text = """\
=== top ===
        3 wires
        1 submodules
        1   leaf

=== leaf ===
        3 wires
        1 cells
        1   $add

=== design hierarchy ===
        6 wires
        2 cells
        1   $add
        1   $_DLATCH_P_
"""

        # When: the current hierarchical report is parsed.
        result = parse_stat_output(text)

        # Then: final aggregate counts drive latch detection.
        assert result["wires"] == 6
        assert result["total_cells"] == 2
        assert result["latches_found"] == 1
        assert any("CRITICAL" in concern for concern in result["concerns"])

    def test_wire_counts_not_parsed_before_statistics(self, yosys_stat_output):
        """Wire counts appear before 'Statistics' in Yosys output and are
        only parsed after the parser sees 'Statistics' or 'Number of cells:'.
        In the standard fixture, wires appear ABOVE Statistics, so they're missed."""
        result = parse_stat_output(yosys_stat_output)
        assert result["wires"] == 0  # Known limitation: wires before Statistics

    def test_wire_counts_after_statistics(self):
        """Wire counts ARE parsed when they appear after 'Number of cells:'."""
        text = """\
   Number of cells:                 42

   Number of wires:                 42
   Number of wire bits:            256

   Statistics:
     $_DFF_P_                       16
"""
        result = parse_stat_output(text)
        assert result["wires"] == 42
        assert result["wire_bits"] == 256

    def test_no_latches_in_clean_design(self, yosys_stat_output):
        result = parse_stat_output(yosys_stat_output)
        assert result["latches_found"] == 0

    def test_latch_detection(self, yosys_stat_with_latches):
        result = parse_stat_output(yosys_stat_with_latches)
        assert result["latches_found"] == 2
        assert any("CRITICAL" in c and "latch" in c for c in result["concerns"])

    def test_multiplier_concern(self):
        text = """\
   Statistics:
     $mul                            3
     $_DFF_P_                        1
"""
        result = parse_stat_output(text)
        assert any("multiplier" in c for c in result["concerns"])

    def test_memory_info(self):
        text = """\
   Statistics:
     $mem                            2
     $_DFF_P_                        1
"""
        result = parse_stat_output(text)
        assert any("memory" in c.lower() for c in result["concerns"])

    def test_area_parsing(self):
        text = """\
   Statistics:
     $_DFF_P_                        4
   Chip area for top_module: 1234.56
"""
        result = parse_stat_output(text)
        assert result["area_um2"] == pytest.approx(1234.56)

    def test_empty_input(self):
        result = parse_stat_output("")
        assert result["total_cells"] == 0
        assert result["latches_found"] == 0
        assert result["wires"] == 0

    def test_no_statistics_section(self):
        text = "Some random text\nwithout Statistics keyword\n"
        result = parse_stat_output(text)
        assert result["total_cells"] == 0


class TestGenerateVerdict:
    """Tests for generate_verdict()."""

    def test_pass_clean_design(self, yosys_stat_output):
        result = parse_stat_output(yosys_stat_output)
        assert generate_verdict(result) == "PASS"

    def test_fail_latches(self, yosys_stat_with_latches):
        result = parse_stat_output(yosys_stat_with_latches)
        verdict = generate_verdict(result)
        assert verdict.startswith("FAIL")
        assert "latch" in verdict.lower()

    def test_fail_empty_design(self, yosys_stat_empty):
        result = parse_stat_output(yosys_stat_empty)
        verdict = generate_verdict(result)
        assert verdict.startswith("FAIL")
        assert "no cells" in verdict.lower()

    def test_fail_zero_cells(self):
        result = {"latches_found": 0, "total_cells": 0}
        verdict = generate_verdict(result)
        assert verdict.startswith("FAIL")


class TestSeveralLogs:
    CLEAN = "=== fifo ===\n  1 cells\n  1   DFF_X1\n  Chip area for module 'fifo': 4.5\n"
    LATCH = CLEAN.replace("DFF_X1", "$_DLATCH_P_")

    def parse(self, folder, *names):
        script = SCRIPT_DIR / "parse_yosys_stat.py"
        return subprocess.run([sys.executable, str(script), *names, "--output", "out.json"],
                              cwd=folder, capture_output=True, text=True)

    def test_newest_log_is_parsed_and_named(self, tmp_path):
        old, new = "yosys_fifo_20270101_100000.log", "yosys_fifo_20270101_110000.log"
        for age, (name, text) in enumerate([(new, self.LATCH), (old, self.CLEAN)]):
            (tmp_path / name).write_text(text)
            os.utime(tmp_path / name, (1000 - age, 1000 - age))
        result = self.parse(tmp_path, old, new)
        assert result.returncode == 1, result.stdout
        assert f"Log: {new}" in result.stdout and "Latches: 1" in result.stdout
        assert json.loads((tmp_path / "out.json").read_text())["source_file"] == new

    def test_logs_of_two_tops_are_refused(self, tmp_path):
        names = ["yosys_fifo_20270101_100000.log", "yosys_fifo_top_20270101_110000.log"]
        for name in names:
            (tmp_path / name).write_text(self.CLEAN)
        result = self.parse(tmp_path, *names)
        assert result.returncode == 2 and "yosys_fifo, yosys_fifo_top" in result.stderr
        assert not (tmp_path / "out.json").exists()

    def test_guide_command_reads_one_top(self, tmp_path):
        """fifo_top_wrap begins with the name of fifo_top."""
        guide = SCRIPT_DIR.parents[1] / "rat-init-project" / "templates" / "guides" / "syn-guide.md"
        command = next(line for line in guide.read_text().splitlines() if "parse_yosys_stat.py" in line)
        command = command.replace("{plugin_root}", str(SCRIPT_DIR.parents[2])).replace("{module}", "fifo")
        logs = tmp_path / "syn" / "log"
        logs.mkdir(parents=True)
        names = ["yosys_fifo_top_20270101_100000.log", "yosys_fifo_top_20270101_110000.log",
                 "yosys_fifo_top_wrap_20270101_120000.log", "yosys_fifo_top_2_20270101_120000.log"]
        for age, name in enumerate(names):
            (logs / name).write_text(self.CLEAN)
            os.utime(logs / name, (1000 + age, 1000 + age))
        result = subprocess.run(["bash", "-c", command], cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert f"Log: syn/log/{names[1]}" in result.stdout
