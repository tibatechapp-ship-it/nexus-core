# P2 debt triage — legacy wrapper and low-risk cleanup

Date: 2026-11-28. Scope: low-priority/technical-debt items only. No merge, no tag; `v1.71.0` remains the latest tag.

## Scope and exclusions

- Reviewed `src/novamind/core/hive/factory/llm_wrapper.py` and every import/caller found in the checkout.
- Scanned `TODO`, `FIXME`, `XXX`, `HACK`, and `except Exception` in `src/**/*.py`.
- Excluded detector/category rules (`src/security/*`, `src/novamind/core/analysis/error_detector.py`, `src/coder/detector.py`, `src/novamind/core/safety/code_safety.py`, `src/novamind/agents/multilang_analyzer.py`, `src/novamind/tools/isolated_agents_report.py`) because they intentionally contain marker strings.
- Excluded tests except where a test documents a real contract that must not break.
- Did not touch GEOLOGIA, mcp-hub constants, or `legacy/telegram-bot/unified_bot.py`.

## Legacy hive LLM wrapper

Verdict: the old `sentinel` path was dead and misleading. It could never be reached because `make_llm_call()` used `router: Any = None` instead of `_SENTINEL`; the comment claiming that omitting `router` loads a global router was false. Only two importers exist:

- `src/novamind/core/hive/factory/__init__.py:32-36` imports the module for compatibility.
- `tests/novamind/test_hive_llm_wrapper_mock.py:4` imports it for local mock tests.

All production `make_llm_call` users go through the canonical fail-closed wrapper (`src/novamind/core/hive/factory/executor.py:27` aliases `novamind.factory.llm_wrapper.make_llm_call`).

Applied fix:

- Removed `_SENTINEL`, `_load_router()`, the dead global-router branch, the misleading comments, and the decorative `is_llm_available = True`.
- Kept the module as an explicit **test-only mock shim**: omitted/`None` router still returns a deterministic `[MOCK]` result, and an injected router remains supported for tests.
- Removed fail-open behavior on router failures: `TypeError` now re-raises unless `fallback_to_mock=True`; an explicit `{"ok": False, ...}` result or empty text also fails closed unless mock fallback is explicitly allowed.
- Added local regression tests in `tests/novamind/test_hive_llm_wrapper_mock.py`.

No production caller changes were needed.

## Marker triage (`TODO/FIXME/XXX/HACK`)

Total in `src/**/*.py`: 26 matches. Actionable implementation TODOs: **0**.

| Evidence | Classification | Action |
|---|---|---|
| `src/coder/detector.py:37-39`, `src/novamind/core/analysis/error_detector.py:28`, `src/novamind/core/safety/code_safety.py:141-142,197`, `src/novamind/agents/multilang_analyzer.py:76-77,81,172-173,177`, `src/novamind/tools/isolated_agents_report.py:97,122`, `src/org/providers.py:337`, `src/novamind/agents/coder_core/syntax_checker.py:69`, `src/novamind/core/pre_check.py:261` | Detector rules or scanner UI strings; markers are the input, not debt. | Leave unchanged. |
| `src/novamind/factory/guards/output_guard.py:22`, `src/novamind/core/company/anti_hallucination.py:52,67`, `src/novamind/agents/quality_guardian.py:29`, `src/novamind/agents/documentation_agent.py:84`, `src/novamind/factory/executor.py:56` | Forbidden-placeholder rules, documentation text, or generated teaching examples. | Leave unchanged. |
| `src/novamind/agents/secrets_agent.py:51`, `src/novamind/core/supervisor/adaptive_supervisor_v3.py:64`, `src/novamind/core/supervisor/adaptive_supervisor_v4.py:126` | Secret-pattern examples or explanatory comments that mention `XXX`. | Leave unchanged. |

## Broad `except Exception` triage

Total in `src/**/*.py`: 757 handlers. Annotated with an inline reason: 127. Unannotated: 630. Of the unannotated handlers, 131 are in `src/legacy_root/`.

| Evidence / area | Classification | Action |
|---|---|---|
| `src/formal/*`, `src/fleet/*`, `src/core/resilience.py`, `src/core/watchdog.py`, `src/mcp/server.py`, `src/mcp/policy_preflight.py`, `src/observability/trace.py` | Intentional broad catches with `# noqa: BLE001` and an explicit reason (a failed check is a result, not a crash). | Leave unchanged; already documented. |
| `src/council/history.py:24,74,86,107,141,165`, `src/council/cache.py:90,105,111,164`, `src/council/rag_bridge.py:207,228,236`, `src/memory/agent_rag_bridge.py:39` | Cache/history/memory degradation paths; failures must not change the deliberation result. | Documented as accepted degradation; no behavior change in P2. |
| `src/novamind/factory/llm_wrapper.py:12,29,70,143,205,263` (pre-fix snapshot) | Optional imports, cost recording, rate-limit bookkeeping, provider detection. | Already non-blocking by design; out of P2 scope. |
| `src/orchestrator/supervisor.py:48,71,251` | Optional RAG/cache failures; existing tests assert that `use_rag=True` still calls `remember`. | Deferred: changing write semantics needs an architectural decision and test updates. |
| `src/legacy_root/**` | 131 inherited broad handlers in frozen legacy surface; no current caller from the hardened paths. | Deferred to a dedicated legacy-cleanup slice; do not churn in P2. |
| `src/novamind/core/hive/factory/llm_wrapper.py` (pre-fix) | Real debt: dead sentinel plus fail-open router-error fallback. | Fixed in this slice. |

## Residual risk

- `src/novamind` is excluded from ruff, mypy, annotation gate, coverage, and Bandit in CI; the novamind test lanes are advisory. The wrapper change was verified explicitly with local ruff/mypy/compileall and targeted pytest.
- Broad exception handlers outside the fixed wrapper remain intentionally unchanged; this slice documents and classifies them rather than silently rewriting behavior.
