---
name: rtl-p4s-bugfix
description: "P4 RTL bug fix with a test that fails before the fix and passes after it; lint-only is never complete. Use for 'fix RTL bug' or Phase 5-to-4 feedback."
user-invocable: true
---

Delegate using the current host as described in `{plugin_root}/runtime/model-selection.md`.

<Purpose>
A workflow skill that enforces the design-to-verification flow when fixing RTL bugs.
A fix is complete when a test that failed on the unmodified RTL passes on the fixed RTL — not just lint.

**Core principle: lint is only a syntax check, not evidence of functional correctness.**

This skill integrates with the PostToolUse:Edit hook tracking system.
Modified .sv files are automatically tracked, and session termination is blocked without functional verification.
</Purpose>

<Use_When>
- Fixing RTL bugs found during Phase 4 review
- Fixing functional errors in RTL modules
- Adding or modifying functionality in existing RTL
- Fixing integration bugs spanning multiple modules
- **Phase 5→4 Feedback Loop**: Automatic fix path invoked when Phase 5 verification FAILs
</Use_When>

<Do_Not_Use_When>
- Coding convention changes only (e.g., port renaming with no functional change) → use rtl-p4s-refactor
- Writing a new module from scratch → use rtl-p4-implement
- Lint cleanup with no functional change (e.g., removing unused signals) → use rtl-p4s-refactor
</Do_Not_Use_When>

<Why_This_Exists>
Born from a previous session where 9 RTL bugs were fixed with only lint runs, skipping TB/simulation entirely.
Passing lint is merely "compilation success" — simulation is required to prove the fix.

**Anti-pattern example:**
- 312 lines of RTL modified across 5 Waves → only verilator --lint-only executed → 0 TBs, 0 simulations
- Result: declared "complete" with zero functional correctness verification
</Why_This_Exists>

<Delegation>
The orchestrator handles analysis, the pre-fix failing run, fix+lint, the passing rerun,
Phase 5→4 feedback return, parallel UNIT_FIX across modules, and lesson-learned recording.

All policies, checklists, escalation rules, and parallel fix decision logic are defined
in the policy embedded in the orchestrator.

## Execution

Task(subagent_type="rtl-agent-team:p4s-bugfix-orchestrator",
     prompt="Execute RTL bug fix cycle. Bug description: $ARGUMENTS")

Do not perform any work directly.
The orchestrator manages the full analyze → failing test → fix → lint → passing test cycle.

## Output

- Fixed RTL file(s) with lint re-pass confirmation
- Reproduction test with its FAIL on unmodified RTL and PASS on the fixed RTL (or the CDC/formal report)
- Or "not reproduced", with the command and log and no RTL change
- `.rat/scratch/phase-4/bugfix-decision-{N}.md` — decision record documenting root cause, fix rationale, and verification evidence

## Not reproduced

When the orchestrator returns "not reproduced" for every reported bug, with the command, the log and its PASS,
and no RTL was changed, there is nothing to fix. Report that to the user, then set `all_complete` to true in
`.rat/state/skill-active.json` if its `skill` is `rtl-p4s-bugfix`: the completion gate cannot see this
result and would ask for a fix.
In every other case the loop stays open until `fix-applied`, `lint-pass` and `test-pass` are met.
</Delegation>
