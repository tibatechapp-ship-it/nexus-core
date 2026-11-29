"""P1-2 guards: one pytest config source and coherent coverage floors.

No behavior change under test — these tests only reject configuration drift
between pyproject.toml, the CI workflow and the P1-1 novamind subset.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
CI_WORKFLOW = ROOT / ".github/workflows/test.yml"
COVERAGE_SCRIPT = ROOT / "scripts/novamind_coverage.py"


def _pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


def test_pytest_ini_is_not_a_second_config_source() -> None:
    assert not (ROOT / "pytest.ini").exists(), (
        "pytest.ini shadows [tool.pytest.ini_options]; keep pyproject.toml as the single source"
    )


def test_pyproject_carries_strict_options_and_registered_markers() -> None:
    options = _pyproject()["tool"]["pytest"]["ini_options"]
    addopts = options["addopts"]
    assert "--strict-markers" in addopts
    assert "--strict-config" in addopts
    assert options["pythonpath"] == [".", "src"]
    names = {entry.split(":", 1)[0] for entry in options["markers"]}
    assert {"adversarial", "slow", "integration", "unit"} <= names


def test_coverage_floor_is_single_canonical_95() -> None:
    floor = _pyproject()["tool"]["coverage"]["report"]["fail_under"]
    assert floor == 95, "the framework gate is 95; do not weaken it"
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "--cov-fail-under=95" in ci_text
    project_text = PYPROJECT.read_text(encoding="utf-8")
    for stale in (
        "fail_under = 98",
        "fail_under = 99",
        "--cov-fail-under=98",
        "--cov-fail-under=99",
    ):
        assert stale not in ci_text
        assert stale not in project_text


def test_novamind_coverage_config_comes_from_p1_1_subset() -> None:
    subset = _pyproject()["tool"]["nexus"]["novamind_quality_gate"]["files"]
    result = subprocess.run(
        [sys.executable, str(COVERAGE_SCRIPT), "--config"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    emitted = result.stdout
    modules = [item.removeprefix("src/").removesuffix(".py").replace("/", ".") for item in subset]
    for module in modules:
        assert module in emitted
    source_lines = emitted.split("source =\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert [line.strip() for line in source_lines] == modules
    assert "novamind.main" not in emitted


def test_novamind_coverage_check_validates_subset() -> None:
    result = subprocess.run(
        [sys.executable, str(COVERAGE_SCRIPT), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "P1-1 novamind subset OK" in result.stdout
