#!/usr/bin/env bash
# Coverage Merge Script
# Merges per-seed coverage data into a single report.
# Usage: bash merge_coverage.sh --results-dir sim/regression/run_<timestamp> --coverage-dir sim/coverage/<module>
#
# For Verilator, read merged.dat. merged.info is for HTML reports: it has no toggle metric,
# because Verilator writes toggle points there as lines and branches.

set -euo pipefail

FORMAT="${FORMAT:-verilator}"
COVERAGE_DIR="${COVERAGE_DIR:-sim/coverage}"
OUTPUT="${OUTPUT:-}"
RESULTS_DIR="${RESULTS_DIR:-sim/regression}"
ONE_DIRECTORY=""

usage() {
  cat <<'EOF'
Usage: merge_coverage.sh [OPTIONS]

Options:
  --format <verilator|lcov>  Coverage format (default: verilator)
  --output <path>            Merged output info path (default: <coverage-dir>/merged.info);
                             Verilator also gets the same name with .dat
                             (merged.dat for coverage.info)
  --coverage-dir <dir>       Coverage report directory (default: sim/coverage)
  --results-dir <dir>        Merge everything below this directory
                             (default: the newest run_* campaign in sim/regression)
  -h, --help                 Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --format)       FORMAT="$2"; shift 2 ;;
    --output)       OUTPUT="$2"; shift 2 ;;
    --coverage-dir) COVERAGE_DIR="$2"; shift 2 ;;
    --results-dir)  RESULTS_DIR="$2"; ONE_DIRECTORY=1; shift 2 ;;
    -h|--help)      usage; exit 0 ;;
    *)              echo "ERROR: Unknown option: $1" >&2; exit 2 ;;
  esac
done

: "${OUTPUT:=$COVERAGE_DIR/merged.info}"

if [[ -n "${RAT_EXPERIMENT_ID:-}" ]]; then
  script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
  source "$script_dir/../../rat-init-project/templates/lib/tool-runner.sh"
  rat_lock_experiment
  OUTPUT=$(rat_experiment_output "$OUTPUT")
  COVERAGE_DIR=$(rat_experiment_output "$COVERAGE_DIR")
  RESULTS_DIR=$(rat_experiment_output "$RESULTS_DIR")
fi
HTML_DIR="$COVERAGE_DIR/html"

# Old campaigns can have another bench or older RTL. The names sort by time.
if [[ -z "$ONE_DIRECTORY" ]]; then
  for campaign in "$RESULTS_DIR"/run_*/; do
    if [[ -d "$campaign" ]]; then RESULTS_DIR="${campaign%/}"; fi
  done
fi
echo "Regression results: $RESULTS_DIR"
if grep -rqs --include='seed_*_results.json' '"status": *"FAIL"' "$RESULTS_DIR"; then
  echo "WARNING: failed seeds in $RESULTS_DIR; their coverage does not count for closure" >&2
fi

html_report() {
  if command -v genhtml >/dev/null 2>&1; then
    genhtml "$OUTPUT" -o "$HTML_DIR" --title "Regression Coverage"
    echo "HTML report: $HTML_DIR/index.html"
  else
    echo "No HTML report: genhtml (lcov) is not installed"
  fi
}

mkdir -p "$COVERAGE_DIR" "$(dirname "$OUTPUT")"

case "$FORMAT" in
  verilator)
    echo "Merging Verilator coverage data..."
    # Find all coverage.dat files from regression seeds. Collected into a bash
    # array and passed as argv — file names are single arguments, never
    # re-parsed by the shell (immune to metacharacters in file names).
    DAT_FILES=()
    while IFS= read -r f; do
      DAT_FILES+=("$f")
    done < <(find "$RESULTS_DIR/" -name "coverage.dat" 2>/dev/null | sort)
    if [[ ${#DAT_FILES[@]} -eq 0 ]]; then
      echo "No coverage.dat files found in $RESULTS_DIR/. Only Verilator writes them: run the regression with --sim verilator."
      exit 1
    fi

    DATABASE="${OUTPUT%.info}.dat"
    # coverage.dat is the name of a seed's data: the next merge would count this file as a seed.
    case "$DATABASE" in coverage.dat|*/coverage.dat) DATABASE="${DATABASE%coverage.dat}merged.dat" ;; esac
    verilator_coverage --write "$DATABASE" ${DAT_FILES[@]+"${DAT_FILES[@]}"}
    verilator_coverage --write-info "$OUTPUT" ${DAT_FILES[@]+"${DAT_FILES[@]}"}
    echo "Merged ${#DAT_FILES[@]} coverage files → $DATABASE (for parse_coverage.py), $OUTPUT"

    # Annotate source
    mkdir -p "${COVERAGE_DIR}/annotated"
    verilator_coverage --annotate "${COVERAGE_DIR}/annotated/" ${DAT_FILES[@]+"${DAT_FILES[@]}"}

    html_report
    ;;

  lcov)
    echo "Merging lcov coverage data..."
    INFO_FILES=()
    while IFS= read -r f; do
      # An earlier merge can have written its output below the results directory.
      if [[ ! "$f" -ef "$OUTPUT" ]]; then INFO_FILES+=("$f"); fi
    done < <(find "$RESULTS_DIR/" -name "*.info" 2>/dev/null | sort)
    if [[ ${#INFO_FILES[@]} -eq 0 ]]; then
      echo "No .info files found in $RESULTS_DIR/"
      exit 1
    fi

    # Build lcov merge command as an argv array and invoke directly (no eval):
    # find results are passed as single arguments, so a hostile .info file
    # name cannot inject shell commands.
    MERGE_CMD=(lcov)
    for f in ${INFO_FILES[@]+"${INFO_FILES[@]}"}; do
      MERGE_CMD+=(--add-tracefile "$f")
    done
    MERGE_CMD+=(--output-file "$OUTPUT")
    ${MERGE_CMD[@]+"${MERGE_CMD[@]}"}

    echo "Merged ${#INFO_FILES[@]} coverage files → $OUTPUT"

    html_report
    ;;

  *)
    echo "Unknown format: $FORMAT (supported: verilator, lcov)"
    exit 2
    ;;
esac

# Print summary
echo ""
echo "=== Coverage Summary ==="
if command -v lcov &> /dev/null && [[ -f "$OUTPUT" ]]; then
  lcov --summary "$OUTPUT" 2>&1 | grep -E "lines|functions|branches"
fi
