"""Unified, bounded execution limits (P1-3).

One reference for timeouts and step/attempt limits used by AgentLoop,
Supervisor, LLMRouter and Fleet Probe. Environment overrides are clamped so a
typo cannot turn a bounded call into a hang. Fleet Probe stays pinned at 10s.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

__all__ = [
    "ExecutionLimits",
    "load_limits",
    "PROBE_TIMEOUT_S",
]


#: The offline probe is deliberately fixed; it does not consult the environment.
PROBE_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class ExecutionLimits:
    """Bounded budgets resolved from the environment at call time."""

    llm_timeout_s: float
    llm_retries: int
    agent_call_timeout_s: float
    agent_max_workers: int
    agent_max_iterations: int
    probe_timeout_s: float = PROBE_TIMEOUT_S


def _bounded_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def load_limits() -> ExecutionLimits:
    """Read and clamp every supported environment override."""

    return ExecutionLimits(
        llm_timeout_s=_bounded_float("NEXUS_LLM_TIMEOUT", 60.0, 5.0, 300.0),
        llm_retries=_bounded_int("NEXUS_LLM_RETRIES", 2, 0, 5),
        agent_call_timeout_s=_bounded_float("NEXUS_AGENT_CALL_TIMEOUT", 60.0, 5.0, 300.0),
        agent_max_workers=_bounded_int("NEXUS_AGENT_MAX_WORKERS", 4, 1, 16),
        agent_max_iterations=_bounded_int("NEXUS_AGENT_MAX_ITERATIONS", 8, 1, 32),
    )
