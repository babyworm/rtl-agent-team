# Checker qualification

The P5 owner selects once; standalone SVA or coverage closure owns selection only without a parent.
Read `verification.qualification` in project rat_config.json (or run
`python3 {plugin_root}/scripts/qualify_checker.py --mode`).

- off: no extra work. Never skip ordinary verification.
- targeted (default): select new or changed properties and concrete risks:
  complex timing, suspected vacuity, confirmed bug or critical behavior without
  an independent check. Run at most one mutation per affected module. Skip
  routine points. With no candidates, stop before loading further instructions.
- full: include every in-scope checker and one mutation per simulatable AC.

Reuse unchanged reviews for identical property, helpers, constraints and spec.
Batch remaining IDs by module in one isolated, context-free generic worker. Supply only
the prompt below and stripped checker expressions, relevant declarations,
helpers, clock/reset and constraints. Remove comments, explanatory messages
and requirement prose. Do not load the normal formal-reviewer prompt here.
If isolation is unavailable mark NOT_REVIEWED; never self-certify independence.

> Interpret each supplied property using only this input. Return ID, sampling,
> abort, trigger, response bounds, expected values, overlap/order and one
> violating trace if possible. Mark missing dependencies UNKNOWN. Do not read
> files, infer design intent or delegate. Return the rows only.

Freeze rows before the existing review compares them to the REQ/AC. Record
MATCH, WEAKER, STRONGER, DIFFERENT or UNKNOWN with a distinguishing trace
where possible. Separate implementation-only checks and OSS harness semantics.
Link trigger and successful sequence witnesses for Critical/High implications.
A bounded miss does not establish unreachability. Escalate mismatches.

Only for selected checks with a simulation point and available bench, have
eda-runner follow `{plugin_root}/runtime/checker-mutation.md`. Mark formal-only
points N/A. Keep one table in `reviews/phase-5-verify/qualification-{module}.md`:
AC, ID/file:line, selection reason, interpretation, spec delta, witnesses,
mutation verdict and evidence paths. These diagnostics never replace P5 evidence.
