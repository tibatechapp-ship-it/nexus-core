#!/usr/bin/env python3
"""Secret-safe provider settings for the Nexus Core first-run contract.

No key is ever written into the repository. Configuration lives in a user
private directory (0700) with `config.json` and optional `provider-keys.json`
files (0600). Values already present in the private config win over environment
variables; the wizard is only available when a human is at the terminal.
"""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import re
import stat
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

_APP_DIR = "nexus-provider"
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_PROVIDER_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_PLACEHOLDERS = ("YOUR_", "CHANGEME", "PLACEHOLDER", "<", ">")
_EXAMPLE_HOSTS = {"example.com", "www.example.com", "example.org", "www.example.org"}
_LOOPBACK_NAMES = {"localhost", "localhost.localdomain"}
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


def _is_loopback(host: str) -> bool:
    """Return True only for names/addresses that resolve to this device."""
    normalized = host.lower().strip("[]")
    if normalized in _LOOPBACK_NAMES:
        return True
    try:
        return bool(ipaddress.ip_address(normalized).is_loopback)
    except ValueError:
        return False


def _has_placeholder(value: str) -> bool:
    upper = value.upper()
    return any(token in upper for token in _PLACEHOLDERS)


def _valid_url(url: str) -> bool:
    """HTTPS anywhere, plain HTTP only for loopback hosts on this device."""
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
    if parsed.scheme == "http" and not _is_loopback(host):
        return False
    return True


def _valid_model(model: str) -> bool:
    return bool(model) and not _has_placeholder(model) and bool(_MODEL_RE.fullmatch(model))


def _valid_key(key: str) -> bool:
    # Empty keys are legitimate for keyless local providers (e.g. Ollama).
    return not key or not _has_placeholder(key)


def _strip_authorization(req: Any) -> None:
    """Remove credentials from a redirected request (both header stores)."""
    stores = (getattr(req, "headers", {}), getattr(req, "unredirected_hdrs", {}))
    for store in stores:
        for name in list(store):
            if str(name).lower() == "authorization":
                del store[name]


class _PolicyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Revalidate redirects and drop credentials at a new origin."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Any:
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        if not _valid_url(newurl):
            raise PermissionError("unsafe provider redirect: URL policy rejected")
        old = urlsplit(req.full_url)
        new = urlsplit(newurl)
        if new.hostname != old.hostname or new.scheme != old.scheme:
            _strip_authorization(redirected)
        return redirected


def _urlopen(req: Any) -> Any:
    """Open a probe request through the revalidating redirect policy."""
    opener = urllib.request.build_opener(_PolicyRedirectHandler())
    return opener.open(req, timeout=_PROBE_TIMEOUT_S)  # nosec B310 — policy validated above


def _read_private_json(path: Path) -> dict[str, str]:
    """Read a private JSON file only when it exists, is not linked, and is 0600."""
    if path.is_symlink() or not path.exists():
        return {}
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return {}
    if mode != 0o600:
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _read_config_file() -> dict[str, str]:
    raw = _read_private_json(config_file())
    return {
        "url": str(raw.get("url", "")),
        "model": str(raw.get("model", "")),
        "key": str(raw.get("key", "")),
    }


def load_provider_config() -> dict[str, str]:
    """Private config and named keys first, then env vars. Returns {} when unusable."""
    stored = _read_config_file()
    named_keys = _read_provider_keys()
    selected = os.environ.get("MIND_PROVIDER", "").strip()
    if selected and not _PROVIDER_RE.fullmatch(selected):
        selected = ""
    stored_key = ""
    if selected:
        stored_key = named_keys.get(selected, "")
    elif len(named_keys) == 1:
        stored_key = next(iter(named_keys.values()))
    url = stored.get("url") or os.environ.get("MIND_URL", "")
    model = stored.get("model") or os.environ.get("MIND_MODEL", "")
    key = stored.get("key") or stored_key or os.environ.get("MIND_KEY", "")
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
        with _urlopen(req) as resp:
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
        raise ValueError("invalid provider URL (HTTPS required; HTTP only for loopback)")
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
    raw = _read_private_json(provider_keys_file())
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
    """Delete config plus named keys; idempotent. True when anything existed."""
    removed = False
    for target in (config_file(), provider_keys_file()):
        if target.exists() or target.is_symlink():
            target.unlink()
            removed = True
    return removed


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
    assert _valid_url("http://127.0.0.2:11434/v1")
    assert not _valid_url("http://192.168.1.10:11434/v1")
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
        print("provider config and keys cleared")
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
