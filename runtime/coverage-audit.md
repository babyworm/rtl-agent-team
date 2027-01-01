# Module coverage audit

Use the existing coverage-analyst once per module. Audit even at 100% measured
coverage. In audit mode write only the audit report; no test edits, simulation,
mutation, exclusions or replacement of the measured closure report.

1. Enumerate current in-scope REQ/AC IDs from the approved spec before inspecting
   hit counts. Derive legal boundaries, timing/ordering and interacting conditions
   that can change the expected result. Map each to a sampled bin/sequence,
   an independent expected outcome and a checker. A hit alone proves no check.
   Example: if stall must preserve a pending bypass result during renormalization,
   look for that overlap and a checked release, not three independent hits.
2. Maintain `reviews/phase-5-verify/{module}-coverage-audit.md`. Per AC record
   sources and dependency fingerprints (content hashes or immutable blob IDs
   for spec, RTL, config, bins, checkers, helpers, constraints and oracle),
   observation, expected outcome, bin/check IDs, priority, status and evidence.
   Reuse only matching mappings. Revisit added, changed and affected dependent
   rows; retire removed IDs. Unknown dependencies invalidate affected scope;
   rescan the module if scope is unclear. Refresh hits and completed checks
   from the selected passing run, never carry counts across runs.
3. Distinguish MISSING_BIN, MISSING_CHECK, UNHIT, UNCHECKED, CHECKED and
   UNKNOWN. Require a matching completed passing check for CHECKED. Flag
   failures immediately. Missing spec or ambiguous intent is UNKNOWN; never
   infer requirements from RTL. Report audit findings and stop in audit mode.
## Closure only (follow phase order)

Before planning, for a confirmed fixed bug with passing reproducer, unless qualification is off, use
`{plugin_root}/runtime/bug-neighborhood.md` to select adjacent gaps. Fold them into this pass.

Pass actionable HIGH gaps with AC, sample event and expected result to the
   existing planner and testbench-dev. Add missing bins and independent checks
   in the active bench before targeting stimulus. Leave ambiguous gaps open.

After test generation, reuse parent P5 qualification decisions and evidence. Standalone
   selects once per module per rat_config.json verification.qualification.
   Unless off, load `{plugin_root}/runtime/checker-qualification.md` for full
   or new/changed/at-risk checkers after test generation, before regression.
   Include newly added checkers in the owner's selection, respecting the shared
   mutation budget. Keep diagnostics separate from hits.
After the single run refresh affected fingerprints, hits, completed checks
   and evidence links. Never waive a missing requirement mapping as dead code.
