# Checker qualification

Keep a per-module table in `reviews/phase-5-verify/qualification-{module}.md`:
AC, checker ID and file:line, blind interpretation, spec delta, trigger/full
cover witnesses, mutation result and log paths. Reuse rows only for identical
requirements, checker, harness, RTL, oracle, command and seed. Report a gap
rather than inventing evidence. These diagnostics never replace P5 evidence.

## Independent read-back

1. **Blind mode.** Give a fresh formal-reviewer only the checker expressions,
   relevant declarations, helper definitions, clock/reset and constraints.
   Strip explanatory comments and requirement prose. Return one row per ID:
   sampling event, disable/abort, trigger, earliest/latest response, expected
   values, overlap/ordering, and one trace that should fail. Mark unresolved
   dependencies UNKNOWN. Do not infer missing behavior. Stop here in blind mode.
2. Freeze those rows. In normal review compare them with the original REQ/AC,
   not the RTL. Classify MATCH, WEAKER, STRONGER, DIFFERENT or UNKNOWN; cite
   a distinguishing trace where possible. Check the OSS harness separately.
   Track implementation-only checks separately from spec obligations. If no
   independent context is available, mark NOT_REVIEWED. Read-back is not proof.
3. For each critical implication link trigger and full-sequence cover evidence.
   Record missing witnesses and depth limits; a bounded miss is not proof of
   unreachability. Return mismatches to the owner; do not relax the requirement.

## Targeted mutation

Pick one plausible non-equivalent RTL fault per selected high-risk AC, such as
a dropped valid, an off-by-one bound or an incorrect stall enable. Use an
existing simulation point ID, deterministic seed and a reviewed local command
that rebuilds from the listed files and emits one RAT_CHECK_POINT per ID.
Example from the project root (replace paths, fragment and ID):

```sh
python3 {plugin_root}/scripts/qualify_checker.py \
  --input rtl/limit.sv --input sim/tb.sv --rtl rtl/limit.sv \
  --old 'count >= LIMIT' --new 'count > LIMIT' --point limit.reached \
  --out reviews/phase-5-verify/limit-mutant-01 -- \
  sh -ec 'iverilog -g2012 -s tb -o simv rtl/limit.sv sim/tb.sv; vvp simv'
```

Use a new output directory per pair. Each build runs in a fresh temporary
directory. Use only local relative sources; no shared build caches, project
evidence writers or absolute DUT paths. The command is trusted, not sandboxed.
Check that it actually compiles the edited RTL. Do not edit the production tree.
A clean, exercised baseline is required. Killed (exit 0) means the target
reported a failure; survived (1) means the target completed without detecting
the edit on a passing run. Inconclusive (2) includes missing evidence or a
failed baseline. Retain result.json and both available logs. Investigate a
survivor for equivalent behavior, insufficient stimulus or a weak checker.
For formal-only points mark simulation mutation N/A. No mutation result can
clear a failing regression or prove a property.

## Bug neighborhood

Use the confirmed reproducer as the center. Have coverage-analyst select legal
adjacent values, symmetric boundaries and timing offsets from the contract.
Cross the two axes needed to expose the bug, not every unrelated dimension.
For FIFO simultaneous push/pop at full, try occupancy 0, 1, depth-1 and depth
against push-only, pop-only and both; account for rejected requests explicitly.
Document infeasible combinations with a reason.

Have testbench-dev add a separate directed or biased test for the selected
bins and a check of the expected result at each sampled event. Keep the
original reproducer unchanged. Run one pass with the configured simulator.
Record bug ID, AC, bin, stimulus, expected outcome, observed hits, completed
checks, failures and log path in the bugfix decision note. A hit without a
completed check is a gap. Pass unhit bins to coverage-analyst for the existing
P5 gap pass. Report new failures before returning to the parent workflow.
