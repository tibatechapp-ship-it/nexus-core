"""Regression tests for the P0-2 unified execution facade and RBAC gate."""

from __future__ import annotations

from typing import Any

import pytest

from src.orchestrator import execution_facade as facade
from src.orchestrator.execution_facade import (
    EXECUTE_AGENT_PERMISSION,
    ExecutionDenied,
    authorize_agent,
    authorize_tool,
    invoke_agent,
    load_agent,
)
from src.orchestrator.supervisor import Supervisor
from src.orchestrator.unified_registry import execution_allowlist


class _Agent:
    def run(self, prompt: str) -> str:
        return f"echo:{prompt}"


class _Registry:
    def __init__(self, agent: Any = None, error: Exception | None = None) -> None:
        self.agent = agent
        self.error = error

    def load_agent(self, name: str) -> Any:
        if self.error:
            raise self.error
        return self.agent


@pytest.fixture
def no_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.orchestrator.agent_cache.get", lambda a, p: None)
    monkeypatch.setattr("src.orchestrator.agent_cache.set", lambda a, p, r: None)


def test_declared_agent_has_canonical_execute_permission() -> None:
    assert authorize_agent("coder", allowlist={"coder"}) == "coder"


def test_unknown_agent_is_denied_before_load() -> None:
    with pytest.raises(ExecutionDenied) as exc:
        authorize_agent("not-a-declared-agent", allowlist={"not-a-declared-agent"})
    assert exc.value.code == "permission_denied"


def test_out_of_allowlist_is_denied_even_with_permission() -> None:
    with pytest.raises(ExecutionDenied) as exc:
        authorize_agent("coder", allowlist={"tester"}, checker=lambda a, p: True)
    assert exc.value.code == "not_allowlisted"


def test_empty_allowlist_is_deny() -> None:
    with pytest.raises(ExecutionDenied) as exc:
        authorize_agent("coder", allowlist=[], checker=lambda a, p: True)
    assert exc.value.code == "empty_allowlist"


def test_non_boolean_checker_result_is_ambiguous() -> None:
    with pytest.raises(ExecutionDenied) as exc:
        authorize_agent("coder", allowlist={"coder"}, checker=lambda a, p: 1)
    assert exc.value.code == "ambiguous_permission"


def test_checker_failure_is_fail_closed() -> None:
    def broken(name: str, capability: str) -> bool:
        raise RuntimeError("policy unavailable")

    with pytest.raises(ExecutionDenied) as exc:
        authorize_agent("coder", allowlist={"coder"}, checker=broken)
    assert exc.value.code == "permission_check_failed"


def test_tool_authorization_uses_specific_capability() -> None:
    assert authorize_tool("coder", "run_tests", allowlist={"coder"}) == "run_tests"
    with pytest.raises(ExecutionDenied) as exc:
        authorize_tool("coder", "block_merge", allowlist={"coder"})
    assert exc.value.code == "permission_denied"


def test_load_and_invoke_happen_only_after_authorization() -> None:
    loaded: list[str] = []

    def loader(name: str) -> _Agent:
        loaded.append(f"load:{name}")
        return _Agent()

    def invoker(agent: _Agent, prompt: str) -> str:
        loaded.append(f"call:{prompt}")
        return agent.run(prompt)

    result = invoke_agent(
        "coder",
        prompt="hi",
        invoker=invoker,
        loader=loader,
        allowlist={"coder"},
        checker=lambda a, p: True,
    )
    assert result == "echo:hi"
    assert loaded == ["load:coder", "call:hi"]


def test_denied_agent_is_never_loaded() -> None:
    calls: list[str] = []

    def loader(name: str) -> _Agent:
        calls.append(name)
        return _Agent()

    with pytest.raises(ExecutionDenied):
        load_agent(
            "unknown",
            loader=loader,
            allowlist={"unknown"},
            checker=lambda a, p: False,
        )
    assert calls == []


def test_load_failure_is_wrapped() -> None:
    def loader(name: str) -> Any:
        raise KeyError(name)

    with pytest.raises(ExecutionDenied) as exc:
        load_agent(
            "coder",
            loader=loader,
            allowlist={"coder"},
            checker=lambda a, p: True,
        )
    assert exc.value.code == "load_failed"


def test_supervisor_runs_declared_agent_through_facade(no_cache: None) -> None:
    sup = Supervisor(use_rag=False, verbose=False, allowlist={"coder"})
    sup._registry = _Registry(_Agent())
    out = sup._run_single("coder", "hi")
    assert out["ok"] is True
    assert out["result"] == "echo:hi"


def test_supervisor_refuses_out_of_allowlist(no_cache: None) -> None:
    sup = Supervisor(use_rag=False, verbose=False, allowlist={"coder"})
    sup._registry = _Registry(_Agent())
    out = sup._run_single("unknown", "hi")
    assert out["ok"] is False
    assert "قائمة السماح" in out["error"]


def test_unified_registry_allowlist_keeps_declared_names() -> None:
    allowed = execution_allowlist()
    assert "coder" in allowed
    assert len(allowed) > 0
    with pytest.raises(ExecutionDenied):
        authorize_agent("not-declared", allowlist=allowed)


def test_env_allowlist_overrides_declared_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(facade.ALLOWLIST_ENV, "only-this")
    assert facade.resolve_allowlist(None) == frozenset({"only-this"})


def test_empty_env_allowlist_denies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(facade.ALLOWLIST_ENV, "")
    with pytest.raises(ExecutionDenied):
        facade.resolve_allowlist(None)


def test_execute_permission_is_canonical_constant() -> None:
    from novamind.security.permissions import ALL_PERMISSIONS

    assert EXECUTE_AGENT_PERMISSION == "execute_agent"
    assert EXECUTE_AGENT_PERMISSION in ALL_PERMISSIONS
