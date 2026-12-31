#!/usr/bin/env bash
# run_formality.sh — Synopsys Formality equivalence checking
# Usage: syn/scripts/run_formality.sh [OPTIONS]
#
# Compares RTL (reference) against gate-level netlist (implementation)
# to prove functional equivalence after synthesis.
#
# Examples:
#   syn/scripts/run_formality.sh --top top_module --rtl rtl/filelist_top.f --netlist syn/vnet/top_module.v
#   syn/scripts/run_formality.sh --top top_module --rtl rtl/filelist_top.f --netlist syn/vnet/top_module.v --svf syn/svf/top_module.svf

set -euo pipefail

# Shared execution runtime, including configured tool paths and remote dispatch.
PROJECT_ROOT="${RAT_PROJECT_ROOT:-$(pwd)}"
export RAT_PROJECT_ROOT="$PROJECT_ROOT"
export RAT_TOOL_CATEGORY=equivalence
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_LIB_RUNNER="${RAT_RUNTIME_LIB:-}"
for candidate in "$SCRIPT_DIR/lib/tool-runner.sh" "$SCRIPT_DIR/../../lib/tool-runner.sh" "$PROJECT_ROOT/lib/tool-runner.sh"; do
  if [[ -z "$_LIB_RUNNER" && -f "$candidate" ]]; then _LIB_RUNNER="$candidate"; fi
done
if [[ ! -f "$_LIB_RUNNER" ]]; then
  echo "ERROR: matching tool-runner.sh is missing; update the project templates." >&2
  exit 2
fi
source "$_LIB_RUNNER"
rat_dispatch_wrapper "${BASH_SOURCE[0]}" "$@"

# RAT_PROJECT_ROOT (optional env) overrides the working root so relative paths
# and default output dirs resolve against the project root even when invoked
# from a different CWD. Unset ⇒ cd "$(pwd)" is a no-op (behavior unchanged).

cd "$PROJECT_ROOT"

# ─── Defaults ───────────────────────────────────────────────────────────────
TOP=""
RTL_FILELIST=""
NETLIST=""
SVF=""
LIBERTY=""
OUTDIR="syn/rpt"
SCRIPT_PATH=""
VERBOSE=0

# ─── Usage ──────────────────────────────────────────────────────────────────
usage() {
  cat <<'USAGE'
Usage: syn/scripts/run_formality.sh [OPTIONS]

Options:
  --top <module>      Top-level module name (required)
  --rtl <filelist>    RTL source filelist (.f file, reference)
  --netlist <file>    Gate-level netlist (.v, implementation)
  --svf <file>        SVF guidance file from DC (optional)
  --db <file>         Compiled Synopsys technology library (.db) for read_db
  --liberty <file>    Alias for --db (note: Formality read_db requires compiled .db)
  --outdir <dir>      Report output directory (default: syn/rpt)
  --script <file>     Custom Formality Tcl script
  -v, --verbose       Verbose output
  -h, --help          Show this help
USAGE
  exit 0
}

# ─── Shell-metacharacter validation (self-contained; template is deployed standalone) ──
# Values checked here are interpolated into the tool command line (echoed into
# a replay script) and into the generated Formality Tcl. Reject anything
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

# ─── Parse args ─────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --top)     TOP="$2"; shift 2 ;;
    --rtl)     RTL_FILELIST="$2"; shift 2 ;;
    --netlist) NETLIST="$2"; shift 2 ;;
    --svf)     SVF="$2"; shift 2 ;;
    --db|--liberty) LIBERTY="$2"; shift 2 ;;
    --outdir)  OUTDIR="$2"; shift 2 ;;
    --script)  SCRIPT_PATH="$2"; shift 2 ;;
    -v|--verbose) VERBOSE=1; shift ;;
    -h|--help) usage ;;
    -*)        echo "ERROR: Unknown option: $1" >&2; exit 1 ;;
    *)         echo "ERROR: Unexpected argument: $1" >&2; exit 1 ;;
  esac
done

# --- Verbose: trace the wrapper itself -------------------------------------
# Tool output already goes through `tee`; what --verbose adds is visibility
# into what this wrapper does (path resolution, file discovery, env setup).
[[ "$VERBOSE" -eq 1 ]] && set -x

[[ -z "$TOP" ]] && { echo "ERROR: --top is required" >&2; exit 1; }
[[ -z "$RTL_FILELIST" ]] && { echo "ERROR: --rtl is required" >&2; exit 1; }
[[ -z "$NETLIST" ]] && { echo "ERROR: --netlist is required" >&2; exit 1; }

# --top is emitted into the Tcl (`set_top r:/WORK/$TOP`) and into generated
# file names — require a plain Verilog module identifier.
if ! [[ "$TOP" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
  echo "ERROR: --top must be a Verilog module identifier (got: '$TOP')" >&2
  exit 1
fi
# Paths below feed the eval-free but replayed command line and the generated
# Formality Tcl — validate against shell metacharacters first.
if [[ "${RAT_EXPERIMENT_ACTIVE:-}" == 1 ]]; then
  [[ "$RTL_FILELIST" == /* ]] || RTL_FILELIST="$PROJECT_ROOT/$RTL_FILELIST"
  [[ -z "$NETLIST" || "$NETLIST" == /* ]] || NETLIST="$PROJECT_ROOT/$NETLIST"
  [[ -z "$LIBERTY" || "$LIBERTY" == /* ]] || LIBERTY="$PROJECT_ROOT/$LIBERTY"
  [[ -z "$SCRIPT_PATH" || "$SCRIPT_PATH" == /* ]] || SCRIPT_PATH="$PROJECT_ROOT/$SCRIPT_PATH"
  [[ -z "$SVF" || "$SVF" == /* ]] || SVF="$PROJECT_ROOT/$SVF"
  if [[ -n "$SCRIPT_PATH" && ! -f "$SCRIPT_PATH" ]]; then
    echo "ERROR: experiment --script must name an existing input script" >&2
    exit 2
  fi
fi
validate_shell_safe "--rtl path" "$RTL_FILELIST"
validate_shell_safe "--netlist path" "$NETLIST"
validate_shell_safe "--svf path" "$SVF"
validate_shell_safe "--db/--liberty path" "$LIBERTY"
if [[ -n "$LIBERTY" && "$LIBERTY" == *.lib ]]; then
  echo "WARNING: Formality read_db expects a compiled Synopsys .db library, not raw .lib: $LIBERTY" >&2
fi
if [[ -n "${RAT_EXPERIMENT_ID:-}" ]]; then OUTDIR=$(rat_experiment_output "$OUTDIR"); fi
validate_shell_safe "--outdir path" "$OUTDIR"
validate_shell_safe "--script path" "$SCRIPT_PATH"

mkdir -p "$OUTDIR"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
RUN_CWD="$(pwd)"
if [[ "${RAT_EXPERIMENT_ACTIVE:-}" == 1 ]]; then
  OUTDIR=$(cd "$OUTDIR" && pwd -P)
  RUN_CWD="$OUTDIR"
fi
REPLAY_DIR="$OUTDIR/replay"
mkdir -p "$REPLAY_DIR"
REPLAY_SCRIPT="$REPLAY_DIR/run_formality_${TOP}_${TIMESTAMP}.sh"
REPORT="$OUTDIR/formality_${TOP}_${TIMESTAMP}.log"

# ─── Collect RTL files/options ────────────────────────────────────────────
RTL_ARGS=()
RTL_FILES=()
[[ -f "$RTL_FILELIST" ]] || { echo "ERROR: RTL filelist not found: $RTL_FILELIST" >&2; exit 1; }
# The parser of the simulation, lint and synthesis scripts, so that all of them read the same RTL.
INPUT_HELPER="$(dirname "$_TOOL_RUNNER_RUNTIME")/verify_evidence.py"
if ! grep -q 'def flatten(' "$INPUT_HELPER" 2>/dev/null; then
  echo "ERROR: $INPUT_HELPER is missing or older than this script; update the project templates." >&2
  exit 2
fi
INPUT_ROOT="$(pwd -P)"
INPUT_RECORDS=$("$_TOOL_RUNNER_PYTHON" "$INPUT_HELPER" flatten --root "$INPUT_ROOT" --filelist "$RTL_FILELIST")
while IFS=$'\t' read -r input_kind input_value; do
  # The tool runs in the project root, so the folder names above it need not be safe.
  if ! [[ "$INPUT_ROOT" =~ ^[A-Za-z0-9_./+=@:,-]+$ ]]; then
    [[ "$input_value" != "$INPUT_ROOT" ]] || input_value=.
    input_value="${input_value#"$INPUT_ROOT"/}"
  fi
  case "$input_kind" in
    sources)
      validate_shell_safe "RTL file path" "$input_value"
      RTL_ARGS+=("$input_value")
      RTL_FILES+=("$input_value") ;;
    includes)
      validate_shell_safe "RTL include directory" "$input_value"
      if [[ "$input_value" == *+* ]]; then
        echo "ERROR: +incdir+ cannot name a directory with + in its path: $input_value" >&2
        exit 1
      fi
      RTL_ARGS+=("+incdir+$input_value") ;;
    defines)
      if [[ ! "$input_value" =~ ^[A-Za-z_][A-Za-z0-9_]*(=[A-Za-z0-9_./+=@:,#\'-]*)?$ ]]; then
        echo "ERROR: unsupported filelist define: $input_value" >&2
        exit 1
      fi
      RTL_ARGS+=("+define+$input_value") ;;
  esac
done <<< "$INPUT_RECORDS"
if [[ ${#RTL_FILES[@]} -eq 0 ]]; then
  echo "ERROR: No source files in $RTL_FILELIST" >&2
  exit 1
fi

# ─── Generate Formality Tcl ──────────────────────────────────────────────
FM_TCL="$SCRIPT_PATH"
if [[ -z "$FM_TCL" ]]; then
  FM_TCL="$OUTDIR/formality_${TOP}_${TIMESTAMP}.tcl"
fi

if [[ ! -f "$FM_TCL" ]] || [[ -z "$SCRIPT_PATH" ]]; then
  {
    echo "# Formality equivalence checking script for $TOP"
    echo "# Generated: $(date)"
    echo ""
    [[ -n "$SVF" ]] && echo "set_svf \"$SVF\""
    echo ""
    echo "# --- Reference design (RTL) ---"
    printf 'read_sverilog -container r -libname WORK'
    for f in ${RTL_ARGS[@]+"${RTL_ARGS[@]}"}; do
      printf ' "%s"' "$f"
    done
    printf '\n'
    echo "set_top r:/WORK/$TOP"
    echo ""
    echo "# --- Implementation design (netlist) ---"
    [[ -n "$LIBERTY" ]] && echo "read_db -container i \"$LIBERTY\""
    echo "read_verilog -container i -libname WORK -05 \"$NETLIST\""
    echo "set_top i:/WORK/$TOP"
    echo ""
    echo "# --- Blackbox SRAM wrappers (behavioral vs foundry macro) ---"
    echo "# Select matching boundaries using the actual wrapper names on each side."
    echo "# Example for spreg (also used with sram_sp, tpreg/sram_tp and dpreg/sram_dp):"
    echo "# set_black_box r:/WORK/spreg; set_black_box i:/WORK/spreg"
    echo ""
    echo "# --- Matching and verification ---"
    echo "match"
    echo "set result [verify]"
    echo ""
    echo "# --- Reports ---"
    echo "report_matched_points > \"$OUTDIR/formality_matched_${TOP}.rpt\""
    echo "report_unmatched_points > \"$OUTDIR/formality_unmatched_${TOP}.rpt\""
    echo "report_failing_points > \"$OUTDIR/formality_failing_${TOP}.rpt\""
    echo "report_status > \"$OUTDIR/formality_status_${TOP}.rpt\""
    echo ""
    echo "if {\$result} {"
    echo "  puts \"VERIFICATION PASSED\""
    echo "  exit 0"
    echo "} else {"
    echo "  puts \"VERIFICATION FAILED\""
    echo "  exit 1"
    echo "}"
  } > "$FM_TCL"
fi

# ─── Execute ─────────────────────────────────────────────────────────────
CMD="fm_shell -64bit -f \"$FM_TCL\""

echo "=== Formality Equivalence Check ==="
echo "Top:     $TOP"
echo "RTL:     $RTL_FILELIST (${#RTL_FILES[@]} files)"
echo "Netlist: $NETLIST"
[[ -n "$SVF" ]] && echo "SVF:     $SVF"
echo "Script:  $FM_TCL"
echo "CMD:     $CMD"

cat > "$REPLAY_SCRIPT" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd "$RUN_CWD"
$CMD
EOF
chmod +x "$REPLAY_SCRIPT"
cp "$REPLAY_SCRIPT" "$REPLAY_DIR/run_formality_${TOP}_latest.sh"

# $FM_TCL components (--script / --outdir / --top) validated against shell
# metacharacters above — execute via argv, no eval.
cd "$RUN_CWD"
EXIT_CODE=0
run_tool fm_shell -64bit -f "$FM_TCL" 2>&1 | tee "$REPORT" || EXIT_CODE=${PIPESTATUS[0]}

# ─── Summary ─────────────────────────────────────────────────────────────
echo ""
echo "=== Formality Summary ==="
echo "Top:      $TOP"
echo "Result:   $(grep -E 'PASSED|FAILED' "$REPORT" 2>/dev/null | tail -1 || echo 'UNKNOWN')"
echo "Report:   $REPORT"
echo "Replay:   $REPLAY_SCRIPT"
echo "Exit:     $EXIT_CODE"

exit "$EXIT_CODE"

# rat-version: 1.0.2
