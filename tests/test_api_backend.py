"""Tests for src.core.api_backend — OpenAI-compatible backend (mocked, no network)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from src.core.api_backend import APIBackend, _PolicyRedirectHandler, validate_provider_url
from src.core.types import Message


# ── fakes ──────────────────────────────────────────────────────────

class _FakeResp:
    """Mimics urllib response for non-streaming (read) and streaming (iter)."""

    def __init__(self, payload: dict[str, Any] | None = None, lines: list[bytes] | None = None):
        self._payload = payload
        self._lines = lines or []

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *a: Any) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self._payload or {}).encode()

    def __iter__(self) -> Iterator[bytes]:
        return iter(self._lines)


def _backend(**kw: Any) -> APIBackend:
    defaults = {
        "base_url": "https://api.test.com/v1",
        "api_keys": "sk-test-1",
        "model": "test-model",
        "timeout": 5.0,
    }
    defaults.update(kw)
    return APIBackend(**defaults)


# ── constructor ────────────────────────────────────────────────────

def test_requires_at_least_one_key() -> None:
    with pytest.raises(ValueError, match="At least one"):
        APIBackend(base_url="https://x.com/v1", api_keys="", model="m")


def test_accepts_single_key_string() -> None:
    b = _backend(api_keys="sk-one")
    assert b.api_keys == ["sk-one"]


def test_accepts_comma_separated_keys() -> None:
    b = _backend(api_keys="sk-1, sk-2 ,sk-3")
    assert b.api_keys == ["sk-1", "sk-2", "sk-3"]


def test_accepts_list_of_keys() -> None:
    b = _backend(api_keys=["sk-a", "sk-b"])
    assert b.api_keys == ["sk-a", "sk-b"]


def test_key_rotation_cycles() -> None:
    b = _backend(api_keys="sk-1,sk-2")
    assert b._next_key() == "sk-1"
    assert b._next_key() == "sk-2"
    assert b._next_key() == "sk-1"  # cycles


# ── _build_messages ────────────────────────────────────────────────

def test_build_messages_handles_message_dict_str() -> None:
    msgs = [
        Message("system", "sys"),
        {"role": "user", "content": "hi"},
        "raw string",
    ]
    out = APIBackend._build_messages(msgs)
    assert out == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {"role": "user", "content": "raw string"},
    ]


# ── generate ───────────────────────────────────────────────────────

def test_generate_returns_content() -> None:
    fake = _FakeResp(payload={
        "choices": [{"message": {"content": "def f(): pass"}}],
    })
    b = _backend()
    with patch("src.core.api_backend._urlopen", return_value=fake):
        out = b.generate([Message("user", "hi")])
    assert out == "def f(): pass"


def test_generate_retries_once_on_network_error() -> None:
    import urllib.error
    calls = {"n": 0}

    def _fake(req: Any, timeout: float) -> _FakeResp:
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("temporary")
        return _FakeResp(payload={"choices": [{"message": {"content": "OK"}}]})

    b = _backend()
    with patch("src.core.api_backend._urlopen", side_effect=_fake), patch("time.sleep"):
        out = b.generate([Message("user", "hi")])
    assert out == "OK"
    assert calls["n"] == 2


def test_generate_includes_tools_in_payload() -> None:
    captured: list[Any] = []

    def _fake(req: Any, timeout: float) -> _FakeResp:
        captured.append(json.loads(req.data))
        return _FakeResp(payload={"choices": [{"message": {"content": "x"}}]})

    b = _backend()
    tools = [{"type": "function", "function": {"name": "read_file"}}]
    with patch("src.core.api_backend._urlopen", side_effect=_fake):
        b.generate([Message("user", "hi")], tools=tools)

    payload = captured[0]
    assert payload["tools"] == tools
    assert payload["tool_choice"] == "auto"
    assert payload["stream"] is False


def test_generate_raises_on_malformed_response() -> None:
    fake = _FakeResp(payload={"unexpected": "shape"})
    b = _backend()
    with patch("src.core.api_backend._urlopen", return_value=fake), \
         pytest.raises(RuntimeError, match="malformed"):
        b.generate([Message("user", "hi")])


# ── stream ─────────────────────────────────────────────────────────

def test_stream_yields_chunks_and_stops_at_done() -> None:
    lines = [
        b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"lo"}}]}\n',
        b'data: [DONE]\n',
        b'data: {"choices":[{"delta":{"content":"ignored"}}]}\n',
    ]
    fake = _FakeResp(lines=lines)
    b = _backend()
    with patch("src.core.api_backend._urlopen", return_value=fake):
        pieces = list(b.stream([Message("user", "hi")]))
    assert pieces == ["Hel", "lo"]


def test_stream_ignores_non_data_lines() -> None:
    lines = [
        b":comment\n",
        b"event: ping\n",
        b'data: {"choices":[{"delta":{"content":"X"}}]}\n',
        b"data: [DONE]\n",
    ]
    fake = _FakeResp(lines=lines)
    b = _backend()
    with patch("src.core.api_backend._urlopen", return_value=fake):
        pieces = list(b.stream([Message("user", "hi")]))
    assert pieces == ["X"]


# ── provider URL policy (Phase 0) ────────────────────────────────────

def test_constructor_rejects_public_plain_http() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        _backend(base_url="http://api.example.com/v1")


def test_constructor_allows_loopback_plain_http() -> None:
    b = _backend(base_url="http://127.0.0.1:11434/v1")
    assert b.base_url == "http://127.0.0.1:11434/v1"


def test_constructor_rejects_embedded_credentials() -> None:
    with pytest.raises(ValueError, match="credentials"):
        _backend(base_url="https://user:pass@api.example.com/v1")


def test_safe_urlopen_blocks_public_http_before_network() -> None:
    import urllib.request

    from src.core.api_backend import _safe_urlopen

    req = urllib.request.Request(
        "http://api.example.com/v1/chat/completions", data=b"{}", method="POST")
    with patch("src.core.api_backend._urlopen") as mocked, \
         pytest.raises(PermissionError, match="public HTTP"):
        _safe_urlopen(req, timeout=1.0)
    mocked.assert_not_called()


def test_url_policy_rejects_private_lan_http() -> None:
    with pytest.raises(ValueError, match="public HTTP"):
        validate_provider_url("http://192.168.1.10:11434/v1")
    with pytest.raises(ValueError, match="public HTTP"):
        validate_provider_url("http://10.0.0.5:11434/v1")


def test_url_policy_accepts_loopback_aliases() -> None:
    validate_provider_url("http://127.0.0.2:11434/v1")
    validate_provider_url("http://localhost.localdomain:11434/v1")
    validate_provider_url("http://[::1]:11434/v1")


def _auth_headers(req: Any) -> list[str]:
    return [
        str(name)
        for name in list(getattr(req, "headers", {})) + list(getattr(req, "unredirected_hdrs", {}))
        if str(name).lower() == "authorization"
    ]


def test_redirect_to_public_http_is_blocked() -> None:
    import urllib.request

    req = urllib.request.Request(
        "https://api.example.com/v1/chat/completions",
        headers={"Authorization": "Bearer local-key"},
        method="POST",
    )
    handler = _PolicyRedirectHandler()
    with pytest.raises(PermissionError, match="unsafe provider redirect"):
        handler.redirect_request(
            req, None, 302, "", {}, "http://api.example.com/v1/chat/completions"
        )


def test_redirect_to_new_host_strips_authorization() -> None:
    import urllib.request

    req = urllib.request.Request(
        "https://api.example.com/v1/chat/completions",
        headers={"Authorization": "Bearer local-key"},
        method="POST",
    )
    handler = _PolicyRedirectHandler()
    redirected = handler.redirect_request(
        req, None, 302, "", {}, "https://other.example.com/v1/chat/completions"
    )
    assert redirected is not None
    assert _auth_headers(redirected) == []


def test_redirect_scheme_downgrade_strips_authorization() -> None:
    import urllib.request

    req = urllib.request.Request(
        "https://127.0.0.1:11434/v1/chat/completions",
        headers={"Authorization": "Bearer local-key"},
        method="POST",
    )
    handler = _PolicyRedirectHandler()
    redirected = handler.redirect_request(
        req, None, 302, "", {}, "http://127.0.0.1:11434/v1/chat/completions"
    )
    assert redirected is not None
    assert _auth_headers(redirected) == []

