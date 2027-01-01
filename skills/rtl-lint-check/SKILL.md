---
name: rtl-lint-check
description: "Run the configured RTL linter and report findings. Use for 'run lint', pre-commit checks, or phase verification. No automatic fixes."
user-invocable: true
---

Lint the requested RTL scope with Verilator and slang (`--tool both`): slang finds
multiple drivers, Verilator finds combinational loops and mixed resets, and each
misses the other's. If the user names a tool, or `preferences.lint` in
rat_config.json is a commercial one, use that alone (`--tool <name>` or `auto`).
If one engine is not installed, report it as not run; do not install it for this.

Use the deployed wrapper, or its bundled source when the project has no copy:

```bash
lint/scripts/run_lint.sh --tool both --top {top} -f {filelist} --outdir lint/{scope}
```

The last line is the result, for example `lint: PASS (verilator); not run: slang`.
A project copy that rejects `both` is older: run it once per engine.

The wrapper consumes configured executable/environment/backend settings and handles
filelist includes/defines. SpyGlass requires a recognized goal result, not only a
zero exit. Tool absence, an unknown goal format, or a timeout is not PASS.

Report tool, checked scope, exit/verdict, log path, and findings with file/line/rule/
severity. Group shared root causes without hiding individual affected locations.
Distinguish a style/syntax scan from semantic elaboration. Use lint-checker when
cross-file diagnosis is needed. This action reports findings; a lint
fix with no functional change belongs to rtl-p4s-refactor and any other fix to
rtl-p4s-bugfix, each with affected functional verification.

For a relevant Verilator diagnostic or waiver syntax, read
`references/verilator-warnings.md`. Preserve project naming rules and existing
explicit waivers; do not silence a failure merely to obtain PASS.
