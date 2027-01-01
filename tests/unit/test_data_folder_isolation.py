"""Tests and evaluations never write into the developer's real plugin data folder."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

NAMES = ("RAT_DATA_DIR", "CLAUDE_PLUGIN_DATA")


def test_fixtures_of_every_scope_miss_the_real_folder(tmp_path):
    """A session- or module-scoped fixture runs before the per-test environment exists."""
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "test_scopes.py").write_text(f"""
import os, sys
import pytest
sys.path.insert(0, {str(REPO_ROOT / "scripts")!r})
from verify_evidence import runtime_state_root

@pytest.fixture(scope="session")
def session_state(tmp_path_factory):
    return runtime_state_root(tmp_path_factory.mktemp("session"))

@pytest.fixture(scope="module")
def module_state(tmp_path_factory):
    return runtime_state_root(tmp_path_factory.mktemp("module"))

COLLECTED = [os.environ.get(name) for name in {NAMES!r}]

def test_scopes(session_state, module_state):
    for state in (session_state, module_state, *COLLECTED, *(os.environ[name] for name in {NAMES!r})):
        assert not str(state).startswith({str(real)!r}), state
""")
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "tests.conftest", "-p", "no:cacheprovider",
                             "--rootdir", str(tmp_path), str(tmp_path / "test_scopes.py")],
                            cwd=REPO_ROOT, env={**os.environ, **dict.fromkeys(NAMES, str(real))},
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_template_evaluation_keeps_its_records_in_the_work_folder(tmp_path, monkeypatch):
    """The script reads each record from <workdir>/<kind>/.rat, which only holds without a data folder."""
    path = REPO_ROOT / "evals/runtime/check_verilator_templates.py"
    spec = importlib.util.spec_from_file_location(path.stem, path)
    evaluation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(evaluation)
    seen = {}

    def first_run(command, env, **_):
        seen.update(env)
        raise InterruptedError

    monkeypatch.setattr(evaluation.subprocess, "run", first_run)
    with pytest.raises(InterruptedError):
        evaluation.check(tmp_path, Path("/opt/invented/verilator"))
    assert seen["RAT_PROJECT_ROOT"] == str(tmp_path / "unit") and not set(NAMES) & set(seen)
