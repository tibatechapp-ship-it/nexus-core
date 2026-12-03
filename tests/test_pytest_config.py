"""P1-2 guards: one pytest config source and coherent coverage floors.

No behavior change under test — these tests only reject configuration drift
between pyproject.toml, the CI workflow and the P1-1 novamind subset.
"""

from __future__ import annotations

import re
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


def _requirement_name(specification: str) -> str:
    match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", specification.strip())
    assert match is not None, f"invalid requirement: {specification!r}"
    return re.sub(r"[-_.]+", "-", match.group()).lower()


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


def test_dev_extra_covers_make_check_tooling_and_minimum_python_target() -> None:
    config = _pyproject()
    dev_dependencies = {
        _requirement_name(dependency)
        for dependency in config["project"]["optional-dependencies"]["dev"]
    }
    assert {"mypy", "ruff", "pytest", "pytest-cov"} <= dev_dependencies
    requirements = {
        _requirement_name(line)
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    expected_manifest = {
        _requirement_name(dependency)
        for extra in ("dev", "voice", "tui")
        for dependency in config["project"]["optional-dependencies"][extra]
    }
    assert requirements == expected_manifest
    optional_runtime_extras = {
        "certification",
        "observability",
        "embeddings",
    }
    audit_requirements = {
        _requirement_name(line)
        for line in (ROOT / "requirements-extras.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    expected_audit_requirements = {
        _requirement_name(dependency)
        for extra in optional_runtime_extras
        for dependency in config["project"]["optional-dependencies"][extra]
    }
    assert audit_requirements == expected_audit_requirements
    minimum_python = config["project"]["requires-python"].removeprefix(">=")
    assert config["tool"]["mypy"]["python_version"] == minimum_python
    assert config["tool"]["mypy"]["platform"] == "linux"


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
