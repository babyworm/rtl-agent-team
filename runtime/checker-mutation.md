# Targeted mutation

Pick one plausible non-equivalent RTL fault for each AC selected for mutation, such as
a dropped valid, an off-by-one bound or an incorrect stall enable. Use an
existing simulation point ID, deterministic seed and a reviewed local command
that rebuilds from the listed files. The bench must print one line per ID with
decimal counts: `RAT_CHECK_POINT <id> <completed> <failures>`, for example
`RAT_CHECK_POINT limit.reached 12 0`. Print it before the final PASS or FAIL line.
Example from the project root (replace paths, fragment and ID):

```sh
python3 {plugin_root}/scripts/qualify_checker.py \
  --reason risk --input rtl/limit.sv --input sim/tb.sv --rtl rtl/limit.sv \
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
failed baseline; stderr and `error` in result.json name the reason. Retain
result.json and both available logs. Investigate a survivor for equivalent behavior, insufficient stimulus or a weak checker.
For formal-only points mark simulation mutation N/A. No mutation result can
clear a failing regression or prove a property.

For deterministic local runs add `--cache .rat/scratch/qualification-cache`
and `--context "iverilog-12.0;seed=42;oracle=<revision>;spec=<revision>"`.
Supply the actual toolchain, seed, environment and all non-file dependencies.
Pin the same seed in the command. If any inputs are unknown, omit both options.
List every build input, including checker, harness, oracle and vectors.
Use a trusted project-local cache. Clean runs can serve several edits; cached
logs are checked for integrity and reclassified for the requested point.
Use --reason changed, risk, bug or routine as selected (explicit for direct
requests). Off mode and targeted routine runs skip (exit 3, no evidence).
