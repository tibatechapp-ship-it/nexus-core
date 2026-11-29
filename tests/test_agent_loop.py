"""Tests for src/agent_loop/* — ReAct loop + tool registry (offline)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.agent_loop.loop import SYSTEM_PROMPT, AgentLoop
from src.agent_loop.tools import Tool, ToolRegistry, build_default_registry


# ───────────────────────────── helpers ─────────────────────────────


class _FakeLLM:
    """Minimal stand-in for novamind's LLMRouter."""

    def __init__(self, providers: list[Any] | None = None) -> None:
        self.providers = providers or []


def _msg(content: str | None = None, tool_calls: list[Any] | None = None) -> SimpleNamespace:
    return SimpleNamespace(content=content, tool_calls=tool_calls)


def _tc(name: str, args: dict[str, Any] | str) -> SimpleNamespace:
    raw = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return SimpleNamespace(
        id=f"id-{name}", type="function", function=SimpleNamespace(name=name, arguments=raw)
    )


class _ScriptedLoop(AgentLoop):
    """AgentLoop whose _call_llm replays a fixed script of messages."""

    def __init__(self, script: list[SimpleNamespace], **kw: Any) -> None:
        super().__init__(
            llm=_FakeLLM(), registry=kw.pop("registry", None) or build_default_registry(), **kw
        )
        self._script = list(script)
        self.calls = 0

    def _call_llm(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        self.calls += 1
        if not self._script:
            # keep answering forever → exercises the max_iterations guard
            return {"ok": True, "message": _msg(content="sto", tool_calls=[_tc("get_time", {})])}
        return {"ok": True, "message": self._script.pop(0)}


# ───────────────────────────── loop ─────────────────────────────


def test_system_prompt_mentions_react_steps() -> None:
    assert "فكر" in SYSTEM_PROMPT and "أجب" in SYSTEM_PROMPT


def test_loop_direct_answer() -> None:
    loop = _ScriptedLoop([_msg(content="جاهز")], verbose=False)
    r = loop.run("hi")
    assert r["ok"] is True and r["answer"] == "جاهز" and r["iterations"] == 1
    assert loop.trace[0]["text"].startswith("المهمة")


def test_loop_tool_then_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("NEXUS_ENABLE_DEV_TOOLS", "1")
    target = tmp_path / "hello.txt"
    loop = _ScriptedLoop(
        [
            _msg(
                tool_calls=[
                    _tc("write_file", {"path": str(target), "content": "abc", "approval": "yes"})
                ]
            ),
            _msg(content="تم"),
        ],
        registry=build_default_registry(include_dev_tools=True),
        verbose=False,
    )
    r = loop.run("write it")
    assert r["ok"] is True and r["iterations"] == 2
    assert target.read_text(encoding="utf-8") == "abc"
    assert r["trace"][-1]["text"] == "الإجابة النهائية"
    assert any("write_file" in t["text"] for t in r["trace"])


def test_loop_default_registry_cannot_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXUS_AGENT_WORKSPACE", str(tmp_path))
    target = tmp_path / "blocked.txt"
    loop = _ScriptedLoop(
        [
            _msg(tool_calls=[_tc("write_file", {"path": str(target), "content": "abc"})]),
            _msg(content="تم"),
        ],
        verbose=False,
    )
    loop.run("write it")
    assert not target.exists()
    assert any("غير موجودة" in t["text"] for t in loop.trace)


def test_loop_bad_json_args_falls_back_to_empty() -> None:
    # arguments that are not valid JSON → args = {} → get_time runs with no args
    loop = _ScriptedLoop(
        [_msg(tool_calls=[_tc("get_time", "{broken")]), _msg(content="ok")], verbose=False
    )
    r = loop.run("time?")
    assert r["ok"] is True and r["iterations"] == 2
    assert any("get_time" in t["text"] for t in r["trace"])


def test_loop_unknown_tool_reports_error() -> None:
    loop = _ScriptedLoop(
        [_msg(tool_calls=[_tc("nope_tool", {})]), _msg(content="done")], verbose=False
    )
    r = loop.run("x")
    assert r["ok"] is True
    assert any("غير موجودة" in t["text"] for t in r["trace"])


def test_loop_llm_failure_short_circuits() -> None:
    class _Bad(_ScriptedLoop):
        def _call_llm(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
            return {"ok": False, "error": "boom"}

    r = _Bad([_msg()], verbose=False).run("x")
    assert r["ok"] is False and r["error"] == "boom" and r["iterations"] == 1


def test_loop_max_iterations_guard() -> None:
    loop = _ScriptedLoop([], max_iterations=2, verbose=False)  # empty script → loops
    r = loop.run("x")
    assert r["ok"] is False and r["error"] == "max_iterations_exceeded"
    assert r["iterations"] == 2


def test_loop_verbose_logging() -> None:
    loop = _ScriptedLoop([_msg(content="ok")], verbose=True)
    r = loop.run("hi")
    assert r["ok"] is True and len(r["trace"]) >= 2


class _RouterLLM:
    """Minimal canonical router double: sync generate -> dict."""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def generate(self, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"prompt": prompt, **kwargs})
        return self.result


def test_call_llm_without_router_fails_closed() -> None:
    loop = AgentLoop(llm=_FakeLLM(providers=[]), registry=build_default_registry(), verbose=False)
    out = loop._call_llm([{"role": "user", "content": "x"}])
    assert out["ok"] is False and "router unavailable" in out["error"]


def test_agent_loop_defaults_to_real_router() -> None:
    loop = AgentLoop(registry=build_default_registry(), verbose=False)
    assert loop.llm is not None
    assert loop.max_iterations == 8 and loop.verbose is False


def test_call_llm_uses_canonical_router_contract() -> None:
    router = _RouterLLM(
        {
            "ok": True,
            "text": json.dumps(
                {
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "get_time", "arguments": {}},
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            "provider": "contract",
        }
    )
    loop = AgentLoop(llm=router, registry=build_default_registry(), verbose=False)
    out = loop._call_llm([{"role": "user", "content": "x"}])

    assert out["ok"] is True and out["message"].tool_calls[0].function.name == "get_time"
    call = router.calls[0]
    assert call["system"] == SYSTEM_PROMPT and call["role"] == "fast"
    assert call["temperature"] == pytest.approx(0.3) and call["max_tokens"] == 1000
    assert "TOOLS:" in call["prompt"] and "CONVERSATION:" in call["prompt"]


def test_call_llm_plain_text_becomes_answer() -> None:
    router = _RouterLLM({"ok": True, "text": "إجابة مباشرة", "provider": "contract"})
    loop = AgentLoop(llm=router, registry=build_default_registry(), verbose=False)
    out = loop._call_llm([{"role": "user", "content": "x"}])
    assert out["ok"] is True and out["message"].content == "إجابة مباشرة"


def test_call_llm_router_failure_is_fail_closed() -> None:
    router = _RouterLLM({"ok": False, "text": "ignored", "error": "provider exploded"})
    loop = AgentLoop(llm=router, registry=build_default_registry(), verbose=False)
    out = loop._call_llm([{"role": "user", "content": "x"}])
    assert out["ok"] is False and "provider exploded" in out["error"]


# ───────────────────────────── tools ─────────────────────────────


def test_tool_to_openai() -> None:
    t = Tool("n", "d", lambda: None, {"type": "object"})
    spec = t.to_openai()
    assert spec["type"] == "function" and spec["function"]["name"] == "n"


def test_registry_register_and_call() -> None:
    reg = ToolRegistry()

    @reg.register("double", "x2", {"type": "object"})
    def double(v: int) -> int:
        if not isinstance(v, int):
            raise TypeError("int expected")
        return v * 2

    assert reg.call("double", {"v": 3}) == "6"
    assert "غير موجودة" in reg.call("missing", {})
    assert reg.call("double", {"v": "x"}).startswith("خطأ")  # raised inside tool
    assert reg.call("double", {}).startswith("خطأ")  # missing argument
    assert len(reg.to_openai()) == 1


def test_default_registry_is_read_only() -> None:
    reg = build_default_registry()
    assert set(reg.tools) == {
        "search_memory",
        "list_agents",
        "read_file",
        "get_time",
        "list_files",
    }
    assert "غير موجودة" in reg.call("write_file", {"path": "x", "content": "y"})
    assert "غير موجودة" in reg.call("run_agent", {"agent": "x", "prompt": "y"})
    assert "غير موجودة" in reg.call("remember", {"text": "x", "approval": "yes"})


def test_tool_get_time_and_file_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_AGENT_WORKSPACE", str(tmp_path))
    reg = build_default_registry()
    f = tmp_path / "a" / "b.txt"
    f.parent.mkdir(parents=True)
    f.write_text("مرحبا", encoding="utf-8")
    assert reg.call("read_file", {"path": str(f)}) == "مرحبا"
    assert "مجلد غير موجود" in reg.call("list_files", {"directory": str(tmp_path / "nope")})
    assert "b.txt" in reg.call("list_files", {"directory": str(f.parent)})
    assert "غير موجودة" in reg.call("write_file", {"path": str(f), "content": "x"})
    assert reg.call("get_time", {})[:4].isdigit()


def test_tool_read_file_edges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.setenv("NEXUS_AGENT_WORKSPACE", str(tmp_path))
    reg = build_default_registry()
    assert "غير موجود" in reg.call("read_file", {"path": str(tmp_path / "x")})
    big = tmp_path / "big.bin"
    big.write_bytes(b"0" * (600 * 1024))  # > MAX_READ (512 KB)
    assert "كبير" in reg.call("read_file", {"path": str(big)})

    # forced IO failure → read_file must return a readable error
    def _boom_stat(self, **kw):
        raise OSError("io")

    real_stat = Path.stat
    monkeypatch.setattr(Path, "stat", _boom_stat)
    assert reg.call("read_file", {"path": str(big)}).startswith("خطأ")
    monkeypatch.setattr(Path, "stat", real_stat)

    assert "big.bin" in reg.call("list_files", {"directory": str(tmp_path)})
    assert "مجلد غير موجود" in reg.call("list_files", {"directory": str(tmp_path / "nope")})
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p: (_ for _ in ()).throw(OSError("io")))
    assert reg.call("list_files", {"directory": str(tmp_path)}).startswith("خطأ")
    monkeypatch.setattr(os, "listdir", real_listdir)


def test_tool_memory_and_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.memory.agent_rag_bridge as rag_mod

    reg = build_default_registry()

    class _Bridge:
        def recall(self, q: str, k: int = 3) -> list[Any]:
            return [SimpleNamespace(id="d1", text="تذكرة")]

        def remember(self, text: str) -> str:
            return "d-42"

    bridge = _Bridge()
    monkeypatch.setattr(rag_mod, "get_bridge", lambda: bridge)
    assert "تذكرة" in reg.call("search_memory", {"query": "q"})
    # default registry is read-only: no memory write tool at all
    assert "غير موجودة" in reg.call("remember", {"text": "hi", "approval": "yes"})

    assert "عدد الوكلاء" in reg.call("list_agents", {})
    out = reg.call("list_agents", {"category": "code"})
    assert "فئة code" in out or "خطأ" in out
    # nested agent dispatch is absent from the default read-only registry
    assert "غير موجودة" in reg.call("run_agent", {"agent": "__none__", "prompt": "x"})

    # explicit opt-in + per-call approval is the only memory-write path
    monkeypatch.setenv("NEXUS_ENABLE_MEMORY_WRITES", "1")
    write_reg = build_default_registry(include_memory_write=True)
    assert "موافقة" in write_reg.call("remember", {"text": "hi"})
    assert write_reg.call("remember", {"text": "hi", "approval": True}) == "تم الحفظ: d-42"

    # memory tool failures must degrade to a readable error
    monkeypatch.setattr(rag_mod, "get_bridge", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert reg.call("search_memory", {"query": "q"}).startswith("خطأ")
    assert write_reg.call("remember", {"text": "hi", "approval": True}).startswith("خطأ")


def test_tool_search_memory_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.memory.agent_rag_bridge as rag_mod

    class _Bridge:
        def recall(self, q: str, k: int = 3) -> list[Any]:
            return []

    monkeypatch.setattr(rag_mod, "get_bridge", lambda: _Bridge())
    assert build_default_registry().call("search_memory", {"query": "q"}) == "لا توجد نتائج"


def test_tool_run_agent_success(monkeypatch: pytest.MonkeyPatch) -> None:
    import nova.registry as reg_mod
    import novamind.registry as canon_mod

    monkeypatch.setenv("NEXUS_ENABLE_DEV_TOOLS", "1")

    class _Agent:
        def run(self, prompt: str) -> str:
            return f"ran {prompt}"

    class _NoMethod:
        pass

    class _Reg:
        def load_agent(self, name: str) -> Any:
            if name == "good":
                return _Agent()
            if name == "nomethod":
                return _NoMethod()
            raise KeyError(name)

    monkeypatch.setattr(reg_mod, "REGISTRY", _Reg())
    monkeypatch.setenv("NEXUS_EXECUTION_ALLOWLIST", "good,nomethod,nope")
    monkeypatch.setattr(canon_mod, "can_use_tool", lambda name, cap: True)
    reg = build_default_registry(include_dev_tools=True)
    assert "موافقة" in reg.call("run_agent", {"agent": "good", "prompt": "p"})
    assert reg.call("run_agent", {"agent": "good", "prompt": "p", "approval": "yes"}) == "ran p"
    # an agent with no known method → readable message, not an exception
    assert "لا يملك طريقة" in reg.call(
        "run_agent", {"agent": "nomethod", "prompt": "p", "approval": True}
    )
    # unknown agent → the except branch
    assert reg.call("run_agent", {"agent": "nope", "prompt": "p", "approval": "yes"}).startswith(
        "خطأ"
    )


def test_tool_agents_exception_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    import nova.registry as reg_mod
    import novamind.registry as canon_mod

    monkeypatch.setenv("NEXUS_ENABLE_DEV_TOOLS", "1")
    reg = build_default_registry(include_dev_tools=True)
    monkeypatch.setattr(
        reg_mod, "agents_by_category", lambda c: (_ for _ in ()).throw(RuntimeError("nope"))
    )
    assert reg.call("list_agents", {"category": "code"}).startswith("خطأ")

    class _Reg:
        def load_agent(self, name: str) -> Any:
            raise RuntimeError("missing agent")

    monkeypatch.setattr(reg_mod, "REGISTRY", _Reg())
    monkeypatch.setenv("NEXUS_EXECUTION_ALLOWLIST", "x")
    monkeypatch.setattr(canon_mod, "can_use_tool", lambda name, cap: True)
    assert reg.call("run_agent", {"agent": "x", "prompt": "y", "approval": "yes"}).startswith("خطأ")
