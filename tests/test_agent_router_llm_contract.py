"""AgentRouter must consume the canonical router contract without awaiting sync code."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from novamind.core import llm_router as llm_router_module
from novamind.interface import agent_router
from orchestrator import llm_adapter


class _FakeRouter:
    pass


async def _no_agent(text: str, context: dict[str, Any]) -> dict[str, Any]:
    return {"success": False, "error": "no agent"}


def test_route_message_uses_canonical_router_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_invoke(router: Any, prompt: str, **kwargs: Any) -> dict[str, Any]:
        seen.update(prompt=prompt, **kwargs)
        return {"ok": True, "text": "رد صالح", "provider": "contract", "error": ""}

    monkeypatch.setattr(agent_router, "_try_agents", _no_agent)
    monkeypatch.setattr(llm_router_module, "LLMRouter", _FakeRouter, raising=False)
    monkeypatch.setattr(llm_adapter, "invoke_router_text", fake_invoke, raising=False)

    result = asyncio.run(agent_router.route_message("سؤال"))

    assert result["source"] == "llm"
    assert result["text"] == "رد صالح"
    assert result["meta"]["provider"] == "contract"
    assert seen["prompt"] == "سؤال" and seen["role"] == "fast"


def test_route_message_fails_closed_when_router_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failed_invoke(router: Any, prompt: str, **kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "text": "", "provider": "", "error": "provider exploded"}

    monkeypatch.setattr(agent_router, "_try_agents", _no_agent)
    monkeypatch.setattr(llm_router_module, "LLMRouter", _FakeRouter, raising=False)
    monkeypatch.setattr(llm_adapter, "invoke_router_text", failed_invoke, raising=False)

    result = asyncio.run(agent_router.route_message("سؤال"))
    assert result["source"] == "fallback"
