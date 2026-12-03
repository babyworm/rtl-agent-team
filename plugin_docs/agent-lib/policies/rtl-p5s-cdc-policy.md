# CDC Verification Policy

## CDC Coding Conventions

CDC analysis MUST recognize the project clock/reset naming conventions (CLAUDE.md):
- Clocks: `clk` (single domain) or `{domain}_clk` (multiple domains, e.g., `sys_clk`, `axi_clk`, `pixel_clk`)
  - NOT `clk_i`, `clk_sys` — these are non-conformant
- Resets: `rst_n` (single domain) or `{domain}_rst_n` (multiple domains, e.g., `sys_rst_n`, `axi_rst_n`)
  - NOT `rst_ni` — this is non-conformant
- Clock/reset ports: `i_` prefix not required (exception). All other ports require `i_`/`o_`/`io_`
- Existing memory wrappers keep their declared clock pin names, including `dpreg.wclk` and `dpreg.rclk`. Trace those connections to their project clock domains.
- Synchronizer instances: `u_` prefix (e.g., `u_sync_axi_to_sys`)
- Gray code modules: `u_` prefix (e.g., `u_gray_encoder`)

If RTL uses non-conformant clock/reset names, flag as a CONVENTION VIOLATION in the report
in addition to any CDC violations.

## Escalation & Stop Conditions

- VIOLATION found → surface immediately, do NOT auto-insert synchronizers
- CONVENTION violation found → report alongside CDC violations, recommend fix before sign-off
- Clock domains cannot be determined from RTL alone → ask user for clocking architecture doc
- A missing configured CDC tool or site script leaves its check INCOMPLETE. Record any structural findings separately.

## Final Checklist

- [ ] All clock domains identified in RTL (expect `{domain}_clk` format)
- [ ] All cross-domain paths analyzed
- [ ] Non-conformant clock/reset names flagged as CONVENTION violations
- [ ] Coordinator saved the checker inventory and measured results in the report for this scope
- [ ] Constraint writer saved the matching scoped SDC and cited the requirement for each bound
- [ ] Timing report shows each required bound is effective, or that check is explicitly open
- [ ] Report links the actual engine output and any replay generated for this run
- [ ] RTL not modified
- [ ] Violation count reported to user

## Synchronizer Type Selection Guide

| Crossing Type | Recommended Synchronizer |
|---------------|-------------------------|
| Single-bit control | 2-FF synchronizer (3-FF for high-freq) |
| Multi-bit counter | Gray code FIFO |
| Multi-bit data bus | Handshake (REQ/ACK) or MUX synchronizer |
| Single-cycle pulse | Pulse synchronizer (toggle-based) |
| Bulk data (cross-domain R+W) | Dual-clock SRAM with an ownership protocol (e.g. async FIFO pointers) |
| Reset signal | Async assert, sync deassert reset synchronizer |

### Dual-Port SRAM as CDC Boundary

Trace each dual-clock memory's connected write and read clocks. The starter `dpreg`
uses `wclk` and `rclk`. For an existing `sram_dp` or custom wrapper, use the clock
and signal names in its declaration. Independent clock domains form a CDC boundary.

- Check write data, address and enable in the write domain, and read address and enable in the read domain.
- Verify the ownership protocol prevents conflicting accesses under the memory's specified collision behavior.
- Derive timing treatment from the macro timing model and all crossings between the domains. Gray pointer paths with physical bounds need endpoint-specific constraints and remain timed.
- If used as async FIFO backend: verify gray-coded pointers cross correctly (separate 2-FF sync on pointers)

For signoff, report the checks actually completed by the configured commercial CDC engine and the target STA tool.

See `{plugin_root}/skills/rtl-p5s-cdc-verify/references/cdc-patterns.md` for SDC constraint templates, violation checklist,
and detailed synchronizer implementation guidance.
