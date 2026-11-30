#!/usr/bin/env python3
"""Secret-safe provider settings for the Nexus Core first-run contract.

No key is ever written into the repository. Configuration lives in a user
private directory (0700) with a single JSON file (0600). Values already
present in the private config win over environment variables; the wizard is
only available when a human is at the terminal.
"""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

_APP_DIR = "nexus-provider"
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_PROVIDER_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_PLACEHOLDERS = ("YOUR_", "CHANGEME", "PLACEHOLDER", "<", ">")
_EXAMPLE_HOSTS = {"example.com", "www.example.com", "example.org", "www.example.org"}
_LOCAL_SUFFIXES = (".local", ".localhost")
_MAX_RESPONSE_BYTES = 2_000_000
_PROBE_TIMEOUT_S = 5.0

__all__ = [
    "clear_provider_config",
    "config_dir",
    "config_file",
    "load_provider_config",
    "probe_provider_config",
    "provider_keys_file",
    "save_provider_config",
    "save_provider_key",
    "selftest",
]


def config_dir() -> Path:
    """Return the private config directory, honouring XDG/APPDATA overrides."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.environ.get("APPDATA")
    root = Path(base) if base else Path.home() / ".config"
    return root / _APP_DIR


def config_file() -> Path:
    return config_dir() / "config.json"


def provider_keys_file() -> Path:
    return config_dir() / "provider-keys.json"


def _is_loopback_or_private(host: str) -> bool:
    host = host.lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(addr.is_loopback or addr.is_private)


def _has_placeholder(value: str) -> bool:
    upper = value.upper()
    return any(token in upper for token in _PLACEHOLDERS)


def _valid_url(url: str) -> bool:
    """HTTPS anywhere, plain HTTP only for loopback/private/local hosts."""
    if not url or any(ch.isspace() for ch in url) or _has_placeholder(url):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        _ = parsed.port  # malformed ports raise ValueError
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not host:
        return False
    # Reject only exact documentation hosts; api.example.com is a valid test host.
    if host.lower() in _EXAMPLE_HOSTS:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.scheme == "http" and not _is_loopback_or_private(host):
        return False
    return True


def _valid_model(model: str) -> bool:
    return bool(model) and not _has_placeholder(model) and bool(_MODEL_RE.fullmatch(model))


def _valid_key(key: str) -> bool:
    # Empty keys are legitimate for keyless local providers (e.g. Ollama).
    return not key or not _has_placeholder(key)


def _read_config_file() -> dict[str, str]:
    path = config_file()
    if path.is_symlink() or not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        "url": str(raw.get("url", "")),
        "model": str(raw.get("model", "")),
        "key": str(raw.get("key", "")),
    }


def load_provider_config() -> dict[str, str]:
    """Private config first, then env vars. Returns {} when unusable."""
    stored = _read_config_file()
    url = stored.get("url") or os.environ.get("MIND_URL", "")
    model = stored.get("model") or os.environ.get("MIND_MODEL", "")
    key = stored["key"] if "key" in stored and stored["key"] else os.environ.get("MIND_KEY", "")
    if not _valid_url(url) or not _valid_model(model) or not _valid_key(key):
        return {}
    return {"url": url, "model": model, "key": key}


def probe_provider_config(url: str, model: str, key: str = "") -> bool:
    """One tiny OpenAI-compatible call; returnsTrue/False, never logs a key."""
    if not _valid_url(url) or not _valid_model(model) or not _valid_key(key):
        return False
    endpoint = url.rstrip("/") + "/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=_PROBE_TIMEOUT_S) as resp:  # nosec B310 — URL validated above
            raw = resp.read(_MAX_RESPONSE_BYTES + 1)
    except Exception:
        return False
    if len(raw) > _MAX_RESPONSE_BYTES:
        return False
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict) and isinstance(payload.get("choices"), list)


def _atomic_write_json(target: Path, payload: dict[str, str]) -> Path:
    directory = target.parent
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    if target.is_symlink():
        raise RuntimeError("refusing to write through a symlinked config path")

    fd, tmp_name = tempfile.mkstemp(prefix=f"{target.stem}.", suffix=".tmp", dir=directory)
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        os.chmod(target, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink()
    return target


def save_provider_config(url: str, model: str, key: str = "", *, verify: bool = False) -> Path:
    """Atomically save provider values with private permissions."""
    if not _valid_url(url):
        raise ValueError("invalid provider URL (HTTPS required; HTTP only for local hosts)")
    if not _valid_model(model):
        raise ValueError("invalid model name")
    if not _valid_key(key):
        raise ValueError("invalid API key")
    if verify and not probe_provider_config(url, model, key):
        raise RuntimeError("provider verification failed; nothing was saved")

    return _atomic_write_json(
        config_file(), {"url": url, "model": model, "key": key}
    )


def _read_provider_keys() -> dict[str, str]:
    path = provider_keys_file()
    if path.is_symlink() or not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        name: str(value)
        for name, value in raw.items()
        if isinstance(name, str) and _PROVIDER_RE.fullmatch(name) and isinstance(value, str)
    }


def save_provider_key(provider: str, key: str) -> Path:
    """Store a provider API key outside the repo; never write a raw .env."""
    if not _PROVIDER_RE.fullmatch(provider):
        raise ValueError("invalid provider name")
    if not key or len(key) < 10 or _has_placeholder(key):
        raise ValueError("invalid API key")
    payload = _read_provider_keys()
    payload[provider] = key
    return _atomic_write_json(provider_keys_file(), payload)


class ProviderKey(BaseModel):
    provider: str
    api_key: str


router = APIRouter()


@router.post("/api/settings/provider")
def set_provider_key(data: ProviderKey) -> dict[str, str]:
    """Backward-compatible settings route backed by private storage."""
    provider = data.provider.strip()
    key = data.api_key.strip()
    try:
        target = save_provider_key(provider, key)
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _ = target
    return {"status": "ok", "message": f"تم حفظ مفتاح {provider} بنجاح"}


def clear_provider_config() -> bool:
    """Delete the private config; idempotent. Returns True when a file existed."""
    target = config_file()
    if target.exists() or target.is_symlink():
        target.unlink()
        return True
    return False


def run_setup_wizard(*, verify: bool = False) -> int:
    """Interactive first-run setup, fail-closed without a TTY."""
    if not sys.stdin.isatty():
        print("provider setup requires an interactive terminal", file=sys.stderr)
        return 2
    try:
        url = input("MIND_URL (https://... or local http://127.0.0.1:11434): ").strip()
        model = input("MIND_MODEL: ").strip()
        key = getpass.getpass("MIND_KEY (empty for local providers): ").strip()
        save_provider_config(url, model, key, verify=verify)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"provider setup failed: {exc}", file=sys.stderr)
        return 2
    print(f"provider saved: {url} / {model}")
    return 0


def selftest() -> int:
    """Small bounded contract probe; no network calls."""
    assert _valid_url("https://api.example.com/v1")
    assert _valid_url("http://127.0.0.1:11434/v1")
    assert _valid_url("http://[::1]:11434/v1")
    assert not _valid_url("http://api.example.com/v1")
    assert not _valid_url("https://user:pass@api.example.com/v1")
    assert not _valid_url("https://YOUR_PROVIDER_ENDPOINT")
    assert _valid_model("qwen2.5-coder:32b")
    assert not _valid_model("坏了")
    assert _valid_key("")
    assert not _valid_key("CHANGEME")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nexus Core provider setup")
    parser.add_argument("--setup", action="store_true", help="run the setup wizard")
    parser.add_argument(
        "--verify", action="store_true", help="probe provider before saving/checking"
    )
    parser.add_argument("--clear", action="store_true", help="delete the private config")
    parser.add_argument(
        "--check", action="store_true", help="report readiness without printing secrets"
    )
    parser.add_argument("--selftest", action="store_true", help="bounded offline contract checks")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()
    if args.clear:
        clear_provider_config()
        print("provider config cleared")
        return 0
    if args.check:
        cfg = load_provider_config()
        print(f"PROVIDER_READY={'YES' if cfg else 'NO'}")
        print(f"MIND_URL={'set' if cfg else 'unset'}")
        print(f"MIND_MODEL={'set' if cfg else 'unset'}")
        print(f"MIND_KEY={'set' if cfg and cfg['key'] else 'unset'}")
        return 0 if cfg else 1
    if args.verify and not args.setup:
        cfg = load_provider_config()
        if not cfg:
            print("no provider configured", file=sys.stderr)
            return 1
        ok = probe_provider_config(cfg["url"], cfg["model"], cfg["key"])
        print(f"PROVIDER_VERIFY={'OK' if ok else 'FAILED'}")
        return 0 if ok else 1
    return run_setup_wizard(verify=args.verify)


if __name__ == "__main__":
    raise SystemExit(main())
