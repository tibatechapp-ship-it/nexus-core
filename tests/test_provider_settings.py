"""Targeted tests for the secret-safe provider settings wizard."""

from __future__ import annotations

import importlib.util
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _load_module() -> Any:
    path = Path(__file__).resolve().parents[1] / "tools" / "provider_settings.py"
    spec = importlib.util.spec_from_file_location("provider_settings_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def ps(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.delenv("MIND_URL", raising=False)
    monkeypatch.delenv("MIND_MODEL", raising=False)
    monkeypatch.delenv("MIND_KEY", raising=False)
    return _load_module()


def test_save_permissions_and_load(ps: Any) -> None:
    ps.save_provider_config("https://api.example.com/v1", "model-1", "sk-secret-123")

    directory = ps.config_dir()
    target = ps.config_file()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    cfg = ps.load_provider_config()
    assert cfg == {
        "url": "https://api.example.com/v1",
        "model": "model-1",
        "key": "sk-secret-123",
    }


def test_clear_is_idempotent(ps: Any) -> None:
    ps.save_provider_config("https://api.example.com/v1", "model-1", "sk-secret-123")
    assert ps.clear_provider_config() is True
    assert ps.clear_provider_config() is False
    assert not ps.config_file().exists()


def test_public_http_is_rejected(ps: Any) -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        ps.save_provider_config("http://api.example.com/v1", "model-1")


def test_loopback_http_is_allowed(ps: Any) -> None:
    ps.save_provider_config("http://127.0.0.1:11434/v1", "model-1", "")
    assert ps.load_provider_config()["url"] == "http://127.0.0.1:11434/v1"


def test_placeholder_values_are_rejected(ps: Any) -> None:
    with pytest.raises(ValueError, match="URL"):
        ps.save_provider_config("https://YOUR_PROVIDER_ENDPOINT/v1", "model-1")
    with pytest.raises(ValueError, match="model"):
        ps.save_provider_config("https://api.example.com/v1", "YOUR_MODEL_NAME")
    with pytest.raises(ValueError, match="key"):
        ps.save_provider_config("https://api.example.com/v1", "model-1", "CHANGEME")


def test_config_wins_over_environment(ps: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ps.save_provider_config("https://cfg.example.com/v1", "cfg-model", "cfg-secret")
    monkeypatch.setenv("MIND_URL", "https://env.example.com/v1")
    monkeypatch.setenv("MIND_MODEL", "env-model")
    monkeypatch.setenv("MIND_KEY", "env-secret")

    assert ps.load_provider_config() == {
        "url": "https://cfg.example.com/v1",
        "model": "cfg-model",
        "key": "cfg-secret",
    }


def test_verify_failure_does_not_save(ps: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ps, "probe_provider_config", lambda *_a, **_k: False)
    with pytest.raises(RuntimeError, match="verification failed"):
        ps.save_provider_config("https://api.example.com/v1", "model-1", "sk-secret", verify=True)
    assert not ps.config_file().exists()


def test_noninteractive_wizard_fails_closed(
    ps: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert ps.run_setup_wizard() == 2
    captured = capsys.readouterr()
    assert "interactive terminal" in captured.err
    assert not ps.config_file().exists()


def test_check_never_prints_key(ps: Any, capsys: pytest.CaptureFixture[str]) -> None:
    ps.save_provider_config("https://api.example.com/v1", "model-1", "sk-super-secret")
    assert ps.main(["--check"]) == 0
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "PROVIDER_READY=YES" in captured.out
    assert "sk-super-secret" not in output


def test_provider_route_saves_private_key_without_dotenv(
    ps: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    app = FastAPI()
    app.router.routes.extend(ps.router.routes)
    client = TestClient(app)
    key = "local" + "-test-key-1234567890"

    response = client.post(
        "/api/settings/provider", json={"provider": "demo", "api_key": key}
    )

    assert response.status_code == 200
    assert key not in response.text
    assert not (cwd / ".env").exists()
    target = ps.provider_keys_file()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert ps._read_provider_keys()["demo"] == key


def test_selftest(ps: Any) -> None:
    assert ps.selftest() == 0
