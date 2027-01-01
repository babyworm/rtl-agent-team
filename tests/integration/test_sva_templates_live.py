"""Run the bundled SVA scaffolds on Verilator against correct and broken DUTs.

A checker that compiles proves nothing: the scaffolds once asserted the
environment's half of the handshake and passed a DUT that lost data. Each design
is built once, and a plusarg selects the bug, so every assertion is seen to fire
and to stay quiet on the correct DUT under the same stimulus. The $isunknown
checks are out of reach here because Verilator is two-state.

The scaffolds must build on Verilator 5.020, the version Ubuntu 24.04 packages
for CI, so a syntax it rejects is a bug here, not a reason to skip.
"""

import re
import subprocess
from collections import Counter

from tests.conftest import SKILLS_DIR
from tests.integration.conftest import requires_iverilog, requires_verilator

SVA = SKILLS_DIR / "systemverilog-assertion"
BIND_TEMPLATE = SVA / "templates" / "sva-bind-template.sv"
FORMAL = SKILLS_DIR / "rtl-p5s-sva-check"
FIFO_EXAMPLE = SVA / "examples" / "fifo-sva-example.sv"
MODULE_TEMPLATE = SKILLS_DIR / "systemverilog" / "templates" / "module-template.sv"

pytestmark = requires_verilator

# Full-rate register slice: a new word enters in the cycle the old one leaves.
SLICE = """
module dut #(parameter int unsigned DATA_WIDTH = 8) (
  input  logic sys_clk, input logic sys_rst_n,
  input  logic [DATA_WIDTH-1:0] i_data, input logic i_valid, output logic o_ready,
  output logic [DATA_WIDTH-1:0] o_data, output logic o_valid, input logic i_ready
);
  logic ignore_ready, drop_valid;
  initial ignore_ready = $test$plusargs("BUG_IGNORE_READY") != 0;
  initial drop_valid   = $test$plusargs("BUG_DROP_VALID") != 0;
  assign o_ready = sys_rst_n && (!o_valid || i_ready || ignore_ready);
  always_ff @(posedge sys_clk or negedge sys_rst_n)
    if (!sys_rst_n) begin
      o_valid <= 1'b0;
      o_data  <= '0;
    end else if (o_ready) begin
      o_valid <= i_valid;
      if (i_valid) o_data <= i_data;
    end else if (drop_valid) o_valid <= 1'b0;
endmodule
"""

# Phases: full rate, random stalls, then a reset during a stall; twice over.
# The producer keeps i_valid up into reset and withdraws it on the last reset
# edge, which is legal, so an attempt that starts under reset must not count.
STREAM_TB = """
module tb;
  logic sys_clk = 0, sys_rst_n = 0, i_valid = 0, i_ready = 0, o_ready, o_valid;
  logic [7:0] i_data = 0, o_data, queue[$];
  int sent = 0, received = 0, mismatched = 0, back_to_back = 0, in_reset = 0;
  logic full_rate = 1, last_moved = 0, env_drop, env_change;
  always #5 sys_clk = !sys_clk;
  dut #(.DATA_WIDTH(8)) u_dut (.*);

  always @(posedge sys_clk)
    if (!sys_rst_n) begin
      queue.delete();
      last_moved <= 0;
      in_reset <= in_reset + 1;
      if (in_reset == 2) i_valid <= 0;
    end else begin
      in_reset <= 0;
      last_moved <= i_valid && o_ready;
      if (i_valid && o_ready && last_moved) back_to_back <= back_to_back + 1;
      if (o_valid && i_ready) begin
        received <= received + 1;
        if (queue.size() == 0 || queue.pop_front() != o_data) mismatched <= mismatched + 1;
      end
      if (i_valid && o_ready) begin
        sent <= sent + 1;
        queue.push_back(i_data);
      end
      i_ready <= full_rate || ($urandom_range(3) == 0);
      if (!i_valid || o_ready) begin
        i_valid <= full_rate || ($urandom_range(3) != 0);
        i_data  <= i_data + 1;
      end else begin
        if (env_drop) i_valid <= 0;
        if (env_change) i_data <= i_data + 1;
      end
    end

  initial begin
    env_drop   = $test$plusargs("ENV_DROP_VALID") != 0;
    env_change = $test$plusargs("ENV_CHANGE_DATA") != 0;
    repeat (3) @(posedge sys_clk);
    #1 sys_rst_n = 1;
    repeat (2) begin
      full_rate = 1;
      repeat (50) @(posedge sys_clk);
      full_rate = 0;
      repeat (200) @(posedge sys_clk);
      do @(posedge sys_clk); while (!(i_valid && o_valid && !i_ready));
      #2 sys_rst_n = 0;
      repeat (3) @(posedge sys_clk);
      #1 sys_rst_n = 1;
    end
    repeat (4) @(posedge sys_clk);
    $display("RESULT mismatched=%0d back_to_back=%0d received=%0d",
             mismatched, back_to_back, received);
    $finish;
  end
endmodule
"""

# BUG_* break the DUT. FULL_FLOW is a legal variant: a push into a full FIFO is
# accepted when a pop frees a slot in the same cycle.
FIFO = """
module sync_fifo #(parameter int unsigned DEPTH = 4, parameter int unsigned WIDTH = 8) (
  input  logic sys_clk, input logic sys_rst_n, input logic i_push, input logic i_pop,
  input  logic [WIDTH-1:0] i_wdata, output logic [WIDTH-1:0] o_rdata,
  output logic o_full, output logic o_empty, output logic [$clog2(DEPTH):0] o_count
);
  localparam int unsigned AW = $clog2(DEPTH);
  logic [WIDTH-1:0] mem [DEPTH];
  logic [AW-1:0] wptr, rptr;
  logic flow, overflow, underflow, stuck_empty, stuck_full, lost_push, lost_pop, both, push, pop;
  initial begin
    flow        = $test$plusargs("FULL_FLOW") != 0;
    overflow    = $test$plusargs("BUG_OVERFLOW") != 0;
    underflow   = $test$plusargs("BUG_UNDERFLOW") != 0;
    stuck_empty = $test$plusargs("BUG_EMPTY_LOW") != 0;
    stuck_full  = $test$plusargs("BUG_FULL_LOW") != 0;
    lost_push   = $test$plusargs("BUG_LOST_PUSH") != 0;
    lost_pop    = $test$plusargs("BUG_LOST_POP") != 0;
    both        = $test$plusargs("BUG_BOTH") != 0;
  end
  assign o_full  = 32'(o_count) == DEPTH && !stuck_full;
  assign o_empty = o_count == 0 && !stuck_empty;
  assign o_rdata = mem[rptr];
  assign push = i_push && (32'(o_count) < DEPTH || overflow || (flow && i_pop)) && !lost_push;
  assign pop  = i_pop && (o_count != 0 || underflow) && !lost_pop;
  always_ff @(posedge sys_clk or negedge sys_rst_n)
    if (!sys_rst_n) begin
      o_count <= '0;
      wptr    <= '0;
      rptr    <= '0;
    end else begin
      o_count <= o_count + (AW+1)'(push) - (AW+1)'(pop) + (AW+1)'(both && push && pop);
      if (push) begin
        mem[wptr] <= i_wdata;
        wptr      <= wptr + 1'b1;
      end
      if (pop) rptr <= rptr + 1'b1;
    end
endmodule

module tb;
  logic sys_clk = 0, sys_rst_n = 0, i_push = 0, i_pop = 0, o_full, o_empty;
  logic [7:0] i_wdata = 0, o_rdata;
  logic [2:0] o_count;
  int push_full = 0, pop_empty = 0, both_full = 0, push_of_8 = 0, pop_of_8 = 0;
  always #5 sys_clk = !sys_clk;
  sync_fifo #(.DEPTH(4), .WIDTH(8)) u_dut (.*);
  always @(posedge sys_clk) if (sys_rst_n) begin
    if (o_full && i_push && !i_pop) push_full <= push_full + 1;
    if (o_full && i_push && i_pop) both_full <= both_full + 1;
    if (o_empty && i_pop && !i_push) pop_empty <= pop_empty + 1;
  end
  always @(posedge sys_clk) begin
    i_push  <= $urandom_range(7) < push_of_8;
    i_pop   <= $urandom_range(7) < pop_of_8;
    i_wdata <= i_wdata + 1;
  end
  // Bias toward filling, then toward draining, so both limits are overrun.
  task automatic drive(input int push, input int pop);
    push_of_8 = push;
    pop_of_8  = pop;
    repeat (60) @(posedge sys_clk);
  endtask
  initial begin
    repeat (3) @(posedge sys_clk);
    #1 sys_rst_n = 1;
    repeat (2) begin
      drive(2, 7);
      drive(7, 2);
      drive(8, 8);
      drive(8, 0);
      #2 sys_rst_n = 0;
      repeat (3) @(posedge sys_clk);
      #1 sys_rst_n = 1;
    end
    repeat (4) @(posedge sys_clk);
    $display("RESULT push_full=%0d pop_empty=%0d both_full=%0d", push_full, pop_empty, both_full);
    $finish;
  end
endmodule
"""


def _build(tmp_path, **sources):
    files = []
    for name, text in sources.items():
        path = tmp_path / f"{name}.sv"
        path.write_text(text.replace("{{MODULE_NAME}}", "dut"))
        files.append(str(path))
    build = subprocess.run(
        ["verilator", "--binary", "--timing", "--assert", "-j", "2",
         "-CFLAGS", "-O0", "--top-module", "tb", "--Mdir", str(tmp_path / "obj"), *files],
        cwd=tmp_path, capture_output=True, text=True, timeout=180,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    return tmp_path / "obj" / "Vtb"


def _run(binary, *plusargs):
    """Return (failures per assertion label, RESULT counters)."""
    # Count every failure instead of stopping at the first one.
    run = subprocess.run(
        [str(binary), "+verilator+error+limit+100000", *(f"+{arg}" for arg in plusargs)],
        capture_output=True, text=True, timeout=60,
    )
    output = run.stdout + run.stderr
    result = re.search(r"RESULT (.*)", output)
    assert result, output
    failures = Counter(re.findall(r"Assertion failed in \S*?(\w+): ", output))
    assert sum(failures.values()) == output.count("Assertion failed"), output
    return failures, {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", result.group(1))}


def test_bind_template_checks_the_dut(tmp_path):
    # SKILL.md 2.2 teaches a stability property with $past; run that one as well.
    section = (SVA / "SKILL.md").read_text().split("### 2.2")[1].split("\n## ")[0]
    taught = re.search(r"^a_\w+(: assert property .*?;\n)", section, re.S | re.M).group(1)
    checker = BIND_TEMPLATE.read_text().replace("endmodule", f"a_taught{taught}endmodule", 1)
    binary = _build(tmp_path, dut=SLICE, tb=STREAM_TB, sva=checker)

    failures, result = _run(binary)
    assert result["mismatched"] == 0 and result["back_to_back"] >= 90, result
    assert not failures

    failures, result = _run(binary, "BUG_IGNORE_READY")
    assert result["mismatched"] > 0, "the seeded bug must lose data"
    assert failures["a_o_data_stable"] >= 1
    assert failures["a_taught"] >= 1

    failures, _ = _run(binary, "BUG_DROP_VALID")
    assert failures["a_o_valid_hold"] >= 1

    # A misbehaving environment is reported by the assumptions, not by the DUT checks.
    failures, _ = _run(binary, "ENV_DROP_VALID")
    assert set(failures) == {"m_i_valid_hold"}
    failures, _ = _run(binary, "ENV_CHANGE_DATA")
    assert set(failures) == {"m_i_data_stable"}


def test_phase5_property_files_check_the_dut(tmp_path):
    template = (FORMAL / "templates" / "sva-property-template.sv").read_text()
    example = (FORMAL / "examples" / "handshake-assertions.sv").read_text()
    template = template.replace("{{MODULE}}", "dut").replace("{{DOMAIN}}", "sys")
    # Verilator rejects sequence delays, so leave the covers out.
    template, example = (re.sub(r"\w+: cover property \(.*?\n  \);\n", "", text, flags=re.S)
                         for text in (template, example))
    binds = ("bind dut dut_props #(.DATA_WIDTH(DATA_WIDTH)) u_props (.*);\n"
             "bind dut handshake_props u_handshake (.*);\n")
    binary = _build(tmp_path, dut=SLICE, tb=STREAM_TB, template=template, example=example + binds)

    failures, result = _run(binary)
    assert result["mismatched"] == 0 and not failures, (result, failures)
    # One label per file: the template's, then the example's.
    for scenario, labels in (
        ("BUG_IGNORE_READY", {"data_stable_during_wait", "data_stable"}),
        ("BUG_DROP_VALID", {"valid_hold_until_ready", "valid_hold"}),
        ("ENV_DROP_VALID", {"input_valid_hold", "env_valid_hold"}),
        ("ENV_CHANGE_DATA", {"input_data_stable", "env_data_stable"}),
    ):
        failures, _ = _run(binary, scenario)
        assert labels <= set(failures), f"{scenario}: {dict(failures)}"
        if scenario.startswith("ENV"):
            assert set(failures) == labels, f"{scenario} blamed the DUT: {dict(failures)}"


def test_module_template_checks_its_own_outputs(tmp_path):
    source = MODULE_TEMPLATE.read_text()
    # rtl-coder lints after every write, so the assertions must not add a warning.
    (tmp_path / "lint").mkdir()
    (tmp_path / "lint" / "dut.sv").write_text(source.replace("{{MODULE_NAME}}", "dut"))
    lint = subprocess.run(["verilator", "--lint-only", "-Wall", "lint/dut.sv"],
                          cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert lint.returncode == 0, lint.stderr

    for correct, broken in (
        ("if (i_ready) begin", 'if (i_ready || $test$plusargs("BUG_DROP_VALID") != 0) begin'),
        ("if (i_valid && o_ready) begin",
         'if (i_valid && (o_ready || $test$plusargs("BUG_IGNORE_READY") != 0)) begin'),
    ):
        assert source.count(correct) == 1
        source = source.replace(correct, broken)
    # Without defines: the runners pass none, so a macro guard would disable the checks.
    binary = _build(tmp_path, dut=source, tb=STREAM_TB)

    failures, result = _run(binary)
    assert result["mismatched"] == 0 and result["received"] > 0, result
    assert result["back_to_back"] > 0, f"the scaffold cannot take a word in every cycle: {result}"
    assert not failures
    assert _run(binary, "BUG_DROP_VALID")[0]["a_o_valid_hold"] >= 1
    # The FSM offers the same word while the input moves on underneath it.
    assert _run(binary, "BUG_IGNORE_READY", "ENV_CHANGE_DATA")[0]["a_o_data_stable"] >= 1
    assert set(_run(binary, "ENV_DROP_VALID")[0]) == {"m_i_valid_hold"}
    assert set(_run(binary, "ENV_CHANGE_DATA")[0]) == {"m_i_data_stable"}


@requires_iverilog
def test_module_template_builds_with_icarus(tmp_path):
    """Icarus rejects `state_d = cond ? ST_A : ST_B`, which Verilator accepts."""
    (tmp_path / "dut.sv").write_text(MODULE_TEMPLATE.read_text().replace("{{MODULE_NAME}}", "dut"))
    build = subprocess.run(["iverilog", "-g2012", "-Wall", "-s", "dut", "-o", "dut.vvp", "dut.sv"],
                           cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert build.returncode == 0, build.stderr


def test_fifo_example_checks_the_dut(tmp_path):
    phase5 = (FORMAL / "examples" / "fifo-assertions.sv").read_text()
    # Verilator rejects sequence delays, so leave the cover out.
    phase5 = re.sub(r"\w+: cover property \(.*?\n  \);\n", "", phase5, flags=re.S)
    phase5 += "bind sync_fifo fifo_props #(.DEPTH(DEPTH)) u_props (.*);\n"
    binary = _build(tmp_path, dut=FIFO, sva=FIFO_EXAMPLE.read_text(), phase5=phase5)

    for variant in ((), ("FULL_FLOW",)):
        failures, result = _run(binary, *variant)
        assert min(result.values()) >= 5, f"limits not exercised: {result}"
        assert not failures

    for bug, label in (
        ("BUG_EMPTY_LOW", "a_reset_empty"),
        ("BUG_EMPTY_LOW", "a_empty_consistent"),
        ("BUG_FULL_LOW", "a_full_consistent"),
        ("BUG_OVERFLOW", "a_no_overflow"),
        ("BUG_OVERFLOW", "a_count_bounded"),
        ("BUG_UNDERFLOW", "a_no_underflow"),
        ("BUG_LOST_PUSH", "a_push_increment"),
        ("BUG_LOST_POP", "a_pop_decrement"),
        ("BUG_BOTH", "a_push_pop_stable"),
        ("BUG_EMPTY_LOW", "reset_empty"),
        ("BUG_OVERFLOW", "no_overflow"),
        ("BUG_UNDERFLOW", "no_underflow"),
    ):
        failures, _ = _run(binary, bug)
        assert failures[label] >= 1, f"{bug} did not fire {label}: {dict(failures)}"
