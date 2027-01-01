---
name: rat-init-project
description: "Initialize or update an RTL project: directories, rules, guides, configuration, and runner templates. Use for project setup or template updates."
user-invocable: true
argument-hint: "[--update | --dry-run]"
---

# Initialize or update the project

Prepare the user's project workspace for the RTL pipeline. Preserve user content.
An explicit initialization or update request authorizes this work; do not ask again.
If another skill discovered missing setup and the user has not authorized project
initialization, explain the proposed changes before installing them.

## Inputs and boundaries

Run commands from the user's project root. Claude Code substitutes the installed
skill path for `${CLAUDE_SKILL_DIR}` in the commands below. On other hosts, set
`RAT_INIT_SKILL_DIR` to the absolute directory of the discovered SKILL.md in
each shell call. Quote the resolved path, including spaces.
The scripts locate all other bundled resources relative to themselves.

Non-destructive installation creates missing templates. `--update` replaces only
an unchanged managed copy with an older version. User-modified or unrecognized
copies remain intact; proposed replacements go to `.rat/template-updates/`.
`--dry-run` lists proposed template changes without writing project files.

## Template installation

First preview the requested operation:

```bash
bash "${RAT_INIT_SKILL_DIR:-${CLAUDE_SKILL_DIR}}/scripts/install_project_templates.sh" --dry-run "$PWD"
```

For an authorized new setup, install:

```bash
bash "${RAT_INIT_SKILL_DIR:-${CLAUDE_SKILL_DIR}}/scripts/install_project_templates.sh" "$PWD"
```

For a template update, pass `--update` to both preview and install. When the user
requested only `--dry-run`, stop after the preview without modifying the project.
The installer owns scripts, the root Makefile, rules, directory CLAUDE.md guides
and the initial copy of the runnable RTL example.
Hooks do not install these files. Do not repeat the copying steps manually.

## Project structure and configuration

For a new setup, create missing directories for specs/, refc/, bfm/, rtl/, sim/,
lint/, syn/, docs/, reviews/, .rat/state/, and .rat/scratch/. Phase artifacts belong
in `docs/phase-N-*/` and `reviews/phase-N-*/`.

On first initialization of an empty project, the installer copies an editable
`rtl/module_a/` example, its top and module filelists, a package and header in
`rtl/include/`, and the self-checking `sim/top/tb_top_module.sv`. The example
uses the single-port `spreg` model. The `tpreg` and `dpreg` models, clock gate
and synchronizer in `rtl/common/` are also available to the project. The SRAM models
provide behavioral simulation. ASIC synthesis requires a mapped memory macro.

When the installer reports creating the example, show `make sim_example` as the
first command to run from the project root. It uses the configured simulator
or detects an available one, and prints `RAT_SIM_PASS` after checking readback.
With Verilator 4.x, run `make sim_verilator TOP=top_module CPP_HARNESS=sim/top/tb_top_module.cpp` to drive the same SRAM from C++.
For project paths containing spaces, use `make sim_example PREF_SIM=iverilog`.
The example sources belong to the user after installation. Additional design
blocks follow the project specification.

Create or refresh the managed project configuration:

```bash
skill_dir="${RAT_INIT_SKILL_DIR:-${CLAUDE_SKILL_DIR}}"
bash "$skill_dir/scripts/inject_claude_md.sh" .
bash "$skill_dir/scripts/generate_config.sh" . "$(basename "$PWD")"
```

`inject_claude_md.sh` changes only the RAT block in root CLAUDE.md. The configuration
generator refreshes tool detection and config.mk while preserving user configuration
and usable explicit tool paths. `rat_config.json` holds tool preferences, trusted
per-tool environment setup, technology libraries, coverage targets, and waivers.
Report missing settings that affect the requested phase; do not fabricate them.
When the user named an SSH host or reusable site profile, use the site discovery
and configuration flow in `/rtl-agent-team:rat-setup` before claiming tool readiness.
Reuse known host facts; ask only for a choice that remains unresolved.

Preserve the starter filelists. For an existing RTL design that needs its first
filelist, use `templates/filelist.f` as a reference and list its actual sources.
Use the cocotb Makefile and Phase 6 PDF Makefile templates only where the
corresponding project file is missing. On a remote site, remote results
land in `experiment/<id>/` unless the user asks for `execution.results` merge or sync. The installer provides a Git
ignore rule under `experiment/` for generated runs, and a root `.gitignore` for other generated files if the
project has none. When it prints `KEEP .gitignore`, offer to add the missing patterns. Preserve existing filelists.
The installer skips a local rule when the same rule exists in `~/.claude/rules/`.
If `<markdown_diagram_rule>` is absent from `~/.claude/CLAUDE.md`, keep the document
figure policy from the installed docs/ and reviews/ guides; do not add a duplicate
universal drawing tutorial.

To enable Codex review at phase handoffs, set `review.codex_cross_review` to true in the project-root `rat_config.json`. It defaults to false.

## Tool readiness and completion

On Claude Code, `${CLAUDE_PLUGIN_DATA}/.setup-complete` records plugin
setup. A missing marker is advisory: recommend `/rtl-agent-team:rat-setup` when tools
need installation, and continue project initialization with the available tools.

Report what was created, updated, preserved, or staged for review, and any missing
phase prerequisites. Cite installer/configuration results. Completion means the
requested workspace artifacts exist, user content is preserved, and unresolved
configuration is stated. Do not run design reviews or repeated readiness checks.

Treat an existing rat_config.json as trusted project input. Refresh only stale or unusable detection paths; preserve explicit remote-host paths, preferences, and
user-entered technology values.
