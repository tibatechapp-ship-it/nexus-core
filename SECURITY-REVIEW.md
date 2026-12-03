# Security review

**Reviewed:** 2026-12-03
**Scope:** Current worktree diff, sandbox and worktree handling, operations
probe runner, verification flow, mission authorization, dependency manifests,
and CI security gates.
**Method:** Read-only static review. No project scripts, tests, network calls,
or deployment controls were exercised.

## Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟠 HIGH | `src/org/sandbox.py` | 40, 124–132, 145 | Tests from an untrusted repository run as a subprocess without filesystem, user, or network isolation. They can access files readable by the service account and use the network to exfiltrate them. Exploitation requires an authorized operator to run a mission against attacker-controlled repository content. | 8/10 |

## Recommended remediation

Run untrusted tests in a hardened container or VM using a dedicated
unprivileged identity, read-only mounts limited to the worktree, no host
secrets, and network access disabled. Until that is available, do not execute
tests from untrusted repositories. Resource limits and a sanitized environment
alone are not a security boundary for filesystem or network access.

## Review limitations

This finding is based on static review and traced execution flow. Container
runtime configuration and deployment-time controls were not validated.

## Remediation status

The current worktree now defaults `WorkspaceRunner` to fail closed. Host-process
execution requires the explicit `allow_process=True` setting and is documented
as trusted-local-only. Otherwise, execution requires a pinned image digest,
container opt-in, and explicit approval; the rootless container runner disables
network access, drops capabilities, uses a dedicated unprivileged user, and
limits writable mounts to the worktree.

Focused validation: 80 isolation, verification, and container tests passed;
one resource-limit test was skipped because Windows does not provide
`RLIMIT_AS`. Container safety controls were covered with mocked Docker
responses; a live rootless Docker runtime was not available for end-to-end
validation. Explicit host-process mode remains unsafe for untrusted repositories.
