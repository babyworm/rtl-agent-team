#!/usr/bin/env bash
# run_lint.sh — Lint runner for RTL modules
# Usage: lint/scripts/run_lint.sh [OPTIONS] [SV_FILES...]
#
# Supports: verilator (default), verible, slang
# Commercial: spyglass (via --tool flag)
#
# Examples:
#   lint/scripts/run_lint.sh --tool verilator -f rtl/filelist_top.f
#   lint/scripts/run_lint.sh --tool verible rtl/entropy/entropy_coder.sv
#   lint/scripts/run_lint.sh --tool slang --top top_module -f rtl/filelist_top.f
#   lint/scripts/run_lint.sh --tool both --top top_module -f rtl/filelist_top.f

set -euo pipefail

# Shared execution runtime, including configured tool paths and remote dispatch.
PROJECT_ROOT="${RAT_PROJECT_ROOT:-$(pwd)}"
export RAT_PROJECT_ROOT="$PROJECT_ROOT"
export RAT_TOOL_CATEGORY=lint
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_LIB_RUNNER="${RAT_RUNTIME_LIB:-}"
for candidate in "$SCRIPT_DIR/lib/tool-runner.sh" "$SCRIPT_DIR/../../lib/tool-runner.sh" "$PROJECT_ROOT/lib/tool-runner.sh"; do
  if [[ -z "$_LIB_RUNNER" && -f "$candidate" ]]; then _LIB_RUNNER="$candidate"; fi
done
if [[ ! -f "$_LIB_RUNNER" ]]; then
  echo "ERROR: matching tool-runner.sh is missing; update the project templates." >&2
  exit 64
fi
source "$_LIB_RUNNER"
rat_dispatch_wrapper "${BASH_SOURCE[0]}" "$@"
# Until a tool has been started, an error is one of this command, not a lint finding.
# Not by status: bash 3.2 enters the trap with 0 after an unbound variable.
trap 'exit 64' EXIT

# RAT_PROJECT_ROOT (optional env) overrides the working root so relative paths
# resolve against the project root even when invoked from a different CWD.


# ─── Defaults ───────────────────────────────────────────────────────────────
TOOL=""
TOP=""
FILELIST=""
OUTDIR="lint/lint"
WAIVER=""
SCRIPT_PATH=""
FILES=()
VERBOSE=0
# slang only warns about these, yet each one is a synthesis or simulation defect.
SLANG_ERROR_CHECKS="inferred-latch width-trunc unassigned-variable static-init-value"
NO_ERROR=""

# ─── Usage ──────────────────────────────────────────────────────────────────
usage() {
  cat <<'USAGE'
Usage: lint/scripts/run_lint.sh [OPTIONS] [SV_FILES...]

Options:
  --tool <name>     verilator|verible|slang|spyglass (default: verilator), or
                    both: verilator, then slang, with one result. Each finds defects
                    that the other misses; one that is not installed is named.
  --top <module>    Top-level module name (for hierarchy-aware lint)
  -f <filelist>     Source filelist (.f file)
  --outdir <dir>    Report output directory (default: lint/lint)
  --waiver <file>   Waiver file (verilator .vlt, verible .rules)
  --no-error <a,b>  slang checks to report as warnings instead of errors, from:
                    inferred-latch, width-trunc, unassigned-variable, static-init-value.
                    To waive one place, put `pragma diagnostic ignore="-W<check>"
                    before it in the source.
  --script <file>   Tool script/Tcl file (spyglass)
  -v, --verbose     Verbose output
  -h, --help        Show this help

Exit status: 0 when the tool passes; 127 when the tool is not available
(Result: NOT RUN); 64 when this command stopped before starting a tool, for
example on a missing filelist; otherwise the status of the tool (1 for both).
USAGE
  trap - EXIT
  exit 0
}

# ─── Shell-metacharacter validation (self-contained; template is deployed standalone) ──
# Values checked here are interpolated into a tool command line that is echoed
# into a replay script and/or a generated SpyGlass Tcl file. Reject anything
# outside a path/identifier-safe whitelist so a hostile filelist entry or CLI
# arg cannot inject shell or Tcl commands (mirrors the run_syn.sh v0.11.3
# Tcl-injection hardening precedent).
validate_shell_safe() {
  local label="$1"; shift
  local v
  for v in "$@"; do
    [ -z "$v" ] && continue
    if ! [[ "$v" =~ ^[A-Za-z0-9_./+=@:,-]+$ ]]; then
      echo "ERROR: $label contains shell-unsafe characters: '$v'" >&2
      echo "       Allowed: letters, digits, and _ . / + = @ : , -  — rename/move and retry." >&2
      exit 1
    fi
  done
}

ORIGINAL_ARGS=("$@")
# ─── Parse args ─────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --tool|--top|-f|--outdir|--waiver|--script|--no-error)
      if [[ $# -lt 2 ]]; then echo "ERROR: $1 needs a value" >&2; exit 1; fi ;;
  esac
  case "$1" in
    --tool)    TOOL="$2"; shift 2 ;;
    --top)     TOP="$2"; shift 2 ;;
    -f)        FILELIST="$2"; shift 2 ;;
    --outdir)  OUTDIR="$2"; shift 2 ;;
    --waiver)  WAIVER="$2"; shift 2 ;;
    --script)  SCRIPT_PATH="$2"; shift 2 ;;
    --no-error) NO_ERROR="$2"; shift 2 ;;
    -v|--verbose) VERBOSE=1; shift ;;
    -h|--help) usage ;;
    -*)        echo "ERROR: Unknown option: $1" >&2; exit 1 ;;
    *)         FILES+=("$1"); shift ;;
  esac
done

if [[ -z "$TOOL" || "$TOOL" == auto ]]; then
  TOOL=$(rat_config_value preferences.lint)
  TOOL="${TOOL:-verilator}"
  if [[ "$TOOL" == both ]]; then
    echo "ERROR: preferences.lint names one tool; use --tool both to run verilator and slang" >&2
    exit 1
  fi
fi
case "$TOOL" in sg_shell) TOOL=spyglass ;; esac

for check in ${NO_ERROR//,/ }; do
  case " $SLANG_ERROR_CHECKS " in
    *" $check "*) ;;
    *) echo "ERROR: --no-error: unknown check '$check'; use: $SLANG_ERROR_CHECKS" >&2; exit 1 ;;
  esac
done

if [[ "$TOOL" == both ]]; then
  # Each engine's own wrapper takes the experiment lock, which this one holds.
  exec 19<&-
  ran="" failed="" missing=""
  for engine in verilator slang; do
    status=0
    bash "${BASH_SOURCE[0]}" ${ORIGINAL_ARGS[@]+"${ORIGINAL_ARGS[@]}"} --tool "$engine" || status=$?
    case "$status" in
      0)   ran+=" $engine" ;;
      64)  exit 64 ;;
      127) missing+="; not run: $engine" ;;
      *)   failed+=" $engine" ;;
    esac
  done
  trap - EXIT
  echo ""
  if [[ -n "$failed" ]]; then echo "lint: FAIL (${failed# })$missing"; exit 1; fi
  if [[ -z "$ran" ]]; then echo "lint: NOT RUN (neither verilator nor slang is available)"; exit 127; fi
  echo "lint: PASS (${ran# })$missing"
  exit 0
fi

# --- Verbose: trace the wrapper itself -------------------------------------
# Tool output already goes through `tee`; what --verbose adds is visibility
# into what this wrapper does (path resolution, file discovery, env setup).
[[ "$VERBOSE" -eq 1 ]] && set -x

# ─── Resolve paths to absolute (before cd) ────────────────────────────
if [[ -n "${RAT_EXPERIMENT_ID:-}" ]]; then OUTDIR=$(rat_experiment_output "$OUTDIR"); fi
case "$OUTDIR" in /*) ;; *) OUTDIR="$PROJECT_ROOT/$OUTDIR" ;; esac
[[ -n "$FILELIST" && "$FILELIST" != /* ]] && FILELIST="$PROJECT_ROOT/$FILELIST"
[[ -n "$WAIVER" && "$WAIVER" != /* ]] && WAIVER="$PROJECT_ROOT/$WAIVER"
[[ -n "$SCRIPT_PATH" && "$SCRIPT_PATH" != /* ]] && SCRIPT_PATH="$PROJECT_ROOT/$SCRIPT_PATH"

mkdir -p "$OUTDIR"

# ─── Collect source files ──────────────────────────────────────────────────
SRC_FILES=()
INPUT_INCLUDE_DIRS=()
INPUT_DEFINES=()
INPUT_ARGS=(inputs --root "$PROJECT_ROOT")
[[ -z "$FILELIST" ]] || INPUT_ARGS+=(--filelist "$FILELIST")
if [[ ${#FILES[@]} -gt 0 ]]; then
  for input_source in ${FILES[@]+"${FILES[@]}"}; do INPUT_ARGS+=(--source "$input_source"); done
fi
_INPUT_HELPER="$(dirname "${_TOOL_RUNNER_RUNTIME}")/verify_evidence.py"
INPUT_RECORDS=$("${_TOOL_RUNNER_PYTHON}" "$_INPUT_HELPER" ${INPUT_ARGS[@]+"${INPUT_ARGS[@]}"})
while IFS=$'\t' read -r input_kind input_value; do
  case "$input_kind" in
    sources) SRC_FILES+=("$input_value") ;;
    includes) INPUT_INCLUDE_DIRS+=("$input_value") ;;
    defines) INPUT_DEFINES+=("$input_value") ;;
  esac
done <<< "$INPUT_RECORDS"

if [[ ${#SRC_FILES[@]} -eq 0 ]]; then
  echo "ERROR: No source files specified. Use -f <filelist> or pass .sv files directly." >&2
  exit 1
fi

# Resolve source files to absolute paths (before cd)
_abs_src=()
for f in ${SRC_FILES[@]+"${SRC_FILES[@]}"}; do
  case "$f" in /*) _abs_src+=("$f") ;; *) _abs_src+=("$PROJECT_ROOT/$f") ;; esac
done
SRC_FILES=(${_abs_src[@]+"${_abs_src[@]}"})

# All values below feed the tool command line, the generated replay script,
# and/or the generated SpyGlass Tcl — validate against shell metacharacters
# before any of them is interpolated.
validate_shell_safe "--top" "$TOP"
validate_shell_safe "--waiver path" "$WAIVER"
validate_shell_safe "--outdir path" "$OUTDIR"
validate_shell_safe "--script path" "$SCRIPT_PATH"
validate_shell_safe "source file path" ${SRC_FILES[@]+"${SRC_FILES[@]}"}
[[ ${#INPUT_INCLUDE_DIRS[@]} -eq 0 ]] || validate_shell_safe "filelist include directory" ${INPUT_INCLUDE_DIRS[@]+"${INPUT_INCLUDE_DIRS[@]}"}
# Validate the flattened definitions on the execution host, including nested lists.
for definition in ${INPUT_DEFINES[@]+"${INPUT_DEFINES[@]}"}; do
  if [[ ! "$definition" =~ ^[A-Za-z_][A-Za-z0-9_]*(=[A-Za-z0-9_./+=@:,#\'-]*)?$ ]]; then
    echo "ERROR: unsupported filelist define: $definition" >&2
    exit 1
  fi
done

# cd to lint directory — all tool artifacts stay contained
cd "$OUTDIR"
echo "[run_lint] Working directory: $(pwd)"

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
RUN_CWD="$(pwd)"
REPLAY_DIR="$OUTDIR/replay"
REPLAY_SCRIPT="$REPLAY_DIR/run_lint_${TOOL}_${TIMESTAMP}.sh"
mkdir -p "$REPLAY_DIR"

write_replay() {
  {
    printf '#!/usr/bin/env bash\nset -euo pipefail\ncd %q\n' "$RUN_CWD"
    printf '%q ' "$@"
    printf '\n'
  } > "$REPLAY_SCRIPT"
  chmod +x "$REPLAY_SCRIPT"
  cp "$REPLAY_SCRIPT" "$REPLAY_DIR/run_lint_${TOOL}_latest.sh"
}

# ─── Tool-specific lint ────────────────────────────────────────────────────
case "$TOOL" in
  verilator)
    # Command built as an argv array; every element validated against shell
    # metacharacters above — direct invocation, no eval.
    CMD=(verilator --lint-only -Wall -Wpedantic -sv)
    for directory in ${INPUT_INCLUDE_DIRS[@]+"${INPUT_INCLUDE_DIRS[@]}"}; do CMD+=("-I$directory"); done
    for definition in ${INPUT_DEFINES[@]+"${INPUT_DEFINES[@]}"}; do CMD+=("-D$definition"); done
    # Without --top every uninstantiated module is a root; that is not a defect.
    if [[ -n "$TOP" ]]; then CMD+=(--top-module "$TOP"); else CMD+=(-Wno-MULTITOP); fi
    CMD+=(--error-limit 0)
    [[ -n "$WAIVER" ]] && CMD+=("$WAIVER")
    CMD+=(${SRC_FILES[@]+"${SRC_FILES[@]}"})
    REPORT="$OUTDIR/verilator_lint_${TIMESTAMP}.log"
    echo "=== Verilator Lint ==="
    echo "CMD: ${CMD[*]:-}"
    write_replay ${CMD[@]+"${CMD[@]}"}
    EXIT_CODE=0
    run_tool ${CMD[@]+"${CMD[@]}"} 2>&1 | tee "$REPORT" || EXIT_CODE=${PIPESTATUS[0]}
    ;;

  verible)
    # Argv array; elements validated against shell metacharacters above — no eval.
    CMD=(verible-verilog-lint)
    [[ -n "$WAIVER" ]] && CMD+=("--rules_config=$WAIVER")
    CMD+=(${SRC_FILES[@]+"${SRC_FILES[@]}"})
    REPORT="$OUTDIR/verible_lint_${TIMESTAMP}.log"
    echo "=== Verible Lint ==="
    echo "CMD: ${CMD[*]:-}"
    write_replay ${CMD[@]+"${CMD[@]}"}
    EXIT_CODE=0
    run_tool ${CMD[@]+"${CMD[@]}"} 2>&1 | tee "$REPORT" || EXIT_CODE=${PIPESTATUS[0]}
    ;;

  slang)
    # Argv array; elements validated against shell metacharacters above — no eval.
    CMD=(slang --error-limit=0)
    for directory in ${INPUT_INCLUDE_DIRS[@]+"${INPUT_INCLUDE_DIRS[@]}"}; do CMD+=("-I$directory"); done
    for definition in ${INPUT_DEFINES[@]+"${INPUT_DEFINES[@]}"}; do CMD+=("-D$definition"); done
    [[ -n "$TOP" ]] && CMD+=(--top "$TOP")

    # Strict mode for RTL: -Weverything catches multi-driver violations
    # (e.g., always_ff + initial on same signal — VCS ICPD error)
    # TB code: --allow-dup-initial-drivers relaxes this for testbenches
    # Only folders of the project count: the project itself may be below a folder named rtl.
    IS_RTL=0
    PHYSICAL_ROOT=$(cd "$PROJECT_ROOT" && pwd -P)
    for f in ${SRC_FILES[@]+"${SRC_FILES[@]}"}; do
      f="${f#"$PHYSICAL_ROOT"/}"
      case "${f#"$PROJECT_ROOT"/}" in
        rtl/*|*/rtl/*) IS_RTL=1; break ;;
      esac
    done
    if [[ "$IS_RTL" -eq 1 ]]; then
      CMD+=(-Weverything)
      # A slang that does not know a check warns and continues; the summary names it.
      for check in $SLANG_ERROR_CHECKS; do
        case ",$NO_ERROR," in *",$check,"*) ;; *) CMD+=("-Werror=$check") ;; esac
      done
    else
      CMD+=(--allow-dup-initial-drivers)
    fi

    CMD+=(${SRC_FILES[@]+"${SRC_FILES[@]}"})
    REPORT="$OUTDIR/slang_lint_${TIMESTAMP}.log"
    echo "=== slang Lint ==="
    [[ "$IS_RTL" -eq 1 ]] && echo "Mode: RTL strict (-Weverything)${NO_ERROR:+, not errors: $NO_ERROR}" || echo "Mode: TB (--allow-dup-initial-drivers); no source is under rtl/, so the RTL defect checks are off"
    echo "CMD: ${CMD[*]:-}"
    write_replay ${CMD[@]+"${CMD[@]}"}
    EXIT_CODE=0
    run_tool ${CMD[@]+"${CMD[@]}"} 2>&1 | tee "$REPORT" || EXIT_CODE=${PIPESTATUS[0]}
    ;;

  spyglass)
    REPORT="$OUTDIR/spyglass_lint_${TIMESTAMP}.log"
    SPYGLASS_TCL="$SCRIPT_PATH"
    if [[ -z "$SPYGLASS_TCL" ]]; then
      SPYGLASS_TCL="${SPYGLASS_LINT_TCL:-$OUTDIR/spyglass_lint_${TIMESTAMP}.tcl}"
    fi

    SPYGLASS_PROJDIR="$OUTDIR/spyglass_lint"

    if [[ ! -f "$SPYGLASS_TCL" ]]; then
      {
        echo "# Auto-generated SpyGlass lint script (sg_shell batch mode)"
        echo 'if {[catch {'
        echo "new_project spyglass_lint -projectwdir \"$SPYGLASS_PROJDIR\" -force"
        echo "set_option enableSV12 yes"
        for src in ${SRC_FILES[@]+"${SRC_FILES[@]}"}; do
          echo "read_file -type verilog \"$src\""
        done
        if [[ ${#INPUT_INCLUDE_DIRS[@]} -gt 0 ]]; then
          printf 'set_option incdir [list'
          printf ' "%s"' ${INPUT_INCLUDE_DIRS[@]+"${INPUT_INCLUDE_DIRS[@]}"}
          printf ']\n'
        fi
        if [[ ${#INPUT_DEFINES[@]} -gt 0 ]]; then
          printf 'set_option define {'
          printf ' %s' ${INPUT_DEFINES[@]+"${INPUT_DEFINES[@]}"}
          printf ' }\n'
        fi
        [[ -n "$TOP" ]] && echo "set_option top \"$TOP\""
        echo "current_goal lint/lint_rtl"
        echo "run_goal"
        echo "save_project"
        echo "close_project"
        echo '} RAT_ERROR]} { puts stderr "RAT_TOOL_ERROR: $RAT_ERROR"; exit 1 }'
        echo 'puts "RAT_TOOL_COMPLETE"'
        echo 'exit 0'
      } > "$SPYGLASS_TCL"
    fi

    # SPYGLASS_TCL may also come from the SPYGLASS_LINT_TCL env var — validate
    # the final value before it is interpolated into the replayed command.
    validate_shell_safe "SpyGlass Tcl path" "$SPYGLASS_TCL"

    # Use sg_shell for batch mode (not spyglass GUI binary).
    CMD=(sg_shell -tcl "$SPYGLASS_TCL")
    echo "=== SpyGlass Lint (sg_shell) ==="
    echo "TCL: $SPYGLASS_TCL"
    echo "CMD: ${CMD[*]:-}"
    write_replay ${CMD[@]+"${CMD[@]}"}
    EXIT_CODE=0
    run_tool ${CMD[@]+"${CMD[@]}"} </dev/null 2>&1 | tee "$REPORT" || EXIT_CODE=${PIPESTATUS[0]}
    "$_TOOL_RUNNER_PYTHON" "$_TOOL_RUNNER_RUNTIME" verdict --root "$PROJECT_ROOT" --purpose goals --tool spyglass --log "$REPORT" --exit-code "$EXIT_CODE" || EXIT_CODE=$?
    ;;

  *)
    echo "ERROR: Unknown lint tool: $TOOL" >&2
    echo "Supported: verilator, verible, slang, spyglass" >&2
    exit 1
    ;;
esac

trap - EXIT

# ─── Summary ───────────────────────────────────────────────────────────────
# Count diagnostics by their fixed line format. The words alone also occur in
# paths, source excerpts and closing lines such as "0 errors, 0 warnings".
count_lines() { grep -cE "$1" "$REPORT" || true; }
sum_rows() {
  awk -F'[:=]' -v row="^[[:space:]]*(total[[:space:]]+)?($1)[[:space:]]*[:=][[:space:]]*[0-9]+[[:space:]]*\$" \
    'tolower($0) ~ row { n += $2 } END { print n + 0 }' "$REPORT"
}
case "$TOOL" in
  verilator)
    ERRORS=$(( $(count_lines '^%Error') - $(count_lines '^%Error: (Exiting due to|Cannot continue)') ))
    WARNINGS=$(count_lines '^%Warning')
    ;;
  verible)
    LOCATION='^[^ ].*:[0-9]+:[0-9]+(-[0-9]+|:[0-9]+:[0-9]+)?: '
    ERRORS=$(count_lines "$LOCATION(lexical|syntax|preprocessing) error")
    WARNINGS=$(( $(count_lines "$LOCATION") - ERRORS ))
    ;;
  slang)
    ERRORS=$(count_lines '^([^ ].*:[0-9]+:[0-9]+: )?(fatal )?error: ')
    WARNINGS=$(count_lines '^([^ ].*:[0-9]+:[0-9]+: )?warning: ')
    ;;
  spyglass)  # the goal totals that the verdict above reads
    ERRORS=$(sum_rows 'errors?|violations?|fatals?')
    WARNINGS=$(sum_rows 'warnings?')
    ;;
esac

# The runner uses Docker by configuration, or in auto mode for a missing tool without site setup.
runs_in_docker() {
  local key="$TOOL"
  [[ "$key" != spyglass ]] || key=sg_shell
  case "$("$_TOOL_RUNNER_PYTHON" "$_TOOL_RUNNER_RUNTIME" backend --root "$PROJECT_ROOT")" in
    docker) return 0 ;;
    auto)   [[ -z "$(rat_config_value "tools.lint.$key.env_source")" ]] ;;
    *)      return 1 ;;
  esac
}

# A tool that never started has no result: the runner found neither it nor Docker,
# Docker had no usable image (125-127), or its daemon does not answer. Docker is
# asked only after a failure of a tool that is not installed. A slow or one-time site
# setup also answers "not available" here, so reported diagnostics prove that the tool ran.
RESULT=PASS
if [[ "$EXIT_CODE" -ne 0 ]]; then
  RESULT=FAIL
  if tool_available "${CMD[0]}"; then
    # 64 and 127 have a meaning of their own here (see --help).
    case "$EXIT_CODE" in 64|127) echo "NOTE: ${CMD[0]} itself returned $EXIT_CODE"; EXIT_CODE=1 ;; esac
  elif [[ $((ERRORS + WARNINGS)) -eq 0 ]] && ! grep -qE '^RAT_(STALL|TIMEOUT)' "$REPORT" &&
     { [[ "$EXIT_CODE" -ge 125 && "$EXIT_CODE" -le 127 ]] || grep -q '^EDA execution error:' "$REPORT" ||
       { runs_in_docker && ! docker ps >/dev/null 2>&1; }; }; then
    RESULT="NOT RUN (${CMD[0]} is not available; see /rtl-agent-team:rat-setup)"
    EXIT_CODE=127; ERRORS=-; WARNINGS=-
  fi
fi

echo ""
echo "=== Lint Summary ==="
echo "Tool:     $TOOL"
echo "Files:    ${#SRC_FILES[@]}"
echo "Errors:   $ERRORS"
echo "Warnings: $WARNINGS"
echo "Result:   $RESULT"
echo "Report:   $REPORT"
echo "Replay:   $REPLAY_SCRIPT"
echo "Exit:     $EXIT_CODE"
UNKNOWN_CHECKS=$(sed -n "s/.*unknown warning option '-Werror=\([^']*\)'.*/\1/p" "$REPORT" | tr '\n' ' ')
[[ -z "$UNKNOWN_CHECKS" ]] || echo "NOTE: this slang does not know, and did not check: $UNKNOWN_CHECKS"

exit "$EXIT_CODE"

# rat-version: 1.0.3
