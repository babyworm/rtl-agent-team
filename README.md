[한국어](README_kr.md)

# RTL Agent Team

<img src="rat_logo.jpg" alt="RTL Agent Team logo" width="160">

A Claude Code plugin for RTL design and verification with 91 specialized AI agents and 56 skills.

![Six phases from specification to the design note](plugin_docs/assets/rat-design-flow.svg)

The full flow produces design documents, RTL and testbenches, then records the verification results in a design note.

## Quick Start

**Check your EDA environment before starting a design.** Lint, simulation, and synthesis can produce verification evidence only when the tools required for that phase actually run. The plugin's hooks and helpers need Python 3.9 or newer; `rat-setup` and `rat-doctor` check it. [EDA setup guide](plugin_docs/eda-setup-guide.md)

In Claude Code, install the published plugin (v1.1.9):

```text
/plugin marketplace add babyworm/rtl-agent-team
/plugin install rtl-agent-team
```

From your RTL project directory, set up the tools, initialize the project, and
start with your specification:

```text
/rtl-agent-team:rat-setup
/rtl-agent-team:rat-init-project
/rtl-agent-team:rat-auto-design specs/design.md
```

In a fresh project, run `make sim_example` from the project root after
initialization. It compiles `rtl/filelist_top.f` and checks that the
`rtl/module_a/` example can write and read back data through the SRAM wrapper.
For a project path containing spaces, run `make sim_example PREF_SIM=iverilog`.
With Verilator 4.x, run
`make sim_verilator TOP=top_module CPP_HARNESS=sim/top/tb_top_module.cpp` to
check the memory using the supplied C++ testbench.

For remote EDA, give `rat-setup` the SSH alias, target phase, and site setup
script if needed. A private default site also works before project initialization.
Keep connection details outside this plugin repository. [EDA setup, including Docker](plugin_docs/eda-setup-guide.md)

For SystemVerilog diagnostics, hover, and go-to-definition in Claude Code, install
the language server. `rat-setup` does this, or run the script from the plugin
directory and then `/reload-plugins`:

```bash
bash scripts/install-slang-server.sh install
```

It downloads the pinned slang-server release to `~/.local/bin` and checks its
SHA-256. A host without a usable release binary builds it from source. This plugin
already registers the server, so the separate `systemverilog-lsp` plugin is only
needed when you use the language server without RTL Agent Team.

## Key commands

| Command | When to use it |
| --- | --- |
| [`rat-setup`](skills/rat-setup/SKILL.md) | Check that the selected EDA tools run in your environment. |
| [`rat-init-project`](skills/rat-init-project/SKILL.md) | Create the project layout, tool settings, and runner scripts. |
| [`rat-doctor`](skills/rat-doctor/SKILL.md) | Check plugin and project settings when something misbehaves, and fix what is wrong. |
| [`rat-auto-design`](skills/rat-auto-design/SKILL.md) | Run P1–P6 from a specification. |
| [`rat-refc-to-p5`](skills/rat-refc-to-p5/SKILL.md) | Turn an existing behavioral C model into RTL and verify it through P5. |
| [`rat-dse`](skills/rat-dse/SKILL.md) | Explore alternatives through microarchitecture and BFM. |
| [`rat-p1p3-spec-uarch`](skills/rat-p1p3-spec-uarch/SKILL.md) | Prepare the design for review before writing RTL. |
| [`rat-p4p5-impl-verify`](skills/rat-p4p5-impl-verify/SKILL.md) | Implement and verify RTL from an approved microarchitecture. |
| [`rtl-lint-check`](skills/rtl-lint-check/SKILL.md) | Run RTL lint and report findings. |
| [`rtl-p5s-func-verify`](skills/rtl-p5s-func-verify/SKILL.md) | Compare RTL results with the reference model using cocotb. |
| [`rtl-p5a-functional-closure`](skills/rtl-p5a-functional-closure/SKILL.md) | Run functional regression and check coverage and requirements traceability. |
| [`rtl-p5b-silicon-validation`](skills/rtl-p5b-silicon-validation/SKILL.md) | Check synthesis, timing, and CDC after P5A passes. |
| [`codex-cross-review`](skills/codex-cross-review/SKILL.md) | Request an independent Codex review of completed phase artifacts. |

Use the `/rtl-agent-team:` prefix for each skill. Full automation uses team mode
when available and the bundled Phase 5 verification flow. Pass `--no-team` for
sequential execution. Rerun the same command to resume with valid evidence.

Codex cross-review is off by default. Ask for it in a run, including for a single
phase, or set `review.codex_cross_review` to `true` in the project's
`rat_config.json`. [Cross-review behavior](runtime/phase-dispatch.md)

Set `verification.qualification` in `rat_config.json` to `targeted` (default),
`full` or `off` for [checker review](runtime/checker-qualification.md),
[mutation testing](runtime/checker-mutation.md) and
[bug neighborhood tests](runtime/bug-neighborhood.md).

Use [rtl-p5s-coverage-analyze](skills/rtl-p5s-coverage-analyze/SKILL.md)
with `<module> --mode closure` (default) to audit spec coverage and fill gaps
in one pass. Use `--mode audit` for a report without simulation, or
`--mode fill` for existing measured gaps only. [Audit reuse](runtime/coverage-audit.md)

## Other coding agents

Claude Code is the reference host for the full pipeline, including phase teams
and Stop hooks. In a local checkout, Codex and Grok can read the Claude
marketplace. Give the host the RTL project as its working directory.

Codex (measured with 0.180.0) ties the approval of hooks to the files of the
plugin. After each plugin update, open `/hooks` in Codex, review the hooks and
approve them again. Until then every hook fails with `plugin contents changed; hook approval required`,
or with `No such file or directory` if the update came during a turn. No hook
runs in that time, so the Stop gates do not check RTL changes.

For Gemini CLI or Antigravity, export the skills and bundled EDA runners to a
new directory outside the checkout. The exporter uses Python and npm and works
offline.

```sh
python3 scripts/package_portable_skills.py ../rtl-agent-team-skills
```

Install the export with `gemini extensions install ../rtl-agent-team-skills`
or `agy plugin install ../rtl-agent-team-skills`, depending on the host.

The export uses the same role instructions and simulator evidence as Claude
Code. Its workflows check the measured result at handoff. Automatic edit
tracking and Stop enforcement require the host hooks. [Host dispatch](runtime/model-selection.md)

## Resources

- [Developer guide](CONTRIBUTING.md#development-environment-setup) · [Tests](tests/README.md)
- [Technical guides](plugin_docs/README.md) · [Model selection](runtime/model-selection.md)
- [Changelog](CHANGELOG.md) · [MIT License](LICENSE)
