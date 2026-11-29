"""P1-3 — unified bounded timeouts and limits."""

from __future__ import annotations

import importlib
import inspect
import os
from typing import Any

import pytest

from src.agent_loop.loop import AgentLoop
from src.agent_loop.tools import build_default_registry
from src.core import execution_limits
from src.core.execution_limits import PROBE_TIMEOUT_S, load_limits
from src.fleet import probe
from src.orchestrator import supervisor as supervisor_mod
from src.orchestrator.smart_router import RouteDecision
from src.orchestrator.supervisor import Supervisor

ENV_KEYS = (
    "NEXUS_LLM_TIMEOUT",
    "NEXUS_LLM_RETRIES",
    "NEXUS_AGENT_CALL_TIMEOUT",
    "NEXUS_AGENT_MAX_WORKERS",
    "NEXUS_AGENT_MAX_ITERATIONS",
)


@pytest.fixture(autouse=True)
def _clean_limits_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_defaults_are_bounded_and_probe_is_pinned() -> None:
    limits = load_limits()
    assert limits.llm_timeout_s == 60.0
    assert limits.llm_retries == 2
    assert limits.agent_call_timeout_s == 60.0
    assert limits.agent_max_workers == 4
    assert limits.agent_max_iterations == 8
    assert limits.probe_timeout_s == PROBE_TIMEOUT_S == 10.0


def test_env_overrides_are_read_from_shared_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXUS_LLM_TIMEOUT", "90")
    monkeypatch.setenv("NEXUS_LLM_RETRIES", "3")
    monkeypatch.setenv("NEXUS_AGENT_CALL_TIMEOUT", "45")
    monkeypatch.setenv("NEXUS_AGENT_MAX_WORKERS", "6")
    monkeypatch.setenv("NEXUS_AGENT_MAX_ITERATIONS", "12")

    limits = load_limits()
    assert limits.llm_timeout_s == 90.0
    assert limits.llm_retries == 3
    assert limits.agent_call_timeout_s == 45.0
    assert limits.agent_max_workers == 6
    assert limits.agent_max_iterations == 12


def test_bad_and_extreme_env_values_are_clamped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXUS_LLM_TIMEOUT", "not-a-number")
    monkeypatch.setenv("NEXUS_LLM_RETRIES", "-9")
    monkeypatch.setenv("NEXUS_AGENT_CALL_TIMEOUT", "99999")
    monkeypatch.setenv("NEXUS_AGENT_MAX_WORKERS", "500")
    monkeypatch.setenv("NEXUS_AGENT_MAX_ITERATIONS", "0")

    limits = load_limits()
    assert limits.llm_timeout_s == 60.0
    assert limits.llm_retries == 0
    assert limits.agent_call_timeout_s == 300.0
    assert limits.agent_max_workers == 16
    assert limits.agent_max_iterations == 1


def test_invalid_integer_env_value_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXUS_AGENT_MAX_WORKERS", "many")
    assert load_limits().agent_max_workers == 4


def test_llm_router_uses_shared_limits_on_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novamind.core import llm_router

    original = {
        key: os.environ.get(key)
        for key in (
            "NEXUS_LLM_TIMEOUT",
            "NEXUS_LLM_RETRIES",
        )
    }
    try:
        monkeypatch.setenv("NEXUS_LLM_TIMEOUT", "90.0")
        monkeypatch.setenv("NEXUS_LLM_RETRIES", "3")
        reloaded = importlib.reload(llm_router)
        assert reloaded.DEFAULT_TIMEOUT == 90.0
        assert reloaded.DEFAULT_RETRIES == 3
    finally:
        for key, value in original.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        importlib.reload(llm_router)


def test_agent_loop_default_follows_shared_iteration_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXUS_AGENT_MAX_ITERATIONS", "6")
    registry = build_default_registry()

    default_loop = AgentLoop(llm=object(), registry=registry, verbose=False)
    explicit_loop = AgentLoop(llm=object(), registry=registry, max_iterations=3, verbose=False)
    assert default_loop.max_iterations == 6
    assert explicit_loop.max_iterations == 3


def test_supervisor_parallel_limits_use_shared_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXUS_AGENT_CALL_TIMEOUT", "12")
    monkeypatch.setenv("NEXUS_AGENT_MAX_WORKERS", "3")
    assert Supervisor(use_rag=False, verbose=False)._parallel_limits() == (3, 12.0)


class _FakeFuture:
    def __init__(self, value: dict[str, Any] | None = None) -> None:
        self._value = value or {}
        self.cancelled = False

    def result(self, timeout: float | None = None) -> dict[str, Any]:
        return self._value

    def cancel(self) -> bool:
        self.cancelled = True
        return True


class _PendingFuture(_FakeFuture):
    def result(self, timeout: float | None = None) -> dict[str, Any]:
        raise AssertionError("pending future must not be awaited")


class _FakeExecutor:
    instances: list[_FakeExecutor] = []

    def __init__(self, max_workers: int) -> None:
        self.max_workers = max_workers
        self.shutdown_kwargs: tuple[bool, bool] | None = None
        _FakeExecutor.instances.append(self)

    def submit(self, fn: Any, *args: Any) -> _FakeFuture:
        agent_name = args[0]
        if agent_name == "slow":
            return _PendingFuture()
        return _FakeFuture(fn(*args))

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        self.shutdown_kwargs = (wait, cancel_futures)


def test_supervisor_parallel_wait_is_bounded_and_does_not_block_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXUS_AGENT_CALL_TIMEOUT", "7")
    monkeypatch.setenv("NEXUS_AGENT_MAX_WORKERS", "2")
    _FakeExecutor.instances.clear()

    seen_timeouts: list[float | None] = []

    def fake_wait(futures: Any, timeout: float | None = None) -> tuple[set, set]:
        seen_timeouts.append(timeout)
        done = {f for f in futures if not isinstance(f, _PendingFuture)}
        pending = {f for f in futures if isinstance(f, _PendingFuture)}
        return done, pending

    monkeypatch.setattr(supervisor_mod.concurrent.futures, "wait", fake_wait)
    monkeypatch.setattr(supervisor_mod.concurrent.futures, "ThreadPoolExecutor", _FakeExecutor)

    sup = Supervisor(use_rag=False, verbose=False)
    monkeypatch.setattr(
        sup.router,
        "decide",
        lambda _: RouteDecision(
            strategy="parallel",
            complexity="complex",
            category="code_generation",
            agents=["quick", "slow"],
            reason="",
        ),
    )
    monkeypatch.setattr(sup, "_run_single", lambda a, p: {"ok": True, "agent": a, "result": "r"})

    out = sup.execute("task")
    assert out["ok"] is True
    assert seen_timeouts == [7.0]
    executor = _FakeExecutor.instances[-1]
    assert executor.max_workers == 2
    assert executor.shutdown_kwargs == (False, True)
    assert any(r["agent"] == "slow" and "المهلة" in r["error"] for r in out["results"])


def test_probe_timer_is_pinned_and_disarmed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        probe.signal, "signal", lambda signum, handler: calls.append(("signal", signum))
    )
    monkeypatch.setattr(
        probe.signal,
        "setitimer",
        lambda which, delay: calls.append(("timer", delay)),
    )

    probe._arm()
    probe._disarm()

    assert calls[0][0] == "signal"
    assert calls[1] == ("timer", PROBE_TIMEOUT_S)
    assert calls[-1] == ("timer", 0.0)
    assert execution_limits.PROBE_TIMEOUT_S == PROBE_TIMEOUT_S == 10.0


def test_probe_source_has_no_network_imports() -> None:
    source = inspect.getsource(probe)
    for module in ("urllib", "requests", "httpx", "socket"):
        assert f"import {module}" not in source
        assert f"from {module}" not in source
