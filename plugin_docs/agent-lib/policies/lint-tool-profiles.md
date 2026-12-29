# Lint Tool Profiles

## Common Contract
- Prefer wrapper: `lint/scripts/run_lint.sh`
- All profiles must normalize output into:
  - `errors`, `warnings`, `tool`, `log_path`, `replay_path`
- Gate decision is based on normalized `Result: PASS` with exit status 0, never on
  `errors == 0`: Verilator `-Wall` findings count as warnings but fail the run. `Result: NOT RUN` (exit 127) and exit 64
  (the wrapper stopped before the tool) are not a pass.
- Verible reports style only. As in `make lint`, its non-syntax findings are advisory.

## Open-Source Baseline
- `--tool both` runs Verilator, then slang, with one final `lint:` line and exit status.
  Use it for a phase gate or a user's lint request; `auto` runs the configured one.
- `verilator`:
  - `lint/scripts/run_lint.sh --tool verilator -f rtl/filelist_top.f --outdir lint/lint`
- `verible`:
  - `lint/scripts/run_lint.sh --tool verible -f rtl/filelist_top.f --outdir lint/lint`
- `slang`:
  - `lint/scripts/run_lint.sh --tool slang -f rtl/filelist_top.f --outdir lint/lint`
  - **Auto-detects RTL vs TB** based on source file paths:
    - RTL (`rtl/`): runs with `-Weverything` for maximum strictness — catches `always_ff` multi-driver violations (VCS ICPD), uninitialized variables, width mismatches, etc.
      Four checks are errors: `inferred-latch`, `width-trunc`, `unassigned-variable`,
      `static-init-value`. `--no-error <a,b>` reports the named ones as warnings; use it only for
      a waiver the user accepted, and name it in the report.
    - TB (`sim/`): runs with `--allow-dup-initial-drivers` — permits `initial` + `always_ff` on same signal (common testbench pattern)
  - Use semantic elaboration when the task needs IEEE 1800 §9.2.2.4 checks; a style scan does not establish that scope.

## Commercial Profile
- `spyglass` (binary: `sg_shell`, config key: `sg_shell`, script flag: `--tool spyglass`):
  - `lint/scripts/run_lint.sh --tool spyglass --top <top> -f rtl/filelist_top.f --outdir lint/lint`
  - Note: `rat_config.json` uses `sg_shell` as tool key; runner scripts accept `--tool spyglass`

## Severity Mapping
- Tool `error/fatal` -> normalized `error`
- Tool `warning` -> normalized `warning`; this does not change a failing `Result`
- Unknown parse line -> keep raw log reference and mark parse caution
