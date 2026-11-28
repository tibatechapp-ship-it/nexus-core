"""Regression tests for legacy hive llm_wrapper debt cleanup."""

import pytest

from novamind.core.hive.factory import llm_wrapper


class FailingRouter:
    """Injectable router that reports an explicit provider failure."""

    def generate(self, prompt, model="default", **kwargs):
        return {"ok": False, "text": "", "error": "provider-down"}


class SignatureMismatchRouter:
    """Injectable router that rejects the legacy adapter kwargs."""

    def generate(self, prompt):
        return {"text": "unreachable"}


def test_dead_router_loader_is_removed() -> None:
    assert not hasattr(llm_wrapper, "_SENTINEL")
    assert not hasattr(llm_wrapper, "_load_router")


@pytest.mark.asyncio
async def test_failed_router_result_is_not_silently_mocked() -> None:
    call_fn = llm_wrapper.make_llm_call(router=FailingRouter())

    with pytest.raises(RuntimeError, match="provider-down"):
        await call_fn("hello")


@pytest.mark.asyncio
async def test_signature_mismatch_is_not_silently_mocked() -> None:
    call_fn = llm_wrapper.make_llm_call(router=SignatureMismatchRouter())

    with pytest.raises(TypeError):
        await call_fn("hello")
