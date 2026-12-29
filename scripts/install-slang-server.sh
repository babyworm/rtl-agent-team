#!/usr/bin/env bash
# slang-server (hudson-trading) install script
# Installs the pinned upstream release binary after a checksum check, and builds the
# SystemVerilog LSP from source where no release binary runs.
# https://github.com/hudson-trading/slang-server

set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-${HOME}/.local/bin}"
BUILD_DIR="${BUILD_DIR:-${HOME}/.local/src/slang-server}"
REPO_URL="https://github.com/hudson-trading/slang-server.git"
# Pinned release. When raising it, take the new digests from the GitHub release API:
#   gh api repos/hudson-trading/slang-server/releases/latest --jq '.assets[]|.name+" "+.digest'
RELEASE_VERSION="v0.3.1"
RELEASE_BASE="${SLANG_SERVER_RELEASE_BASE:-https://github.com/hudson-trading/slang-server/releases/download}"
MIN_CMAKE_VERSION="3.28"
MIN_GCC_VERSION="11"
# slang's code generators need Python >= 3.9 (str.removesuffix).
PYTHON_BIN="${SLANG_SERVER_PYTHON:-}"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log_info()    { echo -e "${BLUE}[INFO]${NC} $1"; }
log_success() { echo -e "${GREEN}[OK]${NC} $1"; }
log_warning() { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error()   { echo -e "${RED}[ERROR]${NC} $1"; }

command_exists() { command -v "$1" >/dev/null 2>&1; }

# Compare semver: returns 0 if $1 >= $2
version_gte() {
    awk -v current="$1" -v minimum="$2" 'BEGIN {
        current_count = split(current, current_parts, ".")
        minimum_count = split(minimum, minimum_parts, ".")
        part_count = current_count > minimum_count ? current_count : minimum_count
        for (part_index = 1; part_index <= part_count; part_index++) {
            current_part = part_index <= current_count ? current_parts[part_index] + 0 : 0
            minimum_part = part_index <= minimum_count ? minimum_parts[part_index] + 0 : 0
            if (current_part > minimum_part) exit 0
            if (current_part < minimum_part) exit 1
        }
        exit 0
    }'
}

python_ok() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
}

# Pick an interpreter explicitly: CMake's FindPython may otherwise select an
# older python (e.g. ~/.local/bin/python3.8) that is not the PATH default.
find_python() {
    local cand
    if [[ -n "$PYTHON_BIN" ]]; then
        python_ok "$PYTHON_BIN" && return 0
        log_error "SLANG_SERVER_PYTHON=$PYTHON_BIN is not a Python >= 3.9 interpreter"
        return 1
    fi
    for cand in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9; do
        if command_exists "$cand" && python_ok "$cand"; then
            PYTHON_BIN="$(command -v "$cand")"
            return 0
        fi
    done
    log_error "python3 >= 3.9 not found"
    return 1
}

check_prerequisites() {
    log_info "Checking build prerequisites..."
    local ok=true

    # python (build-time code generation)
    if find_python; then
        log_success "python: $PYTHON_BIN"
    else
        ok=false
    fi

    # git
    if command_exists git; then
        log_success "git: $(git --version)"
    else
        log_error "git not found"
        ok=false
    fi

    # cmake
    if command_exists cmake; then
        local cmake_ver
        cmake_ver="$(cmake --version | sed -n '1s/[^0-9]*\([0-9][0-9.]*\).*/\1/p')"
        if version_gte "$cmake_ver" "$MIN_CMAKE_VERSION"; then
            log_success "cmake: $cmake_ver (>= $MIN_CMAKE_VERSION)"
        else
            log_error "cmake $cmake_ver too old (need >= $MIN_CMAKE_VERSION)"
            ok=false
        fi
    else
        log_error "cmake not found"
        ok=false
    fi

    # C++20 compiler
    if command_exists g++; then
        local gcc_ver
        gcc_ver="$(g++ -dumpversion | cut -d. -f1)"
        if [[ "$gcc_ver" -ge "$MIN_GCC_VERSION" ]]; then
            log_success "g++: $(g++ --version | sed -n '1p') (>= GCC $MIN_GCC_VERSION)"
        else
            log_error "g++ $gcc_ver too old (need >= GCC $MIN_GCC_VERSION for C++20)"
            ok=false
        fi
    elif command_exists clang++; then
        log_success "clang++: $(clang++ --version | sed -n '1p')"
    else
        log_error "No C++20 compiler found (need g++ >= 11 or clang++ >= 17)"
        ok=false
    fi

    # ninja (optional but faster)
    if command_exists ninja; then
        log_success "ninja: $(ninja --version) (will use for faster builds)"
    else
        log_warning "ninja not found (will use make, install ninja-build for faster builds)"
    fi

    if [[ "$ok" != true ]]; then
        echo ""
        log_error "Missing prerequisites. Install them first:"
        echo "  Ubuntu/Debian: sudo apt install git cmake g++ ninja-build"
        echo "  Fedora:        sudo dnf install git cmake gcc-c++ ninja-build"
        echo "  Arch:          sudo pacman -S git cmake gcc ninja"
        echo "  macOS:         brew install cmake ninja"
        return 1
    fi

    return 0
}

clone_or_update() {
    if [[ -d "$BUILD_DIR/.git" ]]; then
        log_info "Updating existing source at $BUILD_DIR..."
        cd "$BUILD_DIR"
        git fetch origin
        git checkout main
        git pull origin main
        git submodule update --init
    else
        log_info "Cloning slang-server to $BUILD_DIR..."
        mkdir -p "$(dirname "$BUILD_DIR")"
        git clone "$REPO_URL" "$BUILD_DIR"
        cd "$BUILD_DIR"
        git submodule update --init
    fi
    log_success "Source ready at $BUILD_DIR"
}

build() {
    cd "$BUILD_DIR"
    log_info "Configuring with CMake..."

    local cmake_args=("-B" "build" "-DCMAKE_BUILD_TYPE=Release")

    cmake_args+=("-DPython_EXECUTABLE=$PYTHON_BIN")

    # Use ninja if available
    if command_exists ninja; then
        cmake_args+=("-G" "Ninja")
    fi

    # Arch Linux workaround: use vendored fmt
    if [[ -f /etc/arch-release ]]; then
        cmake_args+=("-DCMAKE_DISABLE_FIND_PACKAGE_fmt=TRUE")
        log_info "Arch Linux detected: using vendored fmt"
    fi

    cmake ${cmake_args[@]+"${cmake_args[@]}"}

    log_info "Building slang-server (this may take a few minutes)..."
    local nproc
    nproc="$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)"
    cmake --build build -j"$nproc" --target slang_server

    log_success "Build complete"
}

# Replace the installed binary in one step, so a failed copy keeps the old one.
place_binary() {
    local staged="$INSTALL_DIR/.slang-server.$$"
    mkdir -p "$INSTALL_DIR"
    if ! cp "$1" "$staged" || ! chmod 755 "$staged" || ! mv -f "$staged" "$INSTALL_DIR/slang-server"; then
        rm -f "$staged"
        log_error "Could not write $INSTALL_DIR/slang-server"
        return 1
    fi
    log_success "Installed to $INSTALL_DIR/slang-server"
}

sha256_of() {
    if command_exists sha256sum; then
        sha256sum "$1" | cut -d' ' -f1
    else
        shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

# Sets ASSET and ASSET_SHA256 for this host; fails when upstream publishes no binary for it.
select_release_asset() {
    case "${SLANG_SERVER_OS:-$(uname -s)}/${SLANG_SERVER_ARCH:-$(uname -m)}" in
        Darwin/arm64|Darwin/x86_64)
            ASSET="slang-server-macos.tar.gz"
            ASSET_SHA256="301294c9e28a8b5305210e36415a308500ea41a1495c97211653899cb0a7fa64" ;;
        Linux/x86_64|Linux/amd64)
            ASSET="slang-server-linux-x64.tar.gz"
            ASSET_SHA256="5162701e675e5b2cc8b43eab1b98a2af8bc2081667fc80d07aa971866bc9b867" ;;
        Linux/aarch64|Linux/arm64)
            ASSET="slang-server-linux-arm64.tar.gz"
            ASSET_SHA256="5cd14dc98e92a622f4627677cc6029f328aed1b8d221a0495fcb4156676264c3" ;;
        *) return 1 ;;
    esac
    # A mirror that repackages the archive supplies its own digest.
    ASSET_SHA256="${SLANG_SERVER_SHA256:-$ASSET_SHA256}"
}

# Returns 1 when no release binary can run here (the caller builds from source).
# A checksum mismatch ends the script: that archive is not the one upstream published.
install_prebuilt() {
    local work actual
    if ! select_release_asset; then
        log_info "No release binary for $(uname -s)/$(uname -m)"
        return 1
    fi
    if ! command_exists curl || ! command_exists tar ||
        ! { command_exists sha256sum || command_exists shasum; }; then
        log_warning "curl, tar and sha256sum (or shasum) are needed for the release binary"
        return 1
    fi

    # Work inside INSTALL_DIR: /tmp may be mounted noexec, and the binary is test-run first.
    if ! mkdir -p "$INSTALL_DIR" || ! work="$(mktemp -d "$INSTALL_DIR/.slang-server.XXXXXX")"; then
        log_error "Cannot write to $INSTALL_DIR"
        exit 1
    fi
    # shellcheck disable=SC2064  # expand now: $work is local to this function
    trap "rm -rf '$work'" EXIT
    log_info "Downloading slang-server $RELEASE_VERSION ($ASSET)..."
    if ! curl -fsSL --connect-timeout 10 --max-time 180 -o "$work/$ASSET" "$RELEASE_BASE/$RELEASE_VERSION/$ASSET"; then
        log_warning "Download failed"
        return 1
    fi
    actual="$(sha256_of "$work/$ASSET")"
    if [[ "$actual" != "$ASSET_SHA256" ]]; then
        log_error "Checksum mismatch for $ASSET: expected $ASSET_SHA256, got $actual"
        log_error "Nothing was installed. A proxy may have replaced the file; '$0 build' compiles from source."
        exit 1
    fi
    mkdir "$work/bin"
    if ! tar -xzf "$work/$ASSET" -C "$work/bin" || ! "$work/bin/slang-server" --version >/dev/null 2>&1; then
        log_warning "The release binary does not run on this host"
        return 1
    fi
    place_binary "$work/bin/slang-server" || exit 1  # a source build could not write it either
}

install_release_or_source() {
    if ! install_prebuilt; then
        log_info "Building from source instead..."
        install_from_source
    fi
}

install_from_source() {
    check_prerequisites
    clone_or_update
    build
    install_binary
}

install_binary() {
    cd "$BUILD_DIR"

    # Find the built binary (portable across GNU find and macOS BSD find)
    local binary="" candidate
    for name in slang-server slang_server; do
        while IFS= read -r candidate; do
            if [[ -n "$candidate" && -x "$candidate" ]]; then
                binary="$candidate"
                break 2
            fi
        done < <(find build -name "$name" -type f 2>/dev/null)
    done

    if [[ -z "$binary" ]]; then
        log_error "Built binary not found in build/"
        return 1
    fi

    place_binary "$binary"
}

# The binary scripts/run-slang-server.sh starts; keep the same order as that launcher.
active_server() {
    local candidate
    for candidate in "$(command -v slang-server 2>/dev/null)" \
        "$HOME/.local/bin/slang-server" /usr/local/bin/slang-server; do
        if [[ -n "$candidate" && -x "$candidate" ]]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

verify_install() {
    local installed="$INSTALL_DIR/slang-server" active
    echo ""
    if ! "$installed" --version; then
        log_error "$installed does not run"
        return 1
    fi
    active="$(active_server || true)"
    if [[ -z "$active" ]]; then
        log_warning "Claude Code cannot find $installed yet. Add its directory to PATH in your shell profile:"
        echo "    export PATH=\"$INSTALL_DIR:\$PATH\""
    elif ! [[ "$active" -ef "$installed" ]]; then
        log_warning "Claude Code will start $active, which comes before $installed. Remove it or reorder PATH."
    else
        log_success "slang-server is ready. Run /reload-plugins or restart Claude Code to use it."
    fi
}

check_status() {
    echo ""
    echo "======================================"
    echo "  SystemVerilog LSP Status"
    echo "======================================"
    echo ""

    local server
    if server="$(active_server)"; then
        log_success "slang-server: $server"
        "$server" --version 2>&1 | sed -n '1p' || true
    else
        log_warning "slang-server: not found"
    fi
    echo ""

    for cmd in svls verible-verilog-ls slang; do
        if command_exists "$cmd"; then
            log_success "$cmd: $(which "$cmd")"
            "$cmd" --version 2>&1 | sed -n '1p' || true
        else
            log_warning "$cmd: not found"
        fi
        echo ""
    done
}

uninstall() {
    if [[ -f "$INSTALL_DIR/slang-server" ]]; then
        rm -f "$INSTALL_DIR/slang-server"
        log_success "Removed $INSTALL_DIR/slang-server"
    else
        log_warning "slang-server not found in $INSTALL_DIR"
    fi

    if [[ -d "$BUILD_DIR" ]]; then
        read -r -p "Remove source directory $BUILD_DIR? [y/N]: " confirm
        if [[ "$confirm" =~ ^[Yy] ]]; then
            rm -rf "$BUILD_DIR"
            log_success "Removed $BUILD_DIR"
        fi
    fi
}

usage() {
    echo "Usage: $0 [command]"
    echo ""
    echo "Commands:"
    echo "  install     Install the $RELEASE_VERSION release binary, or build from source if none runs (default)"
    echo "  build       Build the latest source and install it"
    echo "  check       Check installed SV language servers"
    echo "  update      Rebuild from the latest source if you built it, or reinstall $RELEASE_VERSION"
    echo "  uninstall   Remove slang-server binary and source"
    echo "  help        Show this help"
    echo ""
    echo "Options:"
    echo "  INSTALL_DIR=<path>  Override install directory (default: ~/.local/bin)"
    echo "  BUILD_DIR=<path>    Override build directory (default: ~/.local/src/slang-server)"
    echo "  SLANG_SERVER_RELEASE_BASE=<url>  Release mirror (add SLANG_SERVER_SHA256 if it repackages)"
}

main() {
    local cmd="${1:-install}"

    case "$cmd" in
        install)
            install_release_or_source
            verify_install
            ;;
        build)
            install_from_source
            verify_install
            ;;
        update)
            log_info "Updating slang-server..."
            if [[ -d "$BUILD_DIR/.git" ]]; then
                install_from_source
            else
                install_release_or_source
            fi
            verify_install
            ;;
        check|status)
            check_status
            ;;
        uninstall|remove)
            uninstall
            ;;
        help|-h|--help)
            usage
            ;;
        *)
            log_error "Unknown command: $cmd"
            usage
            exit 1
            ;;
    esac
}

main "$@"
