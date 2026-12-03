"""اختبارات العزل التنفيذي ونسخ العمل — حدود، مسارات مقيّدة، دليل كامل.

القواعد المفروضة: كل تنفيذ داخل حدود الموارد والمهلة، البيئة مُنقّحة
بلا توكنات، والكتابة لا تخرج عن جذر نسخة العمل، والأصل لا يُلمس.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.org.sandbox import (
    RunResult,
    SandboxLimits,
    WorkspaceRunner,
    Worktree,
    runner_from_ops_policy,
)


@pytest.fixture()
def runner() -> WorkspaceRunner:
    return WorkspaceRunner(SandboxLimits(timeout_s=20, mem_mb=256, cpu_s=20,
                                         allow_process=True))


class TestRunner:
    def test_process_execution_is_not_the_default(self, tmp_path: Path) -> None:
        runner = WorkspaceRunner(SandboxLimits(timeout_s=5))
        result = runner.run(["python3", "-c", "print('unsafe')"], tmp_path)
        assert result.returncode == -3
        assert result.isolation == "none"
        assert "container isolation required" in result.stderr

    def test_container_execution_maps_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.org import sandbox

        called: dict[str, object] = {}

        def fake_container(command: list[str], workspace: Path, **kwargs: object) -> dict:
            called["command"] = command
            called.update(kwargs)
            return {
                "ok": True,
                "exit_code": 0,
                "timeout": False,
                "stdout": "safe",
                "stderr": "",
            }

        monkeypatch.setattr(
            "src.coder.container_sandbox.run_in_container",
            fake_container,
        )
        limits = SandboxLimits(
            timeout_s=7,
            container_image="registry.example/runner@sha256:" + "a" * 64,
            container_enabled=True,
            container_approved=True,
        )
        result = sandbox.WorkspaceRunner(limits).run(["python", "-V"], tmp_path)
        assert result.returncode == 0
        assert result.isolation == "container"
        assert result.stdout == "safe"
        assert called["enabled"] is True
        assert called["approved"] is True

    def test_simple_run(self, runner: WorkspaceRunner) -> None:
        result = runner.run([sys.executable, "-c", "print('hey')"], Path("."))
        assert result.returncode == 0 and "hey" in result.stdout

    def test_run_python_probe(self, runner: WorkspaceRunner) -> None:
        result = runner.run_python("print(40 + 2)")
        assert result.returncode == 0 and "42" in result.stdout

    def test_timeout_produces_evidence(self) -> None:
        tight = WorkspaceRunner(SandboxLimits(timeout_s=1, mem_mb=256,
                                              cpu_s=20, allow_process=True))
        result = tight.run_python("import time; time.sleep(5)")
        assert result.timed_out is True
        detail = result.to_detail()
        assert detail["timed_out"] is True

    def test_summary_deterministic_shape(self, runner: WorkspaceRunner) -> None:
        result = runner.run_python("print('x')")
        assert "→ رمز" in result.summary() or "→ مهلة" in result.summary()

    def test_env_sanitized(
        self, runner: WorkspaceRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """بيئة العملية الابن بلا توكنات موروثة."""
        import os
        monkeypatch.setenv("ORG_TEST_SECRET_TOKEN", "s3cr3t")
        result = runner.run_python(
            "import os; print('ORG_TEST_SECRET_TOKEN' in os.environ)")
        assert result.returncode == 0
        assert "False" in result.stdout

    @pytest.mark.skipif(os.name != "nt", reason="Windows runtime environment")
    def test_env_preserves_windows_runtime_environment(
        self, runner: WorkspaceRunner
    ) -> None:
        result = runner.run_python("import asyncio; print('ok')")
        assert result.returncode == 0 and "ok" in result.stdout

    def test_extra_env_rejects_sensitive_values(self, runner: WorkspaceRunner) -> None:
        with pytest.raises(ValueError, match="sensitive environment variable"):
            runner.run(
                ["python3", "-c", "pass"],
                Path("."),
                extra_env={"ORG_API_KEY": "must-not-be-forwarded"},
            )

    def test_extra_env_allows_non_sensitive_names_with_sensitive_substrings(
        self,
    ) -> None:
        from src.org.sandbox import _sanitized_env

        assert _sanitized_env({"ORG_MONKEY_PATCH": "1"})["ORG_MONKEY_PATCH"] == "1"

    def test_extra_env_cannot_override_sandbox_basics(
        self, runner: WorkspaceRunner
    ) -> None:
        for key in ("PATH", "path"):
            with pytest.raises(ValueError, match="cannot be overridden"):
                runner.run(
                    ["python3", "-c", "pass"],
                    Path("."),
                    extra_env={key: "attacker-controlled"},
                )

    def test_memory_limit_enforced(self) -> None:
        if os.name == "nt":
            pytest.skip("RLIMIT_AS is unavailable on Windows")
        tight = WorkspaceRunner(SandboxLimits(timeout_s=20, mem_mb=64,
                                              cpu_s=20, allow_process=True))
        result = tight.run_python("x = 'a' * (200 * 1024 * 1024)")
        assert result.returncode != 0


class TestWorktree:
    @pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
    def test_whole_copy_rejects_directory_junction(self, tmp_path: Path) -> None:
        source = tmp_path / "repo"
        outside = tmp_path / "outside"
        source.mkdir()
        outside.mkdir()
        (outside / "sentinel.txt").write_text("outside\n", encoding="utf-8")
        junction = source / "linked"

        created = subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            pytest.skip(f"could not create directory junction: {created.stderr}")

        with pytest.raises(ValueError, match="الرابط الرمزي"):
            Worktree.from_source(source, whole=True)

    def test_from_source_copies_files(self, tmp_path: Path) -> None:
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "m.py").write_text("x = 1\n", encoding="utf-8")
        wt = Worktree.from_source(tmp_path, files=["pkg/m.py"])
        try:
            assert wt.read("pkg/m.py") == "x = 1\n"
        finally:
            wt.cleanup()

    def test_from_source_rejects_paths_outside_source(self, tmp_path: Path) -> None:
        source = tmp_path / "repo"
        source.mkdir()
        (tmp_path / "secret.txt").write_text("secret\n", encoding="utf-8")

        with pytest.raises(ValueError, match="خارج الجذر"):
            Worktree.from_source(source, files=["../secret.txt"])

    def test_from_source_rejects_symlinks(self, tmp_path: Path) -> None:
        source = tmp_path / "repo"
        source.mkdir()
        secret = tmp_path / "secret.txt"
        secret.write_text("secret\n", encoding="utf-8")
        (source / "leak.txt").symlink_to(secret)

        with pytest.raises(ValueError, match="الرابط الرمزي"):
            Worktree.from_source(source, files=["leak.txt"])
        with pytest.raises(ValueError, match="الرابط الرمزي"):
            Worktree.from_source(source, whole=True)

    def test_write_and_path_escape_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("1\n", encoding="utf-8")
        wt = Worktree.from_source(tmp_path, files=["a.py"])
        try:
            wt.write("sub/new.py", "x = 2\n")
            assert wt.read("sub/new.py") == "x = 2\n"
            with pytest.raises(ValueError, match="خارج"):
                wt.write("../escape.py", "bad")
        finally:
            wt.cleanup()

    def test_original_untouched(self, tmp_path: Path) -> None:
        original = tmp_path / "m.py"
        original.write_text("original\n", encoding="utf-8")
        wt = Worktree.from_source(tmp_path, files=["m.py"])
        try:
            wt.write("m.py", "changed\n")
            assert original.read_text(encoding="utf-8") == "original\n"
        finally:
            wt.cleanup()

    def test_apply_changes(self, tmp_path: Path) -> None:
        (tmp_path / "m.py").write_text("old\n", encoding="utf-8")
        wt = Worktree.from_source(tmp_path, files=["m.py"])
        try:
            applied = wt.apply_changes([
                {"path": "m.py", "content": "new\n"},
                {"path": "extra.py", "content": "e = 1\n"},
            ])
            # ترتيب التطبيق يتبع ترتيب الإدخال لا الفرز
            assert applied == ["m.py", "extra.py"]
        finally:
            wt.cleanup()

    def test_whole_copy_skips_pycache(self, tmp_path: Path) -> None:
        (tmp_path / "__pycache__").mkdir()
        (tmp_path / "__pycache__" / "junk.pyc").write_bytes(b"junk")
        (tmp_path / "main.py").write_text("print('ok')\n", encoding="utf-8")
        wt = Worktree.from_source(tmp_path, whole=True)
        try:
            assert (wt.root / "main.py").exists()
            assert not (wt.root / "__pycache__").exists()
        finally:
            wt.cleanup()


class TestOpsPolicyAdapter:
    def test_runner_from_ops_policy(self) -> None:
        """دمج الموجتين: سياسة العزل التشغيلية تُقرأ لا تُخترع."""

        class FakePolicy:
            cpu_seconds = 7
            memory_bytes = 256 * 1024 * 1024
            timeout_sec = 45
            network = "none"
            container_runner = None

        runner = runner_from_ops_policy(FakePolicy())
        assert runner.limits.timeout_s == 45
        assert runner.limits.mem_mb == 256
        assert runner.limits.cpu_s == 7
        assert runner.limits.network is False
        assert runner.limits.container_runner == ""

    def test_container_runner_hook_is_rejected(self) -> None:
        class PolicyWithContainer:
            cpu_seconds = 5
            memory_bytes = 512 * 1024 * 1024
            timeout_sec = 30
            network = "none"

            @staticmethod
            def container_runner(code: str, name: str) -> dict:
                return {}

        with pytest.raises(NotImplementedError, match="container_runner"):
            runner_from_ops_policy(PolicyWithContainer())

    def test_container_label_cannot_be_set_without_container_execution(self) -> None:
        with pytest.raises(NotImplementedError, match="container execution"):
            SandboxLimits(container_runner="container")


class TestRunResultEvidence:
    def test_to_detail_shape(self, runner: WorkspaceRunner) -> None:
        result: RunResult = runner.run_python("print('ok')")
        detail = result.to_detail()
        for key in ("command", "returncode", "timed_out", "duration_ms",
                    "isolation", "stdout", "stderr"):
            assert key in detail
