# Development plan

This file is a short entry point, not a second roadmap. The active release and
product plan is [`docs/V2_ROADMAP.md`](docs/V2_ROADMAP.md); current runtime
ownership and remaining NovaMind migration work are tracked in
[`docs/NEXUS_NOVAMIND_UNIFICATION.md`](docs/NEXUS_NOVAMIND_UNIFICATION.md).
The package version is maintained only in `pyproject.toml`.

## Development requirements

- Preserve the stdlib-only framework runtime; integrations remain optional
  extras.
- Keep the required framework test gate at 95% coverage and retain the
  explicitly non-blocking status of the NovaMind report lane.
- Keep sandbox and approval paths fail-closed. Do not weaken isolation,
  permissions, or human approval to make a test pass.
- Never commit credentials or runtime data, and do not rewrite or delete
  historical files without preserving their history.

## Local checks

Install development tooling with `python -m pip install -e ".[dev,tui]"`, then
run `make check`. See [`docs/TESTING.md`](docs/TESTING.md) for individual gates
and platform requirements.
