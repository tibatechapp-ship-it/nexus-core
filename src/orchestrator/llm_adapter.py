"""LLM adapter — bridge a project router to the jury gate's contract.

``src/orchestrator/orchestrator.py`` hands ``self.llm`` to
``src.novamind.council.jury.judge``, and ``jury._invoke_member`` calls::

    raw = llm.generate(prompt, json_mode=True, temperature=0.0)

It expects a **raw string** (the JSON blob it then ``re.search`` es).

The project's real router (``novamind.core.llm_router.LLMRouter``) has a
different signature — no ``json_mode`` kwarg — and returns a **dict**
``{"ok", "text", "provider", ...}``. Passing it straight in makes every
HIGH-risk verdict fail closed with a ``TypeError`` (``unexpected keyword
argument 'json_mode'``), so the gate silently rejects every high-risk action.

This adapter is that missing seam: it accepts the jury's call shape, forwards
the prompt to the router, and returns ``res["text"]`` (or ``""`` on failure) —
exactly the string the jury parses. It never raises: a broken/failed router
degrades to an empty string, which the jury already treats as ``parse_error``
(fail-closed), matching the gate's own hardening.

Duck-typed on purpose: any object exposing ``generate(prompt, system=, role=,
temperature=, ...)`` works. ``json_mode`` is accepted and ignored when the
underlying router does not support it. A router that DOES accept ``json_mode``
(e.g. a provider-native client) is honoured with a single retry.
"""

from __future__ import annotations

import inspect
from typing import Any


def invoke_router_text(
    router: Any,
    prompt: str,
    *,
    system: str = "",
    role: str = "fast",
    temperature: float = 0.2,
    max_tokens: int | None = None,
    provider: str | None = None,
    allow_fallback: bool = True,
) -> dict[str, Any]:
    """Call the canonical router synchronously and normalise its reply.

    The project contract is ``LLMRouter.generate(prompt, system=, role=,
    temperature=, max_tokens=, provider=, allow_fallback=) -> dict``. Callers
    must not reach for provider SDKs directly. Fail closed for missing routers,
    failed results, empty text, and unexpected awaitables.
    """
    if router is None or not callable(getattr(router, "generate", None)):
        return {"ok": False, "text": "", "provider": "", "error": "router unavailable"}

    try:
        result = router.generate(
            prompt,
            system=system,
            role=role,
            temperature=temperature,
            max_tokens=max_tokens,
            provider=provider,
            allow_fallback=allow_fallback,
        )
        if inspect.isawaitable(result):
            return {
                "ok": False,
                "text": "",
                "provider": "",
                "error": "router.generate returned an awaitable; use the async bridge",
            }
        if isinstance(result, dict):
            if result.get("ok") is False:
                return {
                    "ok": False,
                    "text": "",
                    "provider": str(result.get("provider") or ""),
                    "error": str(result.get("error") or "router reported failure"),
                }
            text = result.get("text")
            used_provider = result.get("provider")
        else:
            text = result
            used_provider = None
        if text is None:
            text = ""
        if not isinstance(text, str):
            text = str(text)
        if "coroutine object" in text:
            return {
                "ok": False,
                "text": "",
                "provider": "",
                "error": "unresolved coroutine result refused",
            }
        if not text.strip():
            return {
                "ok": False,
                "text": "",
                "provider": str(used_provider or ""),
                "error": "empty router response (fail-closed)",
            }
        return {
            "ok": True,
            "text": text,
            "provider": str(used_provider or ""),
            "error": "",
        }
    except Exception as exc:  # fail closed — never leak provider errors as answers
        return {"ok": False, "text": "", "provider": "", "error": str(exc)}


def _accepts_json_mode(generate: Any) -> bool:
    """Return True only when *generate* explicitly declares ``json_mode``."""
    try:
        params = inspect.signature(generate).parameters
    except (TypeError, ValueError):
        return False
    return "json_mode" in params


class RouterLLMAdapter:
    """Wrap a project router so ``jury.judge(llm=...)`` can consume it."""

    def __init__(self, router: Any, *, role: str = "fast", system: str = "") -> None:
        self.router = router
        self.role = role
        self.system = system
        self._json_mode_supported = bool(
            router is not None and _accepts_json_mode(getattr(router, "generate", None))
        )

    def generate(
        self, prompt: str, *, json_mode: bool = False, temperature: float = 0.2, **kwargs: Any
    ) -> str:
        """Return the router's answer as a raw string (jury contract).

        ``json_mode`` is only forwarded when the router explicitly accepts it,
        so a canonical router is never called with an unsupported kwarg. A
        genuine provider-side ``TypeError`` still falls back once. Errors and
        failed results become ``""`` so the jury fails closed.
        """
        if self.router is None or not callable(getattr(self.router, "generate", None)):
            return ""
        call = dict(kwargs)
        call.setdefault("system", self.system)
        call.setdefault("role", self.role)
        call["temperature"] = temperature
        try:
            if json_mode and self._json_mode_supported:
                try:
                    return _as_text(self.router.generate(prompt, json_mode=True, **call))
                except TypeError:
                    pass  # provider rejected json_mode — retry canonically
            return _as_text(self.router.generate(prompt, **call))
        except Exception:
            return ""


def _as_text(result: Any) -> str:
    """Normalise a router reply (dict or str) to the raw-text contract."""
    if result is None:
        return ""
    if isinstance(result, str):
        text = result
    elif isinstance(result, dict):
        if result.get("ok") is False:
            return ""
        raw_text = result.get("text")
        if raw_text is None:
            raw_text = result.get("content") or result.get("message") or ""
        text = "" if raw_text is None else str(raw_text)
    else:
        text = str(result)
    if "coroutine object" in text:
        return ""
    return text


def adapt_llm(llm: Any, *, role: str = "fast", system: str = "") -> Any:
    """Return ``llm`` unchanged only when its signature matches the jury contract.

    A caller-supplied double that explicitly accepts ``json_mode`` is left
    alone. Everything else is wrapped; no probe call is made, so adapting never
    triggers a real provider request or silently rewards a raising object.
    """
    if llm is None:
        return None
    gen = getattr(llm, "generate", None)
    if not callable(gen) or not _accepts_json_mode(gen):
        return RouterLLMAdapter(llm, role=role, system=system)
    return llm
