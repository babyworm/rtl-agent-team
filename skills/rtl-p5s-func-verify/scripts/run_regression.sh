#!/usr/bin/env bash
# rat-version: 1.0.1
# Multi-Seed Regression Runner
# Usage:
#   bash run_regression.sh [--seeds "1 42 123 1337 65536"] [--sim icarus|verilator]
#                          [--tb-dir sim/<module>] [--module <module>] [--top <module>_top]
#                          [--test-module test_<module>] [--parallel N] [--mode local|aws-batch]
#
# Local-first policy:
#   - Default mode is local.
#   - AWS Batch mode is opt-in and should only be selected when explicitly requested.
#   - AWS execution requires explicit gate: RTL_ALLOW_AWS=1 and RTL_AWS_BATCH_RUNNER.
#
# Runs cocotb test suite with multiple seeds, captures results per seed,
# and generates a merged regression report.

set -euo pipefail

PROJECT_ROOT="${RAT_PROJECT_ROOT:-$(pwd)}"
export RAT_PROJECT_ROOT="$PROJECT_ROOT"
export RAT_TOOL_CATEGORY=simulators
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_LIB_RUNNER="${RAT_RUNTIME_LIB:-}"
for candidate in "$SCRIPT_DIR/../../rat-init-project/templates/lib/tool-runner.sh" "$PROJECT_ROOT/lib/tool-runner.sh"; do
  if [[ -z "$_LIB_RUNNER" && -f "$candidate" ]]; then _LIB_RUNNER="$candidate"; fi
done
source "$_LIB_RUNNER"
rat_dispatch_wrapper "${BASH_SOURCE[0]}" "$@"
RAT_EVIDENCE_REQUIRED=0
[[ -f "$PROJECT_ROOT/rat_config.json" || -d "$PROJECT_ROOT/.rat" || -d "$PROJECT_ROOT/.rtl-agent-team" ]] && RAT_EVIDENCE_REQUIRED=1


EVIDENCE_HELPER="${RAT_RUNTIME_HELPERS:-$(dirname "$_LIB_RUNNER")}/verify_evidence.py"
[[ -f "$EVIDENCE_HELPER" ]] || EVIDENCE_HELPER="$SCRIPT_DIR/../../../scripts/verify_evidence.py"
REGRESSION_HELPER="$(dirname "$EVIDENCE_HELPER")/regression_evidence.py"
CAMPAIGN_SNAPSHOT=""
COVERAGE_MAKEFILE=""
finish_campaign() {
  local code=$?
  trap - EXIT
  kill_active_jobs
  if [[ -n "$COVERAGE_MAKEFILE" ]]; then rm -f -- "$COVERAGE_MAKEFILE"; fi
  if [[ -n "$CAMPAIGN_SNAPSHOT" ]]; then
    local combined="$CAMPAIGN_OUTDIR/campaign.log" seed_log
    local -a seed_args=()
    for seed_log in "$CAMPAIGN_OUTDIR"/seed_*.log; do
      if [[ -f "$seed_log" ]]; then
        seed_args+=(--seed-log "$seed_log")
        cat "$seed_log"
      fi
    done > "$combined"
    "$RAT_PYTHON" "$EVIDENCE_HELPER" finish --snapshot "$CAMPAIGN_SNAPSHOT" --exit-code "$code" --log "$combined" --failed-seeds "${FAILED_SEEDS:-}" ${seed_args[@]+"${seed_args[@]}"} || code=$?
  fi
  exit "$code"
}

# Defaults
SEEDS="${SEEDS:-1 42 123 1337 65536}"
SIM="${SIM:-}"
MODE="${MODE:-local}"
PARALLEL="${PARALLEL:-}"
TB_DIR="${TB_DIR:-sim}"
MODULE_LABEL="${MODULE:-top}"
RTL_TOP=""
TEST_MODULES=""
COLLECT_COVERAGE=1
RESULTS_DIR="${RESULTS_DIR:-sim/regression}"
COVERAGE_DIR="${COVERAGE_DIR:-sim/coverage}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)_$$"
MAX_FAIL_RATE="${MAX_FAIL_RATE:-5}"  # Halt if failure rate exceeds this %
USER_SET_PARALLEL=0

usage() {
  cat <<'EOF'
Usage: run_regression.sh [OPTIONS]

Options:
  --seeds "1 42 123 ..."   Seed list (space-separated)
  --sim <name>             Simulator (default: icarus)
  --parallel <N>           Concurrent jobs (default: max(1, nproc-2))
  --mode <local|aws-batch> Execution mode (default: local)
  --tb-dir <path>          Testbench directory passed to make -C (default: sim)
  --module <name>          Block label for output metadata (default: top)
  --top <name>             Override the RTL top in the testbench Makefile
  --test-module <names>    Override the cocotb Python test module(s)
  --no-coverage            Run functional regression without collecting coverage
  --max-fail-rate <N>      Early-stop threshold in percent (default: 5)
  RTL_ALLOW_AWS=1          Required env gate for --mode aws-batch
  RTL_AWS_BATCH_RUNNER     Executable path for AWS submission handler
  -h, --help               Show this help
EOF
}

detect_nproc() {
  if command -v nproc >/dev/null 2>&1; then
    nproc
    return
  fi
  if command -v getconf >/dev/null 2>&1; then
    getconf _NPROCESSORS_ONLN 2>/dev/null || true
    return
  fi
  echo "4"
}

default_parallel() {
  local cores
  cores=$(detect_nproc)
  if ! [[ "$cores" =~ ^[0-9]+$ ]]; then
    cores=4
  fi
  local value=$((cores - 2))
  if [[ "$value" -lt 1 ]]; then
    value=1
  fi
  echo "$value"
}

calculate_pass_rate() {
  local passed="$1"
  local total="$2"
  awk -v p="$passed" -v t="$total" 'BEGIN { if (t <= 0) { printf "0.0"; } else { printf "%.1f", (p * 100.0) / t; } }'
}

count_active_jobs() {
  jobs -pr | wc -l | tr -d ' '
}

harvest_new_results() {
  shopt -s nullglob
  local result_files=("$RESULTS_DIR"/seed_*_results.json)
  shopt -u nullglob

  if [[ ${#result_files[@]} -eq 0 ]]; then
    return
  fi

  local result_file
  local seed_value
  for result_file in ${result_files[@]+"${result_files[@]}"}; do
    case "$PROCESSED_RESULT_FILES" in
      *"|${result_file}|"*) continue ;;
    esac
    PROCESSED_RESULT_FILES="${PROCESSED_RESULT_FILES}|${result_file}|"

    if grep -q '"status"[[:space:]]*:[[:space:]]*"PASS"' "$result_file"; then
      PASSED=$((PASSED + 1))
    elif grep -q '"status"[[:space:]]*:[[:space:]]*"FAIL"' "$result_file"; then
      FAILED=$((FAILED + 1))
      seed_value=$(sed -n 's/.*"seed"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$result_file" | head -n 1)
      if [[ -n "$seed_value" ]]; then
        FAILED_SEEDS="$FAILED_SEEDS $seed_value"
      fi
    fi
  done
}

# Each parallel seed is a process group, so the signal also reaches the runner and the simulator.
kill_active_jobs() {
  local pid
  for pid in $(jobs -pr); do
    kill -- "-$pid" 2>/dev/null || true
  done
}

terminate_active_jobs() {
  if [[ -z "$(jobs -pr)" ]]; then
    return
  fi

  echo "Stopping active jobs due to early termination threshold..."
  kill_active_jobs
}

should_halt_by_fail_rate() {
  local completed=$((PASSED + FAILED))
  if [[ "$completed" -le 0 || "$FAILED" -le 0 ]]; then
    return 1
  fi
  local fail_rate=$((FAILED * 100 / completed))
  if [[ "$fail_rate" -gt "$MAX_FAIL_RATE" ]]; then
    echo ""
    echo "HALT: Failure rate ${fail_rate}% exceeds threshold ${MAX_FAIL_RATE}%"
    return 0
  fi
  return 1
}

if [[ $# -eq 0 ]]; then
  :
fi

# Parse arguments
while [[ $# -gt 0 ]]; do
  case "$1" in
    --seeds)
      SEEDS="$2"; shift 2 ;;
    --sim)
      SIM="$2"; shift 2 ;;
    --parallel)
      PARALLEL="$2"; USER_SET_PARALLEL=1; shift 2 ;;
    --mode)
      MODE="$2"; shift 2 ;;
    --tb-dir)
      TB_DIR="$2"; shift 2 ;;
    --module)
      MODULE_LABEL="$2"; shift 2 ;;
    --top)
      RTL_TOP="$2"; shift 2 ;;
    --test-module)
      TEST_MODULES="$2"; shift 2 ;;
    --no-coverage)
      COLLECT_COVERAGE=""; shift ;;
    --max-fail-rate)
      MAX_FAIL_RATE="$2"; shift 2 ;;
    -h|--help)
      usage
      exit 0 ;;
    *)
      echo "Unknown option: $1"
      exit 2 ;;
  esac
done

if [[ -z "$SIM" || "$SIM" == auto ]]; then
  SIM=$(rat_config_value preferences.simulator)
  SIM="${SIM:-icarus}"
fi
case "$SIM" in iverilog) SIM=icarus ;; vsim) SIM=questa ;; xrun) SIM=xcelium ;; esac

if [[ "$MODE" != "local" && "$MODE" != "aws-batch" ]]; then
  echo "ERROR: Unsupported mode: $MODE (supported: local, aws-batch)"
  exit 2
fi

if ! [[ "$MAX_FAIL_RATE" =~ ^[0-9]+$ ]]; then
  echo "ERROR: --max-fail-rate must be an integer: $MAX_FAIL_RATE"
  exit 2
fi

if [[ -z "$PARALLEL" ]]; then
  PARALLEL=$(default_parallel)
fi

if ! [[ "$PARALLEL" =~ ^[0-9]+$ ]] || [[ "$PARALLEL" -lt 1 ]]; then
  echo "ERROR: --parallel must be >= 1: $PARALLEL"
  exit 2
fi

SEED_ARRAY=()
read -r -a SEED_ARRAY <<< "$SEEDS"
if [[ ${#SEED_ARRAY[@]} -eq 0 || "$SEEDS" == *$'\n'* ]]; then
  echo "ERROR: --seeds must contain at least one integer seed" >&2
  exit 2
fi
for _seed in ${SEED_ARRAY[@]+"${SEED_ARRAY[@]}"}; do
  if ! [[ "$_seed" =~ ^[0-9]+$ ]]; then
    echo "ERROR: --seeds entries must be non-negative integers: $_seed" >&2
    exit 2
  fi
done

# The source probe and every seed must see the same command-line overrides.
MAKE_ARGS=("COVERAGE=$COLLECT_COVERAGE")
if [[ -n "$RTL_TOP" ]]; then
  if ! [[ "$RTL_TOP" =~ ^[a-zA-Z_][a-zA-Z0-9_]*$ ]]; then
    echo "ERROR: --top must be an RTL module identifier" >&2; exit 2
  fi
  MAKE_ARGS+=("TOPLEVEL=$RTL_TOP" "COCOTB_TOPLEVEL=$RTL_TOP")
fi
if [[ -n "$TEST_MODULES" ]]; then
  if ! [[ "$TEST_MODULES" =~ ^[a-zA-Z_][a-zA-Z0-9_.,]*$ ]]; then
    echo "ERROR: --test-module must name cocotb Python modules" >&2; exit 2
  fi
  MAKE_ARGS+=("MODULE=$TEST_MODULES" "COCOTB_TEST_MODULES=$TEST_MODULES")
fi
if [[ "${RAT_EXPERIMENT_ACTIVE:-}" == 1 ]]; then
  if [[ ! "$MODULE_LABEL" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]]; then
    echo "ERROR: an experiment requires a module label and numeric seeds" >&2
    exit 2
  fi
  rat_check_experiment_seeds ${SEED_ARRAY[@]+"${SEED_ARRAY[@]}"}
fi
if [[ -n "${RAT_EXPERIMENT_ID:-}" ]]; then
  RESULTS_DIR=$(rat_experiment_output "$RESULTS_DIR")
  COVERAGE_DIR=$(rat_experiment_output "$COVERAGE_DIR")
fi
RESULTS_DIR="$RESULTS_DIR/run_$TIMESTAMP"
mkdir -p "$RESULTS_DIR" "$COVERAGE_DIR"

if [[ "$MODE" == "aws-batch" ]]; then
  if [[ "${RTL_ALLOW_AWS:-0}" != "1" ]]; then
    echo "ERROR: aws-batch mode requires explicit opt-in: set RTL_ALLOW_AWS=1."
    echo "If AWS was not explicitly requested, use --mode local (default)."
    exit 2
  fi

  if [[ -z "${RTL_AWS_BATCH_RUNNER:-}" ]]; then
    echo "ERROR: aws-batch mode requested but no AWS runner configured."
    echo "Set RTL_AWS_BATCH_RUNNER to an executable handler path."
    exit 2
  fi

  if [[ ! -x "$RTL_AWS_BATCH_RUNNER" ]]; then
    echo "ERROR: RTL_AWS_BATCH_RUNNER is not executable: $RTL_AWS_BATCH_RUNNER"
    exit 2
  fi

  exec "$RTL_AWS_BATCH_RUNNER" \
    --seeds "$SEEDS" \
    --sim "$SIM" \
    --parallel "$PARALLEL" \
    --tb-dir "$TB_DIR" \
    --module "$MODULE_LABEL" \
    --results-dir "$RESULTS_DIR" \
    --coverage-dir "$COVERAGE_DIR" \
    --max-fail-rate "$MAX_FAIL_RATE"
fi

AUTO_PARALLEL_MSG=""
if [[ "$USER_SET_PARALLEL" -eq 0 ]]; then
  AUTO_PARALLEL_MSG=" (auto: nproc-2)"
fi

echo "=== Regression Run ==="
echo "Mode: $MODE"
echo "Module: $MODULE_LABEL"
echo "Seeds: $SEEDS"
echo "Simulator: $SIM"
echo "Parallel: $PARALLEL$AUTO_PARALLEL_MSG"
echo "Timestamp: $TIMESTAMP"
echo ""

TOTAL=0
PASSED=0
FAILED=0
FAILED_SEEDS=""
STOP_DISPATCH=0
PROCESSED_RESULT_FILES=""

# Read the testbench Makefile as it is, then append to its SIM_ARGS. Setting SIM_ARGS from outside
# would drop the arguments of a bench with `SIM_ARGS ?=` (environment) or `SIM_ARGS =` (make argument).
# It lies in the bench directory, because a bench may look for its root beside the first makefile.
write_coverage_makefile() {
  cat > "$1" <<'MAKE'
# The bench must not see this file in MAKEFILE_LIST, but the sub-make of cocotb 1 must read it again.
rat_bench_wrapper := $(lastword $(MAKEFILE_LIST))
MAKEFILE_LIST :=
include $(firstword $(wildcard GNUmakefile makefile Makefile))
MAKEFILE_LIST := $(rat_bench_wrapper) $(MAKEFILE_LIST)
# Use override only if needed: after it, make ignores `sim: SIM_ARGS += ...` of the bench.
ifneq ($(filter override command,$(origin SIM_ARGS)),)
override SIM_ARGS += +verilator+coverage+file+$(RAT_COVERAGE_FILE)
else
SIM_ARGS += +verilator+coverage+file+$(RAT_COVERAGE_FILE)
endif
MAKE
}

run_seed() {
  local seed="$1"
  local result_file="$RESULTS_DIR/seed_${seed}_results.json"
  local log_file="$RESULTS_DIR/seed_${seed}.log"
  local sim_build_dir="$RESULTS_DIR/build/${MODULE_LABEL}/seed_${seed}"
  mkdir -p "$sim_build_dir"

  echo "[seed=$seed] Starting..."

  local rc=0 observed
  # make -C changes directory. Keep each seed's build and results at the campaign path.
  sim_build_dir=$(cd "$sim_build_dir" && pwd -P)
  local -a result_args=("COCOTB_RESULTS_FILE=$sim_build_dir/results.xml" "COVERAGE_FILE=$sim_build_dir/.coverage")
  local coverage_file=""
  local -a makefile_args=()
  if [[ -n "$COLLECT_COVERAGE" ]]; then
    # HDL coverage only: cocotb 2 also reads COVERAGE as Python coverage and stops without that package.
    result_args+=("COCOTB_USER_COVERAGE=${COCOTB_USER_COVERAGE:-}")
    if [[ "$SIM" == verilator ]]; then
      # Without this, every seed writes the same coverage.dat in the testbench directory.
      coverage_file="$sim_build_dir/coverage.dat"
      makefile_args=(-f "${COVERAGE_MAKEFILE##*/}" "RAT_COVERAGE_FILE=$coverage_file")
    fi
  fi
  RAT_CONTEXT_TOOL="$SIM" run_tool make -C "$TB_DIR" ${makefile_args[@]+"${makefile_args[@]}"} sim ${MAKE_ARGS[@]+"${MAKE_ARGS[@]}"} SIM="$SIM" RANDOM_SEED="$seed" SIM_BUILD="$sim_build_dir" ${result_args[@]+"${result_args[@]}"} \
       > "$log_file" 2>&1 || rc=$?
  observed=$("$RAT_PYTHON" "$EVIDENCE_HELPER" classify --log "$log_file" --exit-code "$rc")
  if [[ "$observed" == PASS ]]; then
    echo "[seed=$seed] PASS"
    if [[ -n "$coverage_file" && ! -s "$coverage_file" ]]; then
      echo "[seed=$seed] WARNING: no coverage data in $coverage_file. The testbench Makefile must build with coverage when COVERAGE is set and give SIM_ARGS to the simulation."
    fi
    "$RAT_PYTHON" - "$result_file.tmp" "$seed" "$MODULE_LABEL" "$MODE" "$TIMESTAMP" <<'PY'
import json, sys
out, seed, module, mode, ts = sys.argv[1:]
with open(out, "w", encoding="utf-8") as fh:
    json.dump({"seed": int(seed), "module": module, "status": "PASS", "runner": "local", "mode": mode, "timestamp": ts}, fh)
    fh.write("\n")
PY
    mv "$result_file.tmp" "$result_file"
    return 0
  else
    echo "[seed=$seed] FAIL — see $log_file"
    "$RAT_PYTHON" - "$result_file.tmp" "$seed" "$MODULE_LABEL" "$MODE" "$TIMESTAMP" "$log_file" <<'PY'
import json, sys
out, seed, module, mode, ts, log_file = sys.argv[1:]
with open(out, "w", encoding="utf-8") as fh:
    json.dump({"seed": int(seed), "module": module, "status": "FAIL", "runner": "local", "mode": mode, "timestamp": ts, "log": log_file}, fh)
    fh.write("\n")
PY
    mv "$result_file.tmp" "$result_file"
    # Capture waveform if available (sequential mode avoids parallel VCD races)
    if [[ "${RAT_EXPERIMENT_ACTIVE:-}" != 1 && "$PARALLEL" -eq 1 ]]; then
      local vcd_file=""
      for vcd_file in "$TB_DIR"/*.vcd; do
        if [[ -f "$vcd_file" ]]; then
          cp "$vcd_file" "$RESULTS_DIR/seed_${seed}_waveform.vcd" 2>/dev/null || true
          break
        fi
      done
    fi
    return 1
  fi
}

if [[ "$RAT_EVIDENCE_REQUIRED" == 1 ]]; then
  CAMPAIGN_OUTDIR="$(cd "$RESULTS_DIR" && pwd)"
  probe_args=()
  for arg in ${MAKE_ARGS[@]+"${MAKE_ARGS[@]}"}; do probe_args+=(--make-arg "$arg"); done
  CAMPAIGN_SNAPSHOT=$(RAT_CONTEXT_TOOL="$SIM" rat_capture_path "$RAT_PYTHON" "$REGRESSION_HELPER" --root "$PROJECT_ROOT" --tb-dir "$TB_DIR" --outdir "$CAMPAIGN_OUTDIR" --tool "$SIM" --top "${RTL_TOP:-$MODULE_LABEL}" --seeds "$SEEDS" --runner-pid "$$" ${probe_args[@]+"${probe_args[@]}"})
fi
trap finish_campaign EXIT
if [[ -n "$COLLECT_COVERAGE" && "$SIM" == verilator ]]; then
  COVERAGE_MAKEFILE="$TB_DIR/.rat-coverage-$TIMESTAMP.mk"
  write_coverage_makefile "$COVERAGE_MAKEFILE"
fi

# Run seeds (sequential or parallel)
for seed in ${SEED_ARRAY[@]+"${SEED_ARRAY[@]}"}; do
  TOTAL=$((TOTAL + 1))

  if [[ "$PARALLEL" -gt 1 ]]; then
    set -m  # a process group of its own, see kill_active_jobs
    run_seed "$seed" < /dev/null &
    set +m
    while [[ "$(count_active_jobs)" -ge "$PARALLEL" ]]; do
      sleep 0.2
      harvest_new_results
      if should_halt_by_fail_rate; then
        STOP_DISPATCH=1
        terminate_active_jobs
        break
      fi
    done
  else
    if run_seed "$seed"; then
      PASSED=$((PASSED + 1))
    else
      FAILED=$((FAILED + 1))
      FAILED_SEEDS="$FAILED_SEEDS $seed"
    fi
    if should_halt_by_fail_rate; then
      STOP_DISPATCH=1
      break
    fi
  fi

  if [[ "$STOP_DISPATCH" -eq 1 ]]; then
    break
  fi
done

# Wait for remaining parallel jobs and recount
if [[ "$PARALLEL" -gt 1 ]]; then
  while [ "$(count_active_jobs)" -gt 0 ]; do
    sleep 0.2
    harvest_new_results
    if should_halt_by_fail_rate; then
      terminate_active_jobs
      break
    fi
  done
  wait 2>/dev/null || true
  harvest_new_results
fi

COMPLETED=$((PASSED + FAILED))
if [[ "$COMPLETED" -lt "$TOTAL" ]]; then
  FAILED=$((FAILED + TOTAL - COMPLETED))
  echo "ERROR: One or more dispatched seeds produced no complete result" >&2
fi

PASS_RATE=$(calculate_pass_rate "$PASSED" "$TOTAL")

# Summary report
REPORT_FILE="$RESULTS_DIR/results_${TIMESTAMP}.json"
"$RAT_PYTHON" - "$REPORT_FILE" "$TIMESTAMP" "$MODE" "$MODULE_LABEL" "$SIM" "$TOTAL" "$PASSED" "$FAILED" "$PASS_RATE" "$FAILED_SEEDS" "$RESULTS_DIR" <<'PY'
import json, sys
out, ts, mode, module, sim, total, passed, failed, pass_rate, failed_seeds_str, results_dir = sys.argv[1:]
payload = {
    "timestamp": ts,
    "mode": mode,
    "module": module,
    "simulator": sim,
    "seeds_total": int(total),
    "passed": int(passed),
    "failed": int(failed),
    "pass_rate": f"{pass_rate}%",
    "failed_seeds": [int(s) for s in failed_seeds_str.split() if s.isdigit()],
    "results_dir": results_dir,
}
with open(out, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, indent=2)
    fh.write("\n")
PY

echo ""
echo "=== Regression Summary ==="
echo "Seeds: $TOTAL | Passed: $PASSED | Failed: $FAILED"
echo "Pass rate: ${PASS_RATE}%"
[[ -n "$FAILED_SEEDS" ]] && echo "Failed seeds:$FAILED_SEEDS"
echo "Report: $REPORT_FILE"

# Exit with failure if any seed failed
if [[ "$FAILED" -eq 0 ]]; then
  exit 0
fi
exit 1
