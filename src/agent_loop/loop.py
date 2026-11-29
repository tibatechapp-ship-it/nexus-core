"""Agent Loop — ReAct pattern (Thought → Action → Observation)."""

from __future__ import annotations
import os
import sys
import json
import time
from types import SimpleNamespace
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "src"))

from src.agent_loop.tools import build_default_registry
from src.core.execution_limits import load_limits
from src.orchestrator.llm_adapter import invoke_router_text


SYSTEM_PROMPT = """أنت وكيل ذكي يستخدم الأدوات لحل المهام.

اتبع هذا النمط بدقة:
1. **فكر** (Thought): حلّل ما تحتاجه.
2. **استخدم أداة** (Action): إذا احتجت معلومات، استدعِ الأداة المناسبة.
3. **لاحظ** (Observation): اقرأ النتيجة.
4. **كرر** حتى تحل المهمة.
5. **أجب** (Answer): أعطِ الإجابة النهائية.

قواعد:
- لا تخترع معلومات — استخدم الأدوات.
- إذا لم تحتج أداة، أجب مباشرة.
- استخدم الأدوات بالعربية أو الإنجليزية — كلاهما يعمل.
- لا تستخدم أكثر من أداة في كل خطوة."""


def _render_messages(messages: list[dict[str, Any]]) -> str:
    """Render the ReAct conversation as one canonical router prompt."""
    parts: list[str] = []
    for message in messages:
        role = str(message.get("role", "user"))
        content = message.get("content")
        if content:
            parts.append(f"{role}: {content}")
        tool_calls = message.get("tool_calls")
        if tool_calls:
            parts.append(f"{role}_tool_calls: {json.dumps(tool_calls, ensure_ascii=False)}")
    return "\n".join(parts)


def _message_from_text(text: str) -> SimpleNamespace:
    """Turn canonical router text into the message shape the ReAct loop uses."""
    stripped = text.strip()
    try:
        payload = json.loads(stripped)
    except (TypeError, ValueError):
        return SimpleNamespace(content=text, tool_calls=None)

    if isinstance(payload, dict):
        content = payload.get("content") or payload.get("answer") or payload.get("text") or ""
        raw_calls = payload.get("tool_calls")
        if isinstance(raw_calls, list) and raw_calls:
            calls: list[Any] = []
            for index, raw in enumerate(raw_calls):
                if not isinstance(raw, dict):
                    continue
                function = raw.get("function")
                if not isinstance(function, dict):
                    continue
                name = function.get("name")
                if not isinstance(name, str) or not name:
                    continue
                arguments = function.get("arguments")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments or {}, ensure_ascii=False)
                calls.append(
                    SimpleNamespace(
                        id=str(raw.get("id") or f"call-{index + 1}"),
                        type="function",
                        function=SimpleNamespace(name=name, arguments=arguments),
                    )
                )
            if calls:
                return SimpleNamespace(content=str(content), tool_calls=calls)
        if not content:
            content = json.dumps(payload, ensure_ascii=False)
        return SimpleNamespace(content=str(content), tool_calls=None)

    return SimpleNamespace(content=str(payload), tool_calls=None)


class AgentLoop:
    def __init__(
        self,
        llm: Any = None,
        registry: Any = None,
        max_iterations: int | None = None,
        verbose: bool = True,
    ) -> None:
        self.llm = llm
        if self.llm is None:
            from novamind.core.llm_router import get_router

            self.llm = get_router()
        self.registry = registry or build_default_registry()
        self.max_iterations = (
            max_iterations if max_iterations is not None
            else load_limits().agent_max_iterations
        )
        self.verbose = verbose
        self.trace: list[dict[str, Any]] = []

    def _log(self, icon: str, text: Any) -> None:
        if self.verbose:
            print(f"{icon} {text}")
        self.trace.append({"icon": icon, "text": str(text)})

    def _call_llm(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """Call LLM through the canonical router contract (never a provider SDK)."""
        tools = self.registry.to_openai()
        instruction = (
            "أجب بJSON فقط. إذا احتجت أداة، استخدم الشكل: "
            '{"tool_calls":[{"id":"call-1","type":"function",'
            '"function":{"name":"NAME","arguments":{...}}}]}. '
            'وإذا لم تحتج أداة، استخدم الشكل: {"answer":"النص"}.'
        )
        prompt = "\n\n".join(
            [
                instruction,
                "TOOLS:\n" + json.dumps(tools, ensure_ascii=False),
                "CONVERSATION:\n" + _render_messages(messages),
            ]
        )
        result = invoke_router_text(
            self.llm,
            prompt,
            system=SYSTEM_PROMPT,
            role="fast",
            temperature=0.3,
            max_tokens=1000,
        )
        if not result.get("ok"):
            return {"ok": False, "error": result.get("error") or "router failed"}
        return {"ok": True, "message": _message_from_text(result["text"])}

    def run(self, user_input: str) -> dict[str, Any]:
        """يشغّل الحلقة الكاملة."""
        self.trace = []
        self._log("🎯", f"المهمة: {user_input}")

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_input},
        ]

        for i in range(1, self.max_iterations + 1):
            self._log("", f"--- جولة {i}/{self.max_iterations} ---")

            # 1. استدعاء LLM
            result = self._call_llm(messages)
            if not result.get("ok"):
                self._log("❌", f"خطأ LLM: {result.get('error', '')[:120]}")
                return {
                    "ok": False,
                    "error": result.get("error"),
                    "iterations": i,
                    "trace": self.trace,
                }

            msg = result["message"]
            # ═══ أضف الرسالة بحقول نظيفة فقط ═══
            assistant_msg: dict[str, Any] = {"role": "assistant"}
            if msg.content:
                assistant_msg["content"] = msg.content
            if getattr(msg, "tool_calls", None):
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in msg.tool_calls
                ]
            messages.append(assistant_msg)

            # 2. هل طلب أداة؟
            tool_calls = getattr(msg, "tool_calls", None)
            if not tool_calls:
                # ═══ الإجابة النهائية ═══
                answer = msg.content or "(لا إجابة)"
                self._log("✅", "الإجابة النهائية")
                return {
                    "ok": True,
                    "answer": answer,
                    "iterations": i,
                    "trace": self.trace,
                }

            # 3. نفّذ كل أداة مطلوبة
            for tc in tool_calls:
                name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except Exception:
                    args = {}

                self._log("🔧", f"استدعاء: {name}({args})")

                # نفّذ الأداة
                t0 = time.time()
                observation = self.registry.call(name, args)
                elapsed = time.time() - t0

                preview = observation[:150].replace("\n", " ")
                self._log("📊", f"({elapsed:.2f}ث) {preview}")

                # أضف النتيجة
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": observation,
                    }
                )

        # تجاوز الحد
        self._log("⚠️", f"تجاوز {self.max_iterations} جولات")
        return {
            "ok": False,
            "error": "max_iterations_exceeded",
            "iterations": self.max_iterations,
            "trace": self.trace,
        }
