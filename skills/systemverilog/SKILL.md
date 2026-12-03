---
name: systemverilog
description: "Project conventions for agents writing SystemVerilog RTL and verification code."
user-invocable: false
---

## Project conventions

Use IEEE 1800-2009 for synthesizable RTL and IEEE 1800-2012 for verification.
The project follows lowRISC style with these naming conventions:

- Prefix ports with `i_`, `o_` or `io_`. Clocks and active-low asynchronous resets use
  `clk` and `rst_n` or `{domain}_clk` and `{domain}_rst_n`.
- Use `snake_case` for modules and signals, `ALL_CAPS` for parameters, macros and enum
  values, and `L_` plus `ALL_CAPS` for local parameters. Use `_e` for enum types and
  `_t` for other typedefs.
- Prefix RTL instances with `u_` and generate blocks with `gen_`. UVM class handles use `m_`.
- Put one module in its matching `.sv` file. Use `*_pkg.sv` for shared types,
  `*_if.sv` for interfaces, `tb_*.sv` for testbenches and `sva_*.sv` for assertion binds.

Use the [module scaffold](templates/module-template.sv) for ANSI ports, declaration order,
`logic`, `always_ff`, `always_comb` and case defaults. Declare types and signals before
their first reference. See the [coding guide](references/coding-style-guide.md) for
detailed RTL conventions and [examples](examples/good-vs-bad.sv) for lint findings.

## Implementing the microarchitecture

Meet the specified throughput, interface latency and operator schedule. Where the schedule
leaves operator count open, share operators across non-overlapping uses while sustaining
the required rate. Prefer registered outputs when the interface budget allows that stage.
Pass dependencies into functions and tasks as arguments. Identify any unavoidable external
reads in the function or task header.

For storage, implement the P3 memory class, dimensions, concurrent accesses, clock domains,
read latency and read-during-write behavior. If an unspecified choice changes the interface or
the design's ability to meet its target, resolve that choice against the project spec and
available memory resources before changing the RTL.

For a specified SRAM, read the project filelist and wrapper declaration before writing
the instance. Reuse the matching module under its declared name and connect its actual
parameters, clock, enable, address and data ports. Name the instance `u_mem_{purpose}`.
A fresh `rat-init-project` installs these behavioral models in `rtl/common/`.

| Access pattern | Starter module | Ports |
| --- | --- | --- |
| One shared R/W port | [spreg](templates/spreg.sv) | `clk`, `i_ce`, `i_we`, `i_addr`, `i_wdata`, `o_rdata` |
| Separate read and write ports, one clock | [tpreg](templates/tpreg.sv) | `clk`, `i_wen`, `i_waddr`, `i_wdata`, `i_ren`, `i_raddr`, `o_rdata` |
| Separate read and write clocks | [dpreg](templates/dpreg.sv) | `wclk`, `rclk`, `i_wen`, `i_waddr`, `i_wdata`, `i_ren`, `i_raddr`, `o_rdata` |

All three take `DEPTH` and `WIDTH` and return data on the active read edge (one-cycle
read). Existing projects may use `sram_sp`, `sram_tp`, `sram_dp` or a custom module
for these roles. Preserve its declared interface. Add the appropriate scaffold and
its filelist entry only when the design needs a wrapper the project does not supply.

In the DC/Genus flow, the scaffolds' behavioral arrays are simulation-only. For macro area
and timing, populate the macro branch, enable its guards with `run_syn.sh --mem-process`
(TP/DP also guard on `ASIC_SYNTHESIS`), and link its characterized library with `--mem-lib`.
The runner recognizes the three starter names and `sram_sp`, `sram_tp`, `sram_dp`
by default. For a custom name, pass `--mem-module <name>`. Verify the
linked cell in the report and identify any blackboxed memory.

## Simulator compatibility

Compile with the simulator and language mode required by the project. For an Icarus
target use `-g2012`. If the installed version rejects an interface port, modport or
unpacked aggregate, use a supported representation that preserves the interface contract.
Limit portability work to the affected target and files.

For a VCS testbench reporting ICPD, check whether an `initial` block or task also writes a
variable assigned in `always_ff`. Give the variable a single writer, or use ordinary
procedural blocks when the testbench needs multiple writers.
