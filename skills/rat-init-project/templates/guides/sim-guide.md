# Simulation & Verification

## 4-Tier Testing Hierarchy

| Tier | Name | Skill | Scope | Prerequisite |
|------|------|-------|-------|-------------|
| 1 | Smoke Test | `rtl-p4-implement` Wave 4 | Connectivity, R/W, basic ops | Lint pass |
| 2 | Unit Test | `rtl-p4s-unit-test` | Ref model comparison, uarch features | Tier 1 pass |
| 3 | Module Regression | `rtl-p5s-func-verify` | cocotb multi-seed, coverage closure | Tier 2 pass |
| 4 | Integration | `rtl-p5s-integration-test` | Cross-module data flow, end-to-end | Tier 3 pass or PARTIAL_PASS |

**Progression rules:**
- Each tier must PASS (or PARTIAL_PASS for Tier 3→4) before proceeding to the next
- On FAIL: fix via `rtl-p4s-bugfix`, re-verify at the failing tier
- Tier 3 provides multi-seed regression via `rtl-p5s-func-verify`
- Coverage targets (Tier 3): line >= 90%, toggle >= 80%, FSM >= 70%
- **SVA/Coverpoint**: write the properties once, then judge from the measured result (proof, counterexample, or coverage). Confidence does not pass a failing measurement. Name what is still open. A further pass runs only when the user asks.

## TB File Naming

```
sim/{module}/
├── tb_{module}_smoke.sv     # Tier 1: smoke test
├── tb_{module}.sv           # Tier 2: unit test (SV)
├── test_{module}.py         # Tier 3: cocotb regression
└── Makefile                 # cocotb Makefile
sim/top/                     # Tier 4: integration tests
├── tb_top_integration.sv
└── test_top_integration.py
```

## Simulator Selection

| Simulator | When to Use | Strengths |
|-----------|-------------|-----------|
| **verilator** (default) | All simulation unless fallback needed | Fast (compiled), lint, coverage |
| **iverilog** (fallback) | 4-state X/Z sim, delay-based, verilator-unsupported SV | Full 4-state, delay modeling |

## Execution Commands

```bash
# SV testbench (simulator-agnostic)
# The filelist has the RTL and its packages; add only the testbench
make sim TOP={module}_top  # sim/{module}/tb_{module}.sv (TOP={module} also works)
scripts/run_sim.sh --sim verilator --top tb_{module} --outdir sim/{module} --trace \
  -f rtl/filelist_{module}.f sim/{module}/tb_{module}.sv
scripts/run_sim.sh --help  # Full options

# cocotb
make -C sim/{module} sim SIM=verilator TOPLEVEL={module}_top MODULE=test_{module}
# Fallback: SIM=icarus. Coverage of one run: add COVERAGE=1 (only verilator)
make sim_regression PREF_SIM=verilator TOP={module}_top BLK={module} SEEDS="1 42 123" COVERAGE=1   # multi-seed

# Waveform viewer (--trace writes the VCD in --outdir)
gtkwave sim/{module}/tb_{module}.vcd
```

## Phase 4 Parallel Streams

```
Stream A: RTL coding (wave-based) → lint → unit TB (sim/{module}/) → unit sim
Stream B: SVA skeletons + CDC topology + TB skeletons (from uarch, parallel with A)
Merge: Phase 4→5 Gate (Stream A PASS + Stream B artifacts ready)
```

## Other Directories

- `formal/` — SVA formal verification (.sby configs)
- `lint/cdc/` — CDC analysis reports
- `sim/uvm/` — UVM testbenches (commercial sim required)
- `sim/bugs/{bug_id}/` — Bug reproduction TBs + root_cause.md
- `sim/regression/run_*/` — Multi-seed regression outputs, one directory per run
- `sim/coverage/{module}/` — Merged coverage (merged.dat, merged.info, annotated/, html/)
- `sim/conformance/` — Conformance test outputs (RTL vs golden)
- `sim/consistency/` — 3-way model consistency check outputs

<!-- rat-version: 1.0.2 -->
