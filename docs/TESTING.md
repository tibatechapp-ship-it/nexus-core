# Testing

The repository has two test lanes:

- The framework and workbench suite is the required gate. It runs with coverage
  and must remain at or above 95%.
- `tests/novamind/` is an optional-dependency lane. CI reports its results
  separately and non-blockingly; it is not part of the framework coverage gate.

The project supports Python 3.11 and newer. The test and isolation tooling is
designed for Linux/Termux (the runtime uses POSIX resource and process APIs).
CI tests Python 3.11, 3.12, and 3.13.

## Local setup

From the repository root:

```bash
python -m pip install -e ".[dev,tui]"
```

The `dev` extra installs pytest, coverage, snapshot and benchmark tools, Ruff,
and mypy. The `tui` extra supplies Textual for TUI tests.

## Required checks

Run the complete local gate with:

```bash
make check
```

Individual checks are:

```bash
ruff check .
mypy src
python scripts/check_annotations.py
python scripts/check_version_sync.py
NEXUS_ALLOW_OPEN=1 NOVAMIND_HOME="$PWD" TZ=UTC \
  python -m pytest --cov --cov-fail-under=95 --ignore=tests/novamind -q
```

The environment variables match CI's explicit opt-in for local API tests and
keep test data inside the checkout. `make check` also runs the repository's
version synchronization step before checking version consistency.

## CI coverage

`.github/workflows/ci.yml` runs syntax compilation, Ruff, mypy, annotation
checks, secret scanning, and Bandit. `.github/workflows/test.yml` runs the
framework coverage gate on Python 3.11–3.13, verifies committed report
freshness, and publishes the coverage badge. The NovaMind test reports remain
non-blocking by design.

For a focused test, pass its file or directory to pytest, for example:

```bash
python -m pytest tests/test_pytest_config.py -q
python -m pytest tests/adversarial/ -q
```

Do not run tests against live LLM providers or external services. Use the
existing fakes and fixtures; keep new tests deterministic and isolated.
