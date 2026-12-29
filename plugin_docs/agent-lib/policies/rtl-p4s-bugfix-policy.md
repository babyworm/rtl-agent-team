# RTL Bug Fix Policy

## Fix Sequence (per module)

1. **Analyze** → root cause and affected modules
2. **Fail** → add the reproduction to the module's existing testbench, keeping its format and signal names. Run it once on unmodified RTL. The run must fail with the reported symptom; a compile error is not a reproduction.
   - A CDC or formal tool report, or an already recorded failing run on this RTL, is also failing evidence.
   - If it passes, report "not reproduced" with the command and log, and stop before changing RTL.
3. **Fix + Lint** → modify RTL, then `lint/scripts/run_lint.sh` with the module's filelist (max 3 lint rounds)
4. **Pass** → rerun the unchanged bench with the same simulator, top and arguments; ALL tests must PASS. After a CDC or formal report, rerun that tool and the module's testbench.

Lint is necessary, NOT sufficient. A PASS without the earlier FAIL does not show that the fix works.

## Parallel UNIT_FIX Decision Tree

| Failure Pattern | Handling | Parallelism |
|----------------|----------|-------------|
| Different modules, UNIT_FIX | Parallel rtl-p4s-bugfix, one per module | `run_in_background: true` |
| Same module, multiple failures | Sequential within single task | No |
| INTEGRATION_FIX (cross-module) | Always sequential | No |
| Mixed UNIT_FIX + INTEGRATION_FIX | INTEGRATION_FIX first, then UNIT_FIX in parallel | Partial |

The cycle is complete ONLY after ALL parallel fixes pass step 4.

## Phase 5→4 Feedback Mode

| Fix Type | After Fix | Re-verify |
|----------|-----------|-----------|
| UNIT_FIX (SVA fail) | lint → unit sim | Only affected Phase 5 sub-phase |
| UNIT_FIX (sim fail) | lint → same unit sim | Only affected Phase 5 sub-phase |
| INTEGRATION_FIX | lint → unit sim + integration sim | 5b + 5c |

In feedback mode: lesson-learned recording is **mandatory** (not just recommended).

## Escalation & Stop Conditions

- Lint fails 3 times → escalate to rtl-architect for design review
- Cannot write TB (no ref model) → write minimal self-checking TB, report ref model requirement to user
- Simulation fails after 2 fix iterations → escalate to waveform-analyzer + rtl-bug-repro skill
- Simulator not installed → eda-runner provides installation instructions

## Advanced Rules

**Integration bugs (multi-module)**:
- Both per-module unit TBs AND top-level integration TB needed
- Unit TBs: verify individual module I/O
- Integration TB: verify data flow between modules

**When regression suite available**:
- Recommended to re-run full regression after fix
- Use rtl-p5s-func-verify skill for multi-seed verification

**Compound mode bugs (e.g., MODE_RECON)**:
- Test individual modes first, then compound mode tests, then mode transition scenarios

## Final Checklist

- [ ] Bug root cause identified
- [ ] **Failing evidence recorded on unmodified RTL, matching the reported symptom**
- [ ] RTL fix complete
- [ ] Lint passed (`lint/scripts/run_lint.sh` prints `Result: PASS`)
- [ ] **Same bench, simulator, top and arguments: all tests PASS on the fixed RTL**
- [ ] Multi-module failures classified (UNIT_FIX vs INTEGRATION_FIX)
- [ ] Independent UNIT_FIX modules fixed in parallel (not sequentially)
