"""Legacy hive LLM wrapper — test-only mock shim.

Production code must use ``novamind.factory.llm_wrapper`` (fail-closed).
This module remains only for historical ``hive.factory`` imports and local tests.
No global router is ever loaded from here.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any, Awaitable, Callable

from novamind.adapters.router_adapter import wrap_router as _wrap_router

logger = logging.getLogger(__name__)


def _normalize_prompt(prompt: Any) -> str:
    """Converts various prompt formats into a single string."""
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, dict):
        parts = []
        if prompt.get("system"):
            parts.append(f"[system] {prompt['system']}")
        if prompt.get("user"):
            parts.append(str(prompt["user"]))
        if parts:
            return "\n".join(parts)
        for value in prompt.values():
            if isinstance(value, str):
                return value
        return str(prompt)
    return str(prompt)


def _extract_provider(response: Any) -> str:
    """Extracts provider name from response dict/object safely."""
    if response is None:
        return ""
    if isinstance(response, dict):
        for key in ("provider", "provider_name", "source"):
            value = response.get(key)
            if value and isinstance(value, str):
                return value
        for nested_key in ("metadata", "raw_response", "data"):
            nested = response.get(nested_key)
            if isinstance(nested, dict):
                for key in ("provider", "provider_name", "source"):
                    value = nested.get(key)
                    if value and isinstance(value, str):
                        return value
    elif hasattr(response, "__dict__"):
        for attr in ("provider", "provider_name", "source"):
            if hasattr(response, attr):
                value = getattr(response, attr)
                if value and isinstance(value, str):
                    return value
    return ""


def make_llm_call(
    *,
    router: Any = None,
    model: str = "default",
    timeout: float | None = None,
    max_retries: int = 0,
    fallback_to_mock: bool = False,
    **kwargs: Any,
) -> Callable[[Any], Awaitable[dict[str, Any]]]:
    """Build an async callable for injected test routers only.

    Omitting ``router`` or passing ``router=None`` returns a deterministic local
    mock. A router may be injected explicitly for tests; it is never loaded from
    global state. Production callers must use the canonical fail-closed wrapper.
    """

    async def call_fn(prompt: Any) -> dict[str, Any]:
        normalized_prompt = _normalize_prompt(prompt)

        if router is not None:
            try:
                response = _wrap_router(router).generate(
                    normalized_prompt,
                    model=model,
                    timeout=timeout,
                    **kwargs,
                )
                if inspect.iscoroutine(response):
                    response = await response

                if isinstance(response, dict) and response.get("ok") is False:
                    raise RuntimeError(str(response.get("error") or "router failed"))

                text = response.get("text", "") if isinstance(response, dict) else str(response)
                if not text and not fallback_to_mock:
                    raise RuntimeError("empty response from router (fail-closed)")

                return {
                    "text": text,
                    "model": model,
                    "provider": _extract_provider(response) or "mock-provider",
                    "raw": response,
                }
            except TypeError as exc:
                logger.warning("Router signature mismatch: %s", exc)
                if not fallback_to_mock:
                    raise
            except Exception as exc:
                logger.error("Router call failed: %s", exc)
                if not fallback_to_mock:
                    raise

        return {
            "text": f"[MOCK] Response to: {normalized_prompt[:50]}...",
            "model": model,
            "provider": "mock-provider",
            "raw": {},
        }

    return call_fn
