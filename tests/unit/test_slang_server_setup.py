"""slang-server install and launch, driven offline through a local release folder."""

import hashlib
import json
import os
import platform
import subprocess
import tarfile

import pytest

from tests.conftest import REPO_ROOT

INSTALLER = REPO_ROOT / "scripts/install-slang-server.sh"
LAUNCHER = REPO_ROOT / "scripts/run-slang-server.sh"
SYSTEM_PATH = "/usr/bin:/bin"

pytestmark = pytest.mark.skipif(platform.system() not in ("Darwin", "Linux"), reason="POSIX hosts only")


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


@pytest.fixture
def host(tmp_path):
    """A fake HOME plus a release folder holding one macOS archive."""
    home = tmp_path / "home"
    home.mkdir()
    archive = tmp_path / "release/v0.3.1/slang-server-macos.tar.gz"
    archive.parent.mkdir(parents=True)

    def publish(body):
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(script(tmp_path / "stage/slang-server", body), "./slang-server")

    publish('echo "slang-server version 9.9.9 $*"\n')

    def install(*args, sha=None, **extra):
        # /bin/bash is 3.2 on macOS: the version that broke the old installer.
        env = {"HOME": str(home), "PATH": SYSTEM_PATH, "SLANG_SERVER_OS": "Darwin", "SLANG_SERVER_ARCH": "arm64",
               "SLANG_SERVER_RELEASE_BASE": f"file://{tmp_path}/release",
               "SLANG_SERVER_SHA256": sha or hashlib.sha256(archive.read_bytes()).hexdigest(), **extra}
        return subprocess.run(["/bin/bash", str(INSTALLER), *(args or ("install",))], env=env, text=True,
                              capture_output=True, timeout=60)

    install.home, install.binary, install.publish = home, home / ".local/bin/slang-server", publish
    return install


def test_prebuilt_install_needs_no_compiler(host):
    result = host()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "9.9.9" in subprocess.run([str(host.binary), "--version"], capture_output=True, text=True).stdout
    assert not (host.home / ".local/src").exists()


def test_checksum_mismatch_installs_nothing(host):
    result = host(sha="0" * 64)
    assert result.returncode != 0
    assert "checksum" in (result.stdout + result.stderr).lower()
    assert not host.binary.exists()
    assert "Building from source" not in result.stdout, "a tampered archive must stop the install"


def test_binary_that_does_not_run_never_replaces_the_working_one(host, tmp_path):
    assert host().returncode == 0
    before = host.binary.read_bytes()
    host.publish("exit 1\n")
    script(tmp_path / "tools/git", "exit 1\n")  # stop the source build here on hosts with a toolchain
    result = host(PATH=f"{tmp_path}/tools:{SYSTEM_PATH}")
    assert result.returncode != 0 and "Building from source" in result.stdout
    assert host.binary.read_bytes() == before
    assert [path.name for path in host.binary.parent.iterdir()] == ["slang-server"], "staging files left behind"


def test_install_outside_the_launcher_locations_is_not_called_ready(host, tmp_path):
    result = host(INSTALL_DIR=str(tmp_path / "elsewhere"))
    assert result.returncode == 0, result.stderr
    if "Claude Code will start" not in result.stdout:  # a system-wide server on this host
        assert f'export PATH="{tmp_path}/elsewhere:$PATH"' in result.stdout
    assert "is ready" not in result.stdout


def test_older_server_on_path_is_reported(host, tmp_path):
    old = script(tmp_path / "old/slang-server", "echo old\n")
    result = host(PATH=f"{old.parent}:{SYSTEM_PATH}")
    assert f"will start {old}" in result.stdout and "is ready" not in result.stdout


def test_update_without_a_source_checkout_reinstalls_the_release(host):
    assert host().returncode == 0
    result = host("update")
    assert result.returncode == 0 and "Building" not in result.stdout, result.stdout + result.stderr


def test_check_reports_a_server_that_is_not_on_path(host):
    assert host().returncode == 0
    assert str(host.binary) in host("check").stdout


def test_unavailable_download_falls_back_to_the_source_build(host, tmp_path):
    tools = tmp_path / "tools"
    script(tools / "git", 'case "$1" in --version) echo git;; clone) mkdir -p "$3/.git";; esac\n')
    script(tools / "g++", 'case "$1" in -dumpversion) echo 15;; *) echo g++;; esac\n')
    script(tools / "cmake", 'case "$1" in --version) echo "cmake version 4.0.0";; --build) mkdir -p build/bin; '
                            'printf "#!/bin/sh\\necho built\\n" > build/bin/slang-server; '
                            'chmod +x build/bin/slang-server;; esac\n')
    script(tools / "python3", "exit 0\n")
    result = host(SLANG_SERVER_RELEASE_BASE=f"file://{tmp_path}/missing", PATH=f"{tools}:{SYSTEM_PATH}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "built" in subprocess.run([str(host.binary)], capture_output=True, text=True).stdout


def test_lsp_command_is_the_bundled_launcher():
    config = json.loads((REPO_ROOT / ".lsp.json").read_text())["systemverilog"]
    assert config["command"] == "${CLAUDE_PLUGIN_ROOT}/scripts/run-slang-server.sh"
    assert os.access(LAUNCHER, os.X_OK)
    assert set(config["extensionToLanguage"]) == {".sv", ".svh", ".v", ".vh", ".vl"}
    assert "scripts" in json.loads((REPO_ROOT / "package.json").read_text())["files"]


def test_launcher_finds_a_local_install_that_is_not_on_path(host):
    assert host().returncode == 0
    env = {"HOME": str(host.home), "PATH": SYSTEM_PATH}
    result = subprocess.run([str(LAUNCHER), "--flag"], env=env, capture_output=True, text=True)
    assert result.stdout == "slang-server version 9.9.9 --flag\n"


def test_launcher_names_the_fix_when_the_server_is_missing(tmp_path):
    if any(os.access(f"{folder}/slang-server", os.X_OK) for folder in ("/usr/bin", "/bin", "/usr/local/bin")):
        pytest.skip("slang-server is installed system-wide")
    result = subprocess.run([str(LAUNCHER)], env={"HOME": str(tmp_path), "PATH": SYSTEM_PATH},
                            capture_output=True, text=True)
    assert result.returncode == 127 and result.stdout == ""  # stdout carries the LSP protocol
    assert "install-slang-server.sh" in result.stderr


def test_macos_setup_installs_slang_server():
    commands = (REPO_ROOT / "skills/rat-setup/references/install-commands.md").read_text()
    macos = commands.split("## macOS (Homebrew)", 1)[1].split("\n## ", 1)[0]
    assert 'bash "$SLANG_SERVER_INSTALLER" install' in macos
    assert "SLANG_SERVER_INSTALLER=" in macos
