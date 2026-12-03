# Contributing

Thanks for contributing to [nexus-core](https://github.com/tibatechapp-ship-it/nexus-core).
The repository combines a stdlib-first agent framework with optional UI,
workbench, and NovaMind layers.

## Development setup

Use Python 3.11 or newer. From the repository root, install the development
and TUI extras:

```bash
python -m pip install -e ".[dev,tui]"
```

The core runtime is stdlib-only; optional features are declared in
`pyproject.toml`. Development and isolation checks are designed for Linux and
Termux, where the POSIX resource and process APIs used by the sandbox are
available.

## Before submitting changes

Run the required checks:

```bash
make check
```

This runs Ruff, mypy, annotation and version checks, and the framework test
suite with the 95% coverage floor. For targeted changes, run the relevant test
file first; see [`docs/TESTING.md`](docs/TESTING.md) for the exact commands and
CI scopes.

Add focused tests for behavior you change. Keep tests deterministic: do not
call live providers or external services, and use the repository's fixtures
and fakes.

## Code and security

- Keep all functions and methods type-annotated.
- Follow the configured Ruff rules and the 100-character line limit.
- Do not commit credentials, tokens, or runtime data.
- Preserve the separation between the framework gate and the optional
  NovaMind reporting lane; do not make that lane a blocking gate without an
  explicit project decision.

## Reporting issues

File bugs and feature requests in the
[nexus-core issue tracker](https://github.com/tibatechapp-ship-it/nexus-core/issues).
Include the exact command, expected behavior, actual output, and Python version.
