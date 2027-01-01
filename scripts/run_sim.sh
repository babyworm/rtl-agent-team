#!/usr/bin/env bash
# rat-version: 1.0.6
# run_sim.sh — Simulator-agnostic compile + run script for RTL Agent Team
# Usage: scripts/run_sim.sh [OPTIONS] [SV_FILES...]
#
# Supported simulators: iverilog, verilator, vcs, xrun/xcelium, questa
# Default: iverilog

set -euo pipefail

# RAT_PROJECT_ROOT (optional env) overrides the working root so relative paths
# resolve against the project root even when invoked from a different CWD.
PROJECT_ROOT="${RAT_PROJECT_ROOT:-$(pwd)}"
PROJECT_ROOT="$(cd "$PROJECT_ROOT" && pwd)"
export RAT_PROJECT_ROOT="$PROJECT_ROOT"
SCRIPT_HOME="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ORIGINAL_ARGS=("$@")
RUNNER_PYTHON="${RAT_PYTHON:-python3}"
RUNNER_HELPER="${RAT_RUNTIME_HELPERS:+$RAT_RUNTIME_HELPERS/eda_runner.py}"
for candidate in "$SCRIPT_HOME/eda_runner.py" "$SCRIPT_HOME/../lib/eda_runner.py" "$SCRIPT_HOME/../../lib/eda_runner.py" "$PROJECT_ROOT/lib/eda_runner.py"; do
  [[ -f "$RUNNER_HELPER" ]] || RUNNER_HELPER="$candidate"
done
export RAT_TOOL_CATEGORY=simulators
_PY_SELECTOR="$PROJECT_ROOT/lib/python-util.sh"
for candidate in "$SCRIPT_HOME/../hooks/lib/python-util.sh" "$SCRIPT_HOME/../lib/python-util.sh" "$SCRIPT_HOME/../../lib/python-util.sh"; do
  [[ -f "$_PY_SELECTOR" ]] || _PY_SELECTOR="$candidate"
done
if [[ -f "$_PY_SELECTOR" ]]; then
  source "$_PY_SELECTOR"
  RUNNER_PYTHON=$(rat_select_python)
  export RAT_PYTHON="$RUNNER_PYTHON"
fi

# ─── Defaults ───────────────────────────────────────────────────────────────
SIM="${SIM:-}"
TOP=""
FILELIST=""
OUTDIR="sim/build"
DEFINES=()
PARAMS=()
TRACE=0
SEED=""
TIMEOUT=""
TOOL_ARGS=""
SIM_ARGS=""
COMPILE_ONLY=0
RUN_ONLY=0
DPI_LIB=""
CPP_HARNESS=""
VERBOSE=0
SV_FILES=()
RUN_STAMP=$(date +%Y%m%d_%H%M%S)
RUN_CWD="$(pwd)"
REPLAY_DIR=""
REPLAY_COMPILE=""
REPLAY_RUN=""
REPLAY_ALL=""

# ─── Usage ──────────────────────────────────────────────────────────────────
usage() {
  cat <<'EOF'
Usage: scripts/run_sim.sh [OPTIONS] [SV_FILES...]

Options:
  --sim <name>       Simulator: iverilog|verilator|vcs|xrun|xcelium|questa (default: iverilog)
  --top <module>     Top-level module name (required)
  --filelist <file>  Source filelist (.f file)
  -f <file>          Alias for --filelist
  --outdir <dir>     Output directory (default: sim/build)
  --define KEY=VAL   Preprocessor define (repeatable, -D alias)
  -D KEY=VAL         Alias for --define
  --param KEY=VAL    Parameter override (repeatable, -P alias)
  -P KEY=VAL         Alias for --param
  --trace            Write a waveform to the output directory (iverilog, verilator: VCD)
  --seed <N>         Random seed
  --timeout <cycles> Simulation timeout in cycles
  --tool-args <str>  Simulator-specific compile flags
  --sim-args <str>   Simulator-independent runtime flags
  --compile-only     Compile but do not run
  --run-only         Run only (use existing compiled binary)
  --dpi <lib.so>     DPI-C shared library path (Tier 2 ref model)
  --cpp-harness <file>  Verilator C++ main that drives the DUT (also works on Verilator 4)
  -v, --verbose      Verbose output
  -h, --help         Show this help

Waveforms:
  With iverilog and verilator, --trace dumps the whole top to <outdir>/<top>.vcd. A bench
  that already calls $dumpvars in this build keeps its own file name and scope.
  FST with Verilator: --trace --tool-args "--trace-fst". A --cpp-harness opens its own trace:
  FST, or VCD if it names VerilatedVcdC.

A run that could not start, or whose top nothing drives, is recorded as NOT_RUN. It is
neither a PASS nor a design failure.

Verilator defaults (not applied with --cpp-harness):
  Verilator has no X: registers without a reset start at 0, which hides a missing
  reset to 0. So the same binary first runs once more with them at 1
  (+verilator+rand+reset+1, assertions off), for at most 60 s or a shorter
  RAT_TOOL_TIMEOUT_SECONDS. If it does not pass, a run with only the assertions off
  tells whether the start value is the cause; then a warning names the log. The
  verdict comes from the normal run alone.
    To skip this, for example for a bench that appends to a file, set the start
    value yourself: --sim-args "+verilator+rand+reset+0"
  Assertions are on in every version. Turn them off with --tool-args "--no-assert".
  Units and precision come from the sources. RTL without a `timescale compiles next
  to a bench with one.
    Another default:    --tool-args "--timescale 1ns/1ns" (a finer precision here
                        also applies to files with their own `timescale)

Examples:
  # Basic iverilog simulation
  scripts/run_sim.sh --sim iverilog --top tb_module --outdir sim/module \
    rtl/module/module.sv sim/module/tb_module.sv

  # Verilator with DPI-C reference model
  scripts/run_sim.sh --sim verilator --top tb_module --dpi refc/build/libref.so \
    --filelist rtl/filelist_top.f sim/module/tb_module.sv

  # Multi-seed regression with trace
  scripts/run_sim.sh --sim iverilog --top tb_module --seed 42 --trace \
    rtl/module/module.sv sim/module/tb_module.sv
EOF
  exit 0
}

# The command that repeats this run from the project root, for the Stop message. An execution host gets it from the local script.
RERUN_COMMAND="${RAT_RERUN_COMMAND:-}"
if [[ "${RAT_REMOTE_ACTIVE:-0}" != 1 ]]; then
  RERUN_COMMAND="$SCRIPT_HOME/$(basename "${BASH_SOURCE[0]}")"
  # Not printf %q: bash 3.2 breaks characters of more than one byte.
  RERUN_COMMAND=$("$RUNNER_PYTHON" -I -c 'import os, shlex, sys; sys.stdout.buffer.write(os.fsencode(" ".join(map(shlex.quote, sys.argv[1:]))))' \
    "${RERUN_COMMAND#"$PROJECT_ROOT"/}" ${ORIGINAL_ARGS[@]+"${ORIGINAL_ARGS[@]}"} 2>/dev/null) || RERUN_COMMAND=""
fi
SIM_OPTION=""

# ─── Parse Arguments ────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --sim)        SIM="$2"; SIM_OPTION="$2"; shift 2 ;;
    --top)        TOP="$2"; shift 2 ;;
    --filelist)   FILELIST="$2"; shift 2 ;;
    -f)           FILELIST="$2"; shift 2 ;;
    --outdir)     OUTDIR="$2"; shift 2 ;;
    --define|-D)  DEFINES+=("$2"); shift 2 ;;
    --param|-P)   PARAMS+=("$2"); shift 2 ;;
    --trace)      TRACE=1; shift ;;
    --seed)       SEED="$2"; shift 2 ;;
    --timeout)    TIMEOUT="$2"; shift 2 ;;
    --tool-args)  TOOL_ARGS="$2"; shift 2 ;;
    --sim-args)   SIM_ARGS="$2"; shift 2 ;;
    --compile-only) COMPILE_ONLY=1; shift ;;
    --run-only)   RUN_ONLY=1; shift ;;
    --dpi)        DPI_LIB="$2"; shift 2 ;;
    --cpp-harness) CPP_HARNESS="$2"; shift 2 ;;
    -v|--verbose) VERBOSE=1; shift ;;
    -h|--help)    usage ;;
    -*)           echo "ERROR: Unknown option: $1" >&2; exit 1 ;;
    *)            SV_FILES+=("$1"); shift ;;
  esac
done

if [[ -z "$SIM" || "$SIM" == auto ]]; then
  if [[ -f "$RUNNER_HELPER" ]]; then
    SIM=$("$RUNNER_PYTHON" "$RUNNER_HELPER" get --root "$PROJECT_ROOT" --key preferences.simulator)
    # A local probe says nothing about an SSH/LSF host; keep the old default there.
    if [[ -z "$SIM" && "${RAT_REMOTE_ACTIVE:-0}" != "1" ]]; then
      case "$("$RUNNER_PYTHON" "$RUNNER_HELPER" backend --root "$PROJECT_ROOT" 2>/dev/null)" in
        ssh|lsf) SIM=iverilog ;;
      esac
    fi
    if [[ -z "$SIM" ]]; then
      # Unconfigured project: use a simulator that actually runs here; iverilog stays the first choice.
      for candidate in iverilog verilator vcs xrun vsim; do
        if "$RUNNER_PYTHON" "$RUNNER_HELPER" available --root "$PROJECT_ROOT" --tool "$candidate" >/dev/null 2>&1; then
          SIM="$candidate"; break
        fi
      done
    fi
  else
    for candidate in iverilog verilator vcs xrun vsim; do
      if command -v "$candidate" >/dev/null 2>&1; then
        SIM="$candidate"; break
      fi
    done
  fi
  if [[ -z "$SIM" ]]; then
    echo "ERROR: no simulator is configured or found on PATH (tried iverilog, verilator, vcs, xrun, vsim). Run /rtl-agent-team:rat-setup or pass --sim." >&2
    exit 2
  fi
fi
case "$SIM" in icarus) SIM=iverilog ;; vsim) SIM=questa ;; esac

if [[ -f "$RUNNER_HELPER" && "${RAT_REMOTE_ACTIVE:-0}" != "1" ]]; then
  SELECTED_BACKEND=$("$RUNNER_PYTHON" "$RUNNER_HELPER" backend --root "$PROJECT_ROOT")
  case "$SELECTED_BACKEND" in
    ssh|lsf)
      RAT_RERUN_COMMAND="$RERUN_COMMAND" "$RUNNER_PYTHON" "$RUNNER_HELPER" dispatch --root "$PROJECT_ROOT" --wrapper "${BASH_SOURCE[0]}" -- ${ORIGINAL_ARGS[@]+"${ORIGINAL_ARGS[@]}"}
      exit $?
      ;;
  esac
fi

# Alias normalization
if [[ "$SIM" == "xcelium" ]]; then
  SIM="xrun"
fi

# ─── Validation ─────────────────────────────────────────────────────────────
if [[ -z "$TOP" ]]; then
  echo "ERROR: --top <module> is required" >&2
  exit 1
fi

if [[ ${#SV_FILES[@]} -eq 0 && -z "$FILELIST" && $RUN_ONLY -eq 0 ]]; then
  echo "ERROR: No source files specified. Provide SV files or --filelist" >&2
  exit 1
fi
if [[ -n "$CPP_HARNESS" ]]; then
  if [[ "$SIM" != verilator ]]; then
    echo "ERROR: --cpp-harness requires --sim verilator" >&2
    exit 2
  fi
  SV_FILES+=("$CPP_HARNESS")
fi

# ─── Helpers ────────────────────────────────────────────────────────────────
log() {
  if [[ $VERBOSE -eq 1 ]]; then
    echo "[run_sim.sh] $*"
  fi
}

# ─── Shell-metacharacter validation ─────────────────────────────────────────
# Values checked here are interpolated into command STRINGS that run_cmd()
# passes to eval and appends to generated replay scripts. Reject anything
# outside a path/identifier-safe whitelist so a hostile filelist entry or CLI
# arg cannot inject shell commands. --tool-args/--sim-args are intentionally
# NOT validated: they are documented free-form flag strings supplied directly
# by the invoker (equivalent trust to running the simulator manually).
validate_shell_safe() {
  local label="$1"; shift
  local v
  for v in "$@"; do
    [[ -z "$v" ]] && continue
    if ! [[ "$v" =~ ^[A-Za-z0-9_./+=@:,-]+$ ]]; then
      echo "ERROR: $label contains shell-unsafe characters: '$v'" >&2
      echo "       Allowed: letters, digits, and _ . / + = @ : , -  — rename/move and retry." >&2
      exit 1
    fi
  done
}

# Replay scripts contain shell commands. Quote each validated filename as one
# argument, including when an enclosing workspace directory contains spaces.
shell_path() {
  validate_shell_safe "path" "${1// /_}"
  printf '%q' "$1"
}

init_replay() {
  REPLAY_DIR="${OUTDIR}/replay"
  mkdir -p "$REPLAY_DIR"
  REPLAY_COMPILE="${REPLAY_DIR}/run_${SIM}_${TOP}_compile_${RUN_STAMP}.sh"
  REPLAY_RUN="${REPLAY_DIR}/run_${SIM}_${TOP}_run_${RUN_STAMP}.sh"
  REPLAY_ALL="${REPLAY_DIR}/run_${SIM}_${TOP}_replay_${RUN_STAMP}.sh"

  cat > "$REPLAY_ALL" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd "$RUN_CWD"
EOF
  chmod +x "$REPLAY_ALL"
}

record_replay_step() {
  local phase="$1"
  local cmd="$2"
  local out_script=""
  case "$phase" in
    compile) out_script="$REPLAY_COMPILE" ;;
    run) out_script="$REPLAY_RUN" ;;
    *) return ;;
  esac

  if [[ ! -f "$out_script" ]]; then
    cat > "$out_script" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd "$RUN_CWD"
EOF
    chmod +x "$out_script"
  fi
  printf '%s\n' "$cmd" >> "$out_script"
  printf '%s\n' "$cmd" >> "$REPLAY_ALL"
}

run_cmd() {
  local phase="$1"
  local cmd="$2"
  CURRENT_TOOL="${cmd%% *}"
  if [[ "$phase" == run && $TRACE -eq 1 ]]; then : > "$WAVE_START"; fi
  log "${phase}: $cmd"
  echo "$ $cmd"
  record_replay_step "$phase" "$cmd"
  # Safe: every user-controllable value interpolated into $cmd (top, seed,
  # timeout, defines, params, source files, filelist entries, outdir, dpi lib)
  # is validated against shell metacharacters at setup (validate_shell_safe);
  # --tool-args/--sim-args are trusted invoker pass-through by contract.
  # A separate shell preserves a tool's actual failure code through the log pipe;
  # eval in an errexit pipeline can collapse it to 1 on some Bash versions.
  "$RUNNER_PYTHON" "$RUNNER_HELPER" run --root "$PROJECT_ROOT" --shell-command "$cmd" 2>&1 | tee -a "${SIM_LOG_PREFIX}_${phase}.log"
}

finalize_replay() {
  local latest_compile="${REPLAY_DIR}/run_${SIM}_compile_latest.sh"
  local latest_run="${REPLAY_DIR}/run_${SIM}_run_latest.sh"
  local latest_all="${REPLAY_DIR}/run_${SIM}_replay_latest.sh"

  [[ -f "$REPLAY_COMPILE" ]] && cp "$REPLAY_COMPILE" "$latest_compile"
  [[ -f "$REPLAY_RUN" ]] && cp "$REPLAY_RUN" "$latest_run"
  [[ -f "$REPLAY_ALL" ]] && cp "$REPLAY_ALL" "$latest_all"

  echo ""
  echo "Replay scripts:"
  [[ -f "$REPLAY_COMPILE" ]] && echo "  compile: $REPLAY_COMPILE"
  [[ -f "$REPLAY_RUN" ]] && echo "  run:     $REPLAY_RUN"
  [[ -f "$REPLAY_ALL" ]] && echo "  all:     $REPLAY_ALL"
}

# Build define flags for the target simulator
build_defines() {
  local sim="$1"
  local result=""
  for def in ${DEFINES[@]+"${DEFINES[@]}"}; do
    case "$sim" in
      iverilog|verilator|vcs|xrun|questa)
        result+=" -D${def}"
        ;;
    esac
  done
  echo "$result"
}

# Build param override flags
build_params() {
  local sim="$1"
  local result=""
  for param in ${PARAMS[@]+"${PARAMS[@]}"}; do
    case "$sim" in
      iverilog)   result+=" -P${TOP}.${param}" ;;
      verilator)  result+=" -G${param}" ;;
      vcs)        result+=" -pvalue+${TOP}.${param}" ;;
      xrun)       result+=" -defparam ${TOP}.${param}" ;;
      questa)     result+=" -g${param}" ;;
    esac
  done
  echo "$result"
}

# Read filelist, handling iverilog (-c) vs others (-f) differences
# Also converts +incdir+ to -I for iverilog
read_filelist() {
  local sim="$1"
  local flist="$2"
  local result=""
  local flist_dir
  flist_dir="$(cd "$(dirname "$flist")" && pwd)"

  if [[ ! -f "$flist" ]]; then
    echo "ERROR: Filelist not found: $flist" >&2
    exit 1
  fi

  if [[ "$sim" == "iverilog" ]]; then
    # iverilog: convert +incdir+ to -I, skip empty lines
    # Resolve relative paths against filelist directory for cd-safety
    while IFS= read -r line || [[ -n "$line" ]]; do
      # The normalized filelist has no comments; a // belongs to a value.
      line="${line#"${line%%[![:space:]]*}"}"
      line="${line%"${line##*[![:space:]]}"}"
      [[ -z "$line" ]] && continue

      if [[ "$line" == +incdir+* ]]; then
        local dir="${line#+incdir+}"
        [[ "$dir" != /* ]] && dir="${flist_dir}/${dir}"
        # Filelist content is data, not trusted CLI input — validate before it
        # is interpolated into the eval'd compile command string.
        result+=" -I$(shell_path "$dir")" || return 1
      elif [[ "$line" == +define+* ]]; then
        local define="${line#+define+}"
        if ! [[ "${define//[\'#]/_}" =~ ^[A-Za-z0-9_./+=@:,-]+$ ]]; then
          echo "ERROR: filelist define contains shell-unsafe characters: '$define'" >&2
          echo "       Allowed: letters, digits, and _ . / + = @ : , - # '" >&2
          return 1
        fi
        result+=" -D$(printf '%q' "$define")"
      elif [[ "$line" == -* || "$line" == +* ]]; then
        # Skip other directives not supported by iverilog
        log "Skipping unsupported directive for iverilog: $line"
      else
        [[ "$line" != /* ]] && line="${flist_dir}/${line}"
        # Filelist content is data, not trusted CLI input — validate before it
        # is interpolated into the eval'd compile command string.
        result+=" $(shell_path "$line")" || return 1
      fi
    done < "$flist"
  else
    # verilator/vcs/xrun/questa: use -f directly
    result=" -f $(shell_path "$flist")"
  fi

  echo "$result"
}

# Build plusargs for runtime
build_plusargs() {
  local sim="$1"
  local result=""

  if [[ -n "$SEED" ]]; then
    case "$sim" in
      iverilog)   result+=" +seed=${SEED}" ;;
      verilator)  result+=" +verilator+seed+${SEED}" ;;
      vcs)        result+=" +ntb_random_seed=${SEED}" ;;
      xrun)       result+=" -svseed ${SEED}" ;;
      questa)     result+=" -sv_seed ${SEED}" ;;
    esac
  fi

  if [[ -n "$TIMEOUT" ]]; then
    result+=" +timeout=${TIMEOUT}"
  fi

  if [[ -n "$SIM_ARGS" ]]; then
    result+=" ${SIM_ARGS}"
  fi

  echo "$result"
}

# ─── Setup ──────────────────────────────────────────────────────────────────
# Resolve relative paths against PROJECT_ROOT (honors RAT_PROJECT_ROOT; when
# unset PROJECT_ROOT == $(pwd), identical to the old behavior), then convert
# to absolute BEFORE cd to avoid relative path breakage.
if [[ -n "${RAT_EXPERIMENT_ID:-}" ]]; then
  experiment_lib="${RAT_RUNTIME_LIB:-}"
  for candidate in "$SCRIPT_HOME/../skills/rat-init-project/templates/lib/tool-runner.sh" "$SCRIPT_HOME/../lib/tool-runner.sh" "$SCRIPT_HOME/../../lib/tool-runner.sh"; do
    [[ -f "$experiment_lib" ]] || experiment_lib="$candidate"
  done
  source "$experiment_lib"
  if [[ "$TOP" == */* || "$TOP" == . || "$TOP" == .. ]]; then
    echo "ERROR: --top must name a module in an experiment" >&2
    exit 2
  fi
  rat_lock_experiment
  OUTDIR=$(rat_experiment_output "$OUTDIR")
fi
[[ "$OUTDIR" == /* ]] || OUTDIR="$PROJECT_ROOT/$OUTDIR"
mkdir -p "$OUTDIR"
OUTDIR="$(cd "$OUTDIR" && pwd)"
if [[ -n "$FILELIST" ]]; then
  [[ "$FILELIST" == /* ]] || FILELIST="$PROJECT_ROOT/$FILELIST"
  if [[ ! -f "$FILELIST" ]]; then
    echo "ERROR: Filelist not found: $FILELIST" >&2
    exit 1
  fi
  FILELIST="$(cd "$(dirname "$FILELIST")" && pwd)/$(basename "$FILELIST")"
fi
for _i in "${!SV_FILES[@]}"; do
  [[ "${SV_FILES[$_i]}" == /* ]] || SV_FILES[$_i]="$PROJECT_ROOT/${SV_FILES[$_i]}"
done
[[ -z "$CPP_HARNESS" || "$CPP_HARNESS" == /* ]] || CPP_HARNESS="$PROJECT_ROOT/$CPP_HARNESS"
# DPI library is referenced from compile commands that run after cd "$OUTDIR" —
# resolve it against the project root while we still know it.
[[ -n "$DPI_LIB" && "$DPI_LIB" != /* ]] && DPI_LIB="$PROJECT_ROOT/$DPI_LIB"

# Inputs below are interpolated into eval'd command strings (run_cmd) and
# generated replay scripts — validate against shell metacharacters first.
if [[ "$TOP" == */* || "$TOP" == *..* || "$TOP" == . ]]; then
  echo "ERROR: --top must name a module (no path separators or traversal): '$TOP'" >&2
  exit 1
fi
validate_shell_safe "--top" "$TOP"
validate_shell_safe "--seed" "$SEED"
validate_shell_safe "--timeout" "$TIMEOUT"
shell_path "$OUTDIR" >/dev/null
shell_path "$DPI_LIB" >/dev/null
shell_path "$FILELIST" >/dev/null
[[ ${#DEFINES[@]} -gt 0 ]] && validate_shell_safe "--define" ${DEFINES[@]+"${DEFINES[@]}"}
[[ ${#PARAMS[@]} -gt 0 ]] && validate_shell_safe "--param" ${PARAMS[@]+"${PARAMS[@]}"}

DEFINE_FLAGS=""
if [[ ${#DEFINES[@]} -gt 0 ]]; then
  DEFINE_FLAGS=$(build_defines "$SIM")
fi

PARAM_FLAGS=""
if [[ ${#PARAMS[@]} -gt 0 ]]; then
  PARAM_FLAGS=$(build_params "$SIM")
fi

EVIDENCE_HELPER="${RAT_RUNTIME_HELPERS:+$RAT_RUNTIME_HELPERS/verify_evidence.py}"
for candidate in "$SCRIPT_HOME/verify_evidence.py" "$SCRIPT_HOME/../lib/verify_evidence.py" "$SCRIPT_HOME/../../lib/verify_evidence.py" "$PROJECT_ROOT/lib/verify_evidence.py"; do
  [[ -f "$EVIDENCE_HELPER" ]] || EVIDENCE_HELPER="$candidate"
done
BUILD_CONTEXT="$SIM|$TOP|${DEFINES[*]:-}|${PARAMS[*]:-}|$TRACE|$DPI_LIB|$TOOL_ARGS"
[[ "$SIM" != iverilog ]] || BUILD_CONTEXT+="|-s $TOP"
[[ "$SIM" != vcs ]] || BUILD_CONTEXT+="|-top $TOP"
ORIGINAL_FILELIST="$FILELIST"
FILELIST_FLAGS=""
if [[ -n "$FILELIST" ]]; then
  normalized="$OUTDIR/.rat-inputs.f"
  metadata_status=0
  list_option=--relocate-filelist
  [[ "$SIM" != iverilog ]] || list_option=--write-filelist
  RAT_CONTEXT_TOOL="$SIM" "$RUNNER_PYTHON" "$RUNNER_HELPER" run --root "$PROJECT_ROOT" -- "$RUNNER_PYTHON" "$EVIDENCE_HELPER" inputs --root "$PROJECT_ROOT" --options "$BUILD_CONTEXT" --filelist "$FILELIST" "$list_option" "$normalized" > "$OUTDIR/.rat-inputs.tsv" || metadata_status=$?
  if [[ "$metadata_status" -ne 0 ]]; then cat "$OUTDIR/.rat-inputs.tsv" >&2; exit "$metadata_status"; fi
  FILELIST_FLAGS=$(read_filelist "$SIM" "$normalized")
fi

# A file that the filelist already compiles would be declared twice. After -v it is only a library.
in_filelist() {
  local line last=""
  [[ -n "$FILELIST" && -f "$1" ]] || return 1
  while IFS= read -r line; do
    line="${line#\"}"; line="${line%\"}"
    if [[ "$last" != -v && "$line" -ef "$1" ]]; then return 0; fi
    last="$line"
  done < "$normalized"
  return 1
}
FILES=""
for source_file in ${SV_FILES[@]+"${SV_FILES[@]}"}; do
  if in_filelist "$source_file"; then continue; fi
  FILES+=" $(shell_path "$source_file")"
done
PLUSARGS=$(build_plusargs "$SIM")

# ─── cd to output directory — all tool artifacts stay contained ────────
cd "$OUTDIR"
RUN_CWD="$(pwd)"
init_replay
SIM_LOG_PREFIX="${OUTDIR}/rat_${SIM}_${TOP}_${RUN_STAMP}_$$"
EVIDENCE_HELPER="${RAT_RUNTIME_HELPERS:+$RAT_RUNTIME_HELPERS/verify_evidence.py}"
for candidate in "$SCRIPT_HOME/verify_evidence.py" "$SCRIPT_HOME/../lib/verify_evidence.py" "$SCRIPT_HOME/../../lib/verify_evidence.py" "$PROJECT_ROOT/lib/verify_evidence.py"; do
  [[ -f "$EVIDENCE_HELPER" ]] || EVIDENCE_HELPER="$candidate"
done
if [[ ! -f "$EVIDENCE_HELPER" ]]; then
  echo "ERROR: verify_evidence.py is missing; update project templates." >&2
  exit 1
fi
EVIDENCE_PYTHON="${RAT_PYTHON:-python3}"
if ! "$EVIDENCE_PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  echo "ERROR: simulation evidence requires Python >= 3.9; set RAT_PYTHON." >&2
  exit 1
fi
EVIDENCE_ARGS=(begin --root "$PROJECT_ROOT" --outdir "$OUTDIR" --tool "$SIM" --top "$TOP" --runner-pid "$$" --context "$BUILD_CONTEXT" --options "$BUILD_CONTEXT" --seeds="$SEED" --runtime-args="$SIM_ARGS")
[[ -z "$ORIGINAL_FILELIST" ]] || EVIDENCE_ARGS+=(--filelist "$ORIGINAL_FILELIST")
[[ -z "$DPI_LIB" ]] || EVIDENCE_ARGS+=(--dependency "$DPI_LIB")
[[ ! -f "$PROJECT_ROOT/rat_config.json" ]] || EVIDENCE_ARGS+=(--dependency "$PROJECT_ROOT/rat_config.json")
if [[ ${#SV_FILES[@]} -gt 0 ]]; then
  for source_file in ${SV_FILES[@]+"${SV_FILES[@]}"}; do EVIDENCE_ARGS+=(--source "$source_file"); done
fi
[[ $RUN_ONLY -eq 0 ]] || EVIDENCE_ARGS+=(--run-only)
[[ $COMPILE_ONLY -eq 0 ]] || EVIDENCE_ARGS+=(--compile-only)
case "$SIM" in
  iverilog|vcs) EVIDENCE_ARGS+=(--artifact "$OUTDIR/$TOP") ;;
  verilator) EVIDENCE_ARGS+=(--artifact "$OUTDIR/vlt/$TOP") ;;
  xrun) EVIDENCE_ARGS+=(--artifact "$OUTDIR/xlib") ;;
  questa) EVIDENCE_ARGS+=(--artifact "$OUTDIR/work") ;;
esac
capture_metadata_path() {
  local output status=0
  output=$("$@") || status=$?
  if [[ "$status" -ne 0 ]]; then printf '%s\n' "$output" >&2; return "$status"; fi
  printf '%s\n' "$output" | tail -n 1
}
EVIDENCE_SNAPSHOT=$(RAT_CONTEXT_TOOL="$SIM" capture_metadata_path "$RUNNER_PYTHON" "$RUNNER_HELPER" run --root "$PROJECT_ROOT" -- "$EVIDENCE_PYTHON" "$EVIDENCE_HELPER" ${EVIDENCE_ARGS[@]+"${EVIDENCE_ARGS[@]}"})
# Which step ended the run; finish_simulation reports from these.
PHASE=""
CURRENT_TOOL=""
NOT_RUN=""
WAVE_START="${OUTDIR}/.rat-wave-start"
WAVE_MODULE=""
# Why the run will test nothing, if the top has inputs that nothing drives.
UNDRIVEN=$("$EVIDENCE_PYTHON" "$EVIDENCE_HELPER" undriven --snapshot "$EVIDENCE_SNAPSHOT") || UNDRIVEN=""

# Asks the runner after a failure, because an exit code cannot tell: Icarus returns its error count.
tool_missing() {
  local status=0
  case "$1" in 0|124|129|130|143) return 1 ;; esac
  [[ -n "$CURRENT_TOOL" ]] || return 1
  # An older project helper cannot answer; its usage error says nothing about the tool.
  "$RUNNER_PYTHON" "$RUNNER_HELPER" run --help 2>/dev/null | grep -q -e --probe || return 1
  "$RUNNER_PYTHON" "$RUNNER_HELPER" run --root "$PROJECT_ROOT" --timeout 60 --stall 0 --probe -- "$CURRENT_TOOL" >/dev/null 2>&1 || status=$?
  # 127: the tool is not there. Other codes come from its environment or container, which may also
  # have stopped after a simulation started.
  case "$status" in
    127) ;;
    0|124|129|130|143) return 1 ;;
    *) [[ "$PHASE" == compile ]] ;;
  esac
}

report_waveform() {
  local found
  found=$(find "$OUTDIR" -type f \( -name '*.vcd' -o -name '*.fst' -o -name '*.fsdb' -o -name '*.vpd' -o -name '*.trn' \) \
    -newer "$WAVE_START" -exec ls -t {} + 2>/dev/null | sed -n 1p) || true
  rm -f "$WAVE_START"
  if [[ -n "$found" ]]; then
    echo "[run_sim] Waveform: $found"
    if [[ "$SIM" == verilator && "$found" == *.fst ]] && head -c 1 "$found" | grep -q '[$]'; then
      echo "[run_sim] WARNING: this file has VCD content, because the bench names it .fst. For FST add --tool-args \"--trace-fst\"."
    fi
  elif [[ -n "$CPP_HARNESS" ]]; then
    echo "[run_sim] WARNING: no waveform file (.vcd, .fst) in ${OUTDIR}. The C++ harness must call Verilated::traceEverOn(true) and open the trace file."
  elif [[ -z "$UNDRIVEN" && ( "$SIM" == iverilog || "$SIM" == verilator ) ]]; then
    echo "[run_sim] WARNING: no waveform file (.vcd, .fst) in ${OUTDIR}. The bench controls its own dump. Check the path and extension in its \$dumpfile. If a plusarg or a macro guards its \$dumpvars, set it with --sim-args or --define and rerun with --trace."
  fi
}

finish_simulation() {
  local status=$?
  trap - EXIT
  if [[ $TRACE -eq 1 && -f "$WAVE_START" ]]; then report_waveform; fi
  if [[ -z "$NOT_RUN" ]] && tool_missing "$status"; then
    NOT_RUN="$CURRENT_TOOL could not be started. Run /rtl-agent-team:rat-setup, or pass --sim with an installed simulator"
  fi
  local evidence_log="${SIM_LOG_PREFIX}_evidence.log"
  cat "${SIM_LOG_PREFIX}_compile.log" "${SIM_LOG_PREFIX}_run.log" > "$evidence_log" 2>/dev/null || true
  local finish_args=(finish --snapshot "$EVIDENCE_SNAPSHOT" --exit-code "$status" --log "$evidence_log" --not-run "$NOT_RUN")
  # vcs -R simulates within the compile step.
  [[ "$PHASE" == compile && " $TOOL_ARGS " == *" -R "* ]] || finish_args+=(--phase "$PHASE")
  if [[ $COMPILE_ONLY -eq 0 ]]; then finish_args+=(--runtime-log "${SIM_LOG_PREFIX}_run.log"); else finish_args+=(--compile-only); fi
  # Another simulator is another case. A rerun with --run-only cannot build an edited source.
  [[ -n "$SIM_OPTION" && "$SIM_OPTION" != auto ]] || RERUN_COMMAND+="${RERUN_COMMAND:+ --sim $SIM}"
  [[ $RUN_ONLY -eq 0 ]] || RERUN_COMMAND=""
  RAT_RERUN_COMMAND="$RERUN_COMMAND" "$EVIDENCE_PYTHON" "$EVIDENCE_HELPER" ${finish_args[@]+"${finish_args[@]}"} || status=$?
  finalize_replay || true
  exit "$status"
}
trap finish_simulation EXIT
if [[ $TRACE -eq 1 && $RUN_ONLY -eq 0 && -z "$CPP_HARNESS$UNDRIVEN" && ( "$SIM" == iverilog || "$SIM" == verilator ) ]]; then
  WAVE_FORMAT=vcd
  [[ "$SIM" != verilator || " $TOOL_ARGS " != *"-trace-fst "* ]] || WAVE_FORMAT=fst
  WAVE_MODULE=$("$EVIDENCE_PYTHON" "$EVIDENCE_HELPER" waveform --snapshot "$EVIDENCE_SNAPSHOT" --format "$WAVE_FORMAT") || WAVE_MODULE=""
  [[ -z "$WAVE_MODULE" ]] || WAVE_MODULE=" $(shell_path "$WAVE_MODULE")"
fi
echo "[run_sim] Working directory: $(pwd)"

# ─── Per-Simulator Compile + Run ────────────────────────────────────────────

compile_iverilog() {
  local cmd="iverilog -g2012 -s ${TOP}"
  cmd+=" ${DEFINE_FLAGS} ${PARAM_FLAGS}"
  if [[ $TRACE -eq 1 ]]; then
    cmd+=" -DTRACE_EN"
  fi
  [[ -z "$WAVE_MODULE" ]] || cmd+=" -s rat_wave_dump"
  cmd+=" ${TOOL_ARGS} -o $(shell_path "$OUTDIR/$TOP") ${FILELIST_FLAGS} ${FILES}${WAVE_MODULE}"

  log "Compile: $cmd"
  run_cmd "compile" "$cmd"
}

run_iverilog() {
  local cmd
  cmd="vvp $(shell_path "$OUTDIR/$TOP")"
  if [[ $TRACE -eq 1 ]]; then
    cmd+=" -vcd"
  fi
  cmd+=" ${PLUSARGS}"

  log "Run: $cmd"
  run_cmd "run" "$cmd"
}

compile_verilator() {
  local cmd version
  if [[ -n "$CPP_HARNESS" ]]; then
    cmd="verilator --cc --exe -sv"
  else
    CURRENT_TOOL=verilator
    version=$("$RUNNER_PYTHON" "$RUNNER_HELPER" run --root "$PROJECT_ROOT" -- verilator --version) || {
      printf 'ERROR: could not query the configured Verilator: %s\n' "$version" >&2
      return 2
    }
    if [[ ! "$version" =~ Verilator[[:space:]]+([0-9]+)\.([0-9]+) ]]; then
      printf 'ERROR: unrecognized Verilator version: %s\n' "$version" >&2
      return 2
    fi
    if (( 10#${BASH_REMATCH[1]} < 5 || (10#${BASH_REMATCH[1]} == 5 && 10#${BASH_REMATCH[2]} < 2) )); then
      echo "ERROR: $version cannot run a standalone timed SV testbench (--binary and --timing require Verilator 5.002 or newer)." >&2
      echo "Use --sim iverilog for a compatible SV bench, or select the DUT as --top and pass --cpp-harness <main.cpp> to drive it with this Verilator." >&2
      return 2
    fi
    # RTL without a `timescale next to a bench with one stops on TIMESCALEMOD.
    # A default --timescale would also silence it, but its precision applies to every file.
    # The bench templates name WIDTHEXPAND, which Verilator before 5.008 does not know.
    # Before 5.038, assertions run only with --assert.
    # -j 0 would also verilate in threads, where 5.020 can abort ("destroy locked Thread Pool").
    cmd="verilator --binary --build-jobs 0 --timing -sv --assert -Wno-TIMESCALEMOD -Wfuture-WIDTHEXPAND"
  fi
  cmd+=" ${DEFINE_FLAGS} ${PARAM_FLAGS} ${FILELIST_FLAGS}"
  if [[ $TRACE -eq 1 ]]; then
    cmd+=" --trace"
    # A harness is written for one format: FST, unless it names only the VCD class.
    if [[ -n "$CPP_HARNESS" ]] && { grep -qiE 'verilated_?fst' "$CPP_HARNESS" || ! grep -qiE 'verilated_?vcd' "$CPP_HARNESS"; }; then
      cmd+="-fst"
    fi
  fi
  if [[ -n "$DPI_LIB" ]]; then
    # Verilator has no --dpi-lib option — link the prebuilt DPI library the
    # same way the VCS branch does (path validated shell-safe above).
    cmd+=" -LDFLAGS $(shell_path "$DPI_LIB")"
  fi
  cmd+=" --top-module ${TOP} --Mdir vlt -o ${TOP}"
  cmd+=" ${TOOL_ARGS} ${FILES}${WAVE_MODULE}"
  if [[ -n "$CPP_HARNESS" ]]; then
    cmd+=" && make -C vlt -f V${TOP}.mk"
  fi

  log "Compile: $cmd"
  run_cmd "compile" "$cmd"
}

run_verilator() {
  local cmd="./vlt/${TOP}"
  cmd+=" ${PLUSARGS}"

  # The main that Verilator 5.020 generates never ends a model without delays, such as a DUT alone.
  if [[ -n "$UNDRIVEN" ]]; then
    log "Run: $cmd"
    RAT_TOOL_TIMEOUT_SECONDS=10 run_cmd "run" "$cmd"
    return
  fi

  local start_value_matters=""
  if starts_at_zero; then start_value_matters=$(compare_start_values "$cmd"); fi
  log "Run: $cmd"
  run_cmd "run" "$cmd"
  # Reached only when the run above exits 0.
  if [[ "$start_value_matters" == yes && "$(classify_log 0 "${SIM_LOG_PREFIX}_run.log")" == PASS ]]; then
    echo "[run_sim] WARNING: possible missing reset. This run passes only while registers without a reset start at 0. See ${SIM_LOG_PREFIX}_from_ones.log"
    echo "[run_sim]   Look for a register without a reset, or a bench check that reads one before its reset. A reset that is active from time 0 may also be missed: start it inactive and assert it at #1."
  elif [[ "$start_value_matters" == timeout ]]; then
    echo "[run_sim] Missing resets not checked: the extra run took too long"
  fi
}

# False if the user or the build decides the start value.
starts_at_zero() {
  local classes="vlt/V${TOP}_classes.mk"
  [[ "$SIM_ARGS" != *+verilator+rand+reset+* && " $TOOL_ARGS " != *"-x-initial "* && -z "$CPP_HARNESS" ]] || return 1
  # Only --binary generates a main; this also finds a harness build with --run-only.
  [[ ! -f "$classes" ]] || grep -qF "V${TOP}__main" "$classes"
}

# Prints "yes" if the bench stops passing when registers start at 1. This cannot be the result:
# a register may hold its start value legally, for example data qualified by a valid bit.
# Assertions are off because they, and unique case, also see that value before reset; a bench
# can depend on them, as in assert(randomize()), so that is ruled out. All this goes before the
# normal run, which then overwrites the waveform and coverage.
compare_start_values() {
  local status=0 run_log="${SIM_LOG_PREFIX}_from_ones.log"
  extra_run "$run_log" "$1 +verilator+rand+reset+1 +verilator+noassert" || status=$?
  if [[ $status -eq 124 ]]; then echo timeout; return; fi
  [[ "$(classify_log "$status" "$run_log")" != PASS ]] || return 0
  status=0
  extra_run "${SIM_LOG_PREFIX}_no_assert.log" "$1 +verilator+noassert" || status=$?
  [[ "$(classify_log "$status" "${SIM_LOG_PREFIX}_no_assert.log")" != PASS ]] || echo yes
}

# Runs a command with a short limit, its output only in a log. The dots keep an outer stall
# limit from ending this script. The inner timeout also ends a simulator in a container, which
# can outlive its client.
extra_run() {
  "$RUNNER_PYTHON" -c 'import os, subprocess, sys
limit = min(60, float(os.environ.get("RAT_TOOL_TIMEOUT_SECONDS") or 60))
inner = "$(command -v timeout >/dev/null && echo timeout %g) " % limit
with open(sys.argv[1], "wb") as log:
    run = subprocess.Popen([sys.executable, *sys.argv[3:], "--timeout", str(limit + 2), "--stall", "0",
                            "--", "bash", "-e", "-o", "pipefail", "-c", inner + sys.argv[2]],
                           stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    dots = 0
    while True:
        try:
            status = run.wait(timeout=1)
            break
        except subprocess.TimeoutExpired:
            dots += 1
            print("." if dots > 1 else "[run_sim] looking for missing resets .", end="", file=sys.stderr, flush=True)
if dots:
    print(file=sys.stderr)
sys.exit(status if status >= 0 else 128 - status)' \
    "$1" "$2" "$RUNNER_HELPER" run --root "$PROJECT_ROOT"
}

classify_log() {
  "$EVIDENCE_PYTHON" -B -c 'import sys
sys.path.insert(0, sys.argv[1])
from verify_evidence import classify
print(classify(int(sys.argv[2]), open(sys.argv[3], errors="replace").read()))' \
    "$(dirname "$EVIDENCE_HELPER")" "$1" "$2" || true
}

compile_vcs() {
  local cmd="vcs -full64 -sverilog +v2k -top ${TOP}"
  cmd+=" ${DEFINE_FLAGS} ${PARAM_FLAGS} ${FILELIST_FLAGS}"
  if [[ $TRACE -eq 1 ]]; then
    cmd+=" +vcs+vcdpluson"
  fi
  if [[ -n "$DPI_LIB" ]]; then
    cmd+=" -LDFLAGS \"${DPI_LIB}\""
  fi
  cmd+=" ${TOOL_ARGS} -o $(shell_path "$OUTDIR/$TOP") ${FILES}"

  log "Compile: $cmd"
  run_cmd "compile" "$cmd"
}

run_vcs() {
  local cmd="./${TOP}"
  cmd+=" ${PLUSARGS}"

  log "Run: $cmd"
  run_cmd "run" "$cmd"
}

compile_xrun() {
  # Xcelium's multi-step flow is compile -> elaborate -> run(-R). `-compile` only
  # parses and analyses; it does not produce a snapshot. `-R` reinvokes an
  # *existing* snapshot without recompiling or re-elaborating, so compiling and
  # then jumping straight to -R leaves nothing for -R to open. The elaborate step
  # is what writes the snapshot into -xmlibdirname, and every step must name the
  # same library directory.
  local common=" ${DEFINE_FLAGS} ${PARAM_FLAGS} ${FILELIST_FLAGS}"
  if [[ $TRACE -eq 1 ]]; then
    common+=" -access +rwc"
  fi
  if [[ -n "$DPI_LIB" ]]; then
    common+=" -sv_lib $(shell_path "$DPI_LIB")"
  fi
  common+=" -xmlibdirname $(shell_path "$OUTDIR/xlib") ${TOOL_ARGS}"

  local cmd="xrun -compile -sv${common} ${FILES}"
  log "Compile: $cmd"
  run_cmd "compile" "$cmd"

  local elab_cmd="xrun -elaborate -sv${common} -top ${TOP} ${FILES}"
  log "Elaborate: $elab_cmd"
  run_cmd "compile" "$elab_cmd"
}

run_xrun() {
  local cmd
  cmd="xrun -R -xmlibdirname $(shell_path "$OUTDIR/xlib")"
  if [[ $TRACE -eq 1 ]]; then
    local trace_tcl="${OUTDIR}/rat_xrun_trace.tcl"
    printf 'database -open waves.shm -default\nprobe -create -all -depth all\nrun\nexit\n' > "$trace_tcl"
    cmd+=" -input $(shell_path "$trace_tcl")"
  fi
  cmd+=" ${PLUSARGS}"

  log "Run: $cmd"
  run_cmd "run" "$cmd"
}

compile_questa() {
  run_cmd "compile" "vlib work"
  local cmd="vlog -sv -work work"
  cmd+=" ${DEFINE_FLAGS} ${FILELIST_FLAGS}"
  cmd+=" ${TOOL_ARGS} ${FILES}"

  log "Compile: $cmd"
  run_cmd "compile" "$cmd"

  # Optimize (Questa accepts -g<param> overrides on vopt/vsim, not vlog)
  local opt_cmd="vopt +acc -work work${PARAM_FLAGS} ${TOP} -o ${TOP}_opt"
  if [[ -n "$DPI_LIB" ]]; then
    opt_cmd+=" -sv_lib $(shell_path "$DPI_LIB")"
  fi
  log "Optimize: $opt_cmd"
  run_cmd "compile" "$opt_cmd"
}

run_questa() {
  local do_cmds="run -all; quit -f"
  if [[ $TRACE -eq 1 ]]; then
    do_cmds="vcd file ${TOP}.vcd; vcd add -r /*; run -all; quit -f"
  fi
  local cmd="vsim -c -work work ${TOP}_opt -do \"${do_cmds}\""
  cmd+=" ${PLUSARGS}"

  log "Run: $cmd"
  run_cmd "run" "$cmd"
}

# ─── Main Execution ─────────────────────────────────────────────────────────
echo "=== run_sim.sh: ${SIM} | top=${TOP} | outdir=${OUTDIR} ==="

EXIT_CODE=0

if [[ $RUN_ONLY -eq 0 ]]; then
  PHASE=compile
  echo "--- Compile ---"
  case "$SIM" in
    iverilog)   compile_iverilog ;;
    verilator)  compile_verilator ;;
    vcs)        compile_vcs ;;
    xrun)       compile_xrun ;;
    questa)     compile_questa ;;
    *)
      echo "ERROR: Unsupported simulator: $SIM" >&2
      echo "Supported: iverilog, verilator, vcs, xrun (xcelium), questa" >&2
      NOT_RUN="$SIM is not a supported simulator. Pass --sim iverilog, verilator, vcs, xrun or questa"
      exit 1
      ;;
  esac
  echo "--- Compile OK ---"
fi

if [[ $COMPILE_ONLY -eq 0 ]]; then
  PHASE=run
  echo "--- Run ---"
  case "$SIM" in
    iverilog)   run_iverilog ;;
    verilator)  run_verilator ;;
    vcs)        run_vcs ;;
    xrun)       run_xrun ;;
    questa)     run_questa ;;
  esac
  EXIT_CODE=$?
  echo "--- Run complete (exit code: ${EXIT_CODE}) ---"
fi

exit $EXIT_CODE
