---
name: rtl-p5s-coverage-analyze
description: "Improve module coverage (커버리지 향상), audit missing coverpoints or fill measured gaps. Triggers 'coverage gaps', 'coverage below target', 'uncovered branches'."
user-invocable: true
argument-hint: "[module-name] [--mode closure|audit|fill]"
allowed-tools: Read, Write, Edit, Task, Grep, Glob
---

Delegate using the current host as described in `{plugin_root}/runtime/model-selection.md`.

<Purpose>
Resolve one mode per module and pass it explicitly. Reject conflicting or unknown modes.
- closure (default, including "raise coverage"): audit requirements, fill actionable gaps and remeasure once.
- audit: compare spec to coverage model only, even without measurements. Write only
  `reviews/phase-5-verify/{module}-coverage-audit.md` and stop. No regression.
- fill: target existing measured bins only; skip audit and qualification.
</Purpose>

<Use_When>
- Improve coverage, audit missing checks or prepare for closure.
</Use_When>

## Prerequisites

Audit needs the spec and verification sources; record unavailable evidence as UNKNOWN.
For audit, invoke the orchestrator via Tool_Usage once per module, return its audit report and stop. All remaining workflow steps and checklists are for fill and closure.
Require a passing functional regression with coverage data (including linked UVM bin
logs). If absent, recommend `rtl-p5s-func-verify` and stop. Resolve failures first.

<Assets>
| Path | Role |
|------|------|
| `templates/coverage-gap-report.md` | Gap report scaffold: summary section, high-value gap table, unreachable table, directed tests list, exclusions section. |
| `scripts/parse_coverage.py` | Deterministic coverage parser: reads `sim/coverage/{module}/merged.dat` (from `merge_coverage.sh`) or an lcov `.info`, emits JSON with per-file/per-metric coverage %, ranked uncovered bins, and PASS/FAIL/INCOMPLETE vs project targets. |
| `references/coverage-conventions.md` | Coverage targets, report schema, directed test style, exclusion approval rules, anti-patterns. |
| `examples/` | Worked examples: `merged.info` (lcov) + `coverage.dat` (Verilator native) inputs with committed expected JSON — see `examples/README.md`. |
</Assets>

<Responsibility_Boundary>
- **Scripts** handle deterministic parsing: coverage database extraction produces line, toggle, and FSM coverage numbers per module.
- **LLM** handles interpretive analysis: gap prioritization (reachable vs unreachable), directed test design, and exclusion justification for the `rtl-coverage-exclusion-gate.sh` approval flow.
- Contract surface: report structure and coverage targets documented in `references/coverage-conventions.md`.
</Responsibility_Boundary>

<Execution>
1. Read `references/coverage-conventions.md` for coverage targets, report structure, and exclusion approval rules.
   For UVM bin logs, use the named bins and counts from `functional_coverage_report`. Mark missing code metrics as unmeasured and full closure as `INCONCLUSIVE` if those metrics are required.
2. For closure, include the spec audit and its actionable gaps in the same pass. Spawn `p5s-coverage-orchestrator` (see Tool_Usage) for one pass: parse the coverage report (deterministic extraction via `scripts/parse_coverage.py` — use `merged.dat`: an lcov `.info` has no toggle metric and never gives PASS; `v_user` points count as the fsm metric), name the gaps, generate directed tests, re-run simulation once, and report what remains.
3. The orchestrator writes `reviews/phase-5-verify/{module}-coverage-report.md` using `templates/coverage-gap-report.md` as scaffold, populating high-value and unreachable gap tables.
4. For actionable cocotb gaps the orchestrator writes `sim/{module}/test_coverage_fill.py` with one test function per targeted gap.
5. Any coverage exclusion bins (unreachable items) must go through the `rtl-coverage-exclusion-gate.sh` approval flow — do not apply exclusions silently.
6. Report the overall PASS/FAIL/INCONCLUSIVE verdict and actual output paths to the user.

Apply steps 1-6 to every requested module — do not stop after the first.
</Execution>

<Tool_Usage>
Coverage gap analysis orchestration:
```
Task(subagent_type="rtl-agent-team:p5s-coverage-orchestrator",
     prompt="Module={module}; mode={resolved_mode}; preserve parent qualification decisions. User input: $ARGUMENTS")
```

Do not perform analysis work directly — audit stops after mapping; otherwise the orchestrator runs one coverage pass, writes the directed tests, and reports the bins that remain.
</Tool_Usage>

<Examples>
<example index="1">
<scenario>Module has 85% line coverage and 65% FSM coverage after initial functional verification pass.</scenario>
<reference>examples/</reference>
<expected_output>Gap report identifies 3 high-value uncovered FSM transitions and 2 uncovered error-handling branches; `test_coverage_fill.py` adds 5 directed tests; after re-run coverage reaches 91% line and 73% FSM — PASS if all other required evidence is complete.</expected_output>
</example>

<example index="2">
<scenario>Several uncovered branches are in dead-code paths gated by a compile-time parameter.</scenario>
<reference>examples/</reference>
<expected_output>Unreachable table lists the dead-code branches with justification; exclusion request routed through `rtl-coverage-exclusion-gate.sh` before applying. Report notes exclusions pending user approval.</expected_output>
</example>

<example index="3">
<scenario>Coverage data file is absent — `sim/coverage/{module}/merged.dat` does not exist.</scenario>
<reference>examples/</reference>
<expected_output>WARNING emitted: `sim/coverage/{module}/merged.dat` not found — recommend running `/rtl-agent-team:rtl-p5s-func-verify` first. Skill does not proceed to gap analysis.</expected_output>
</example>
</Examples>

<Escalation_And_Stop_Conditions>
- Coverage data absent → emit WARNING; do not fabricate numbers; stop.
- Functional failures remain → refuse to run; report that coverage from a failing simulation is unreliable.
- Exclusion of unreachable bins needed → route through `rtl-coverage-exclusion-gate.sh`; never apply silently.
- Coverage remains below target after the directed pass → report residual gaps and any exclusions pending user review.
</Escalation_And_Stop_Conditions>

## Output

- `reviews/phase-5-verify/{module}-coverage-report.md` — raw and post-exclusion coverage numbers, prioritized gap list, and PASS/FAIL/INCONCLUSIVE verdict.
- `sim/{module}/test_coverage_fill.py` — when generated, cocotb directed tests to close identified high-value gaps.

<Final_Checklist>
- [ ] Coverage data read from artifacts for the selected regression.
- [ ] Gaps prioritized into high-value (reachable) and unreachable tables.
- [ ] Directed tests written when needed in the active bench targeting high-value gaps only.
- [ ] Coverage exclusions routed through `rtl-coverage-exclusion-gate.sh` — none applied silently.
- [ ] `reviews/phase-5-verify/{module}-coverage-report.md` records the verdict and measured scope.
- [ ] RTL source not modified.
</Final_Checklist>
