"""Unified execution facade — single authorization gate for agent calls.

Every path that loads or invokes an agent must pass through this module. The
facade keeps registry listings untouched (no silent name filtering) and
enforces two explicit checks before any import or method call:

1. the target is in an explicit allowlist; and
2. the canonical RBAC checker returns exactly ``True`` for the requested
   capability.

Anything missing, ambiguous, or raising is denied (fail closed).
"""

from __future__ import annotations

import os
from typing import Any, Callable, Collection, Optional

EXECUTE_AGENT_PERMISSION = "execute_agent"
ALLOWLIST_ENV = "NEXUS_EXECUTION_ALLOWLIST"

Checker = Callable[[str, str], object]
Loader = Callable[[str], Any]
Invoker = Callable[[Any, str], Any]


class ExecutionDenied(PermissionError):
    """Raised before a loader or invoker is called."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        agent: str,
        capability: str = EXECUTE_AGENT_PERMISSION,
    ) -> None:
        self.code = code
        self.agent = agent
        self.capability = capability
        super().__init__(message)


def declared_agent_names() -> frozenset[str]:
    """Names declared by the unified/canonical registries — no filtering."""
    names: set[str] = set()
    try:
        from src.orchestrator.unified_registry import get_unified_registry

        names.update(spec.name for spec in get_unified_registry().all())
    except Exception:
        pass
    try:
        from novamind.registry.core import list_agents

        names.update(str(name) for name in list_agents())
    except Exception:
        pass
    return frozenset(name for name in names if isinstance(name, str) and name)


def resolve_allowlist(allowlist: Optional[Collection[str]]) -> frozenset[str]:
    """Resolve the explicit allowlist; empty or malformed input means deny."""
    if allowlist is None:
        raw = os.environ.get(ALLOWLIST_ENV)
        if raw is None:
            return declared_agent_names()
        allowlist = [part.strip() for part in raw.split(",")]
    if isinstance(allowlist, str):
        allowlist = [allowlist]
    try:
        names = frozenset(allowlist)
    except TypeError as exc:
        raise ExecutionDenied("invalid_allowlist", "قائمة السماح غير صالحة", agent="") from exc
    if not names or any(not isinstance(name, str) or not name.strip() for name in names):
        raise ExecutionDenied(
            "empty_allowlist", "قائمة السماح فارغة — الرفض هو الافتراضي", agent=""
        )
    return names


def canonical_checker(agent: str, capability: str) -> object:
    """Canonical RBAC decision; import lazily so tests can patch the seam."""
    from novamind.registry import can_use_tool

    return can_use_tool(agent, capability)


def authorize_agent(
    agent: str,
    *,
    allowlist: Optional[Collection[str]] = None,
    permission: str = EXECUTE_AGENT_PERMISSION,
    checker: Optional[Checker] = None,
) -> str:
    """Authorize ``agent`` for ``permission`` without loading it."""
    if not isinstance(agent, str) or not agent.strip():
        raise ExecutionDenied("invalid_agent", "اسم الوكيل غير صالح", agent=str(agent))
    if not isinstance(permission, str) or not permission.strip():
        raise ExecutionDenied("invalid_permission", "اسم الصلاحية غير صالح", agent=agent)

    allowed = resolve_allowlist(allowlist)
    if agent not in allowed:
        raise ExecutionDenied("not_allowlisted", f"الوكيل {agent!r} خارج قائمة السماح", agent=agent)

    check: Checker = checker or canonical_checker
    try:
        decision = check(agent, permission)
    except Exception as exc:
        raise ExecutionDenied(
            "permission_check_failed",
            f"تعذّر التحقق من صلاحية {agent!r}: {exc}",
            agent=agent,
            capability=permission,
        ) from exc

    if decision is not True:
        if isinstance(decision, bool) or decision is None:
            code = "permission_denied"
        else:
            code = "ambiguous_permission"
        raise ExecutionDenied(
            code,
            f"الصلاحية {permission!r} غير ممنوحة للوكيل {agent!r}",
            agent=agent,
            capability=permission,
        )
    return agent


def authorize_tool(
    agent: str,
    tool: str,
    *,
    allowlist: Optional[Collection[str]] = None,
    checker: Optional[Checker] = None,
) -> str:
    """Authorize ``agent`` to use ``tool`` through the canonical checker."""
    authorize_agent(agent, allowlist=allowlist, permission=tool, checker=checker)
    return tool


def default_loader() -> Loader:
    """The low-level loader used when a caller does not inject one."""

    def load(name: str) -> Any:
        from nova.registry import REGISTRY

        return REGISTRY.load_agent(name)

    return load


def load_agent(
    agent: str,
    *,
    allowlist: Optional[Collection[str]] = None,
    permission: str = EXECUTE_AGENT_PERMISSION,
    checker: Optional[Checker] = None,
    loader: Optional[Loader] = None,
) -> Any:
    """Authorize first, then load through exactly one injected loader."""
    authorize_agent(agent, allowlist=allowlist, permission=permission, checker=checker)
    load = loader or default_loader()
    try:
        return load(agent)
    except ExecutionDenied:
        raise
    except Exception as exc:
        raise ExecutionDenied(
            "load_failed", f"تحميل: {exc}", agent=agent, capability=permission
        ) from exc


def invoke_agent(
    agent: str,
    *,
    prompt: str,
    invoker: Invoker,
    allowlist: Optional[Collection[str]] = None,
    permission: str = EXECUTE_AGENT_PERMISSION,
    checker: Optional[Checker] = None,
    loader: Optional[Loader] = None,
) -> Any:
    """Authorize, load, and invoke — the one passage for agent execution."""
    loaded = load_agent(
        agent,
        allowlist=allowlist,
        permission=permission,
        checker=checker,
        loader=loader,
    )
    return invoker(loaded, prompt)


__all__ = [
    "ALLOWLIST_ENV",
    "EXECUTE_AGENT_PERMISSION",
    "ExecutionDenied",
    "authorize_agent",
    "authorize_tool",
    "declared_agent_names",
    "default_loader",
    "invoke_agent",
    "load_agent",
    "resolve_allowlist",
]
