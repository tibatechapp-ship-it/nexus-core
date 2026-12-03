"""العزل التنفيذي — تشغيل اختبارات وأوامر المستودع داخل حدود صارمة.

القواعد المعلنة (نفس سياسة الطبقة التشغيلية ``src.ops.verdict``):

* **الحالة الآمنة الافتراضية**: التنفيذ الحُجري غير مسموح. لا يعمل الأمر
  إلا عبر حاوية جذرية بلا شبكة بإعداد صريح وموثق ومصفوفة غير قابلة للتغيير.
* **طلب العملية المحلية**: يحتاج ``allow_process=True`` صراحةً؛ هذا وضع
  اختبار متعمد ولا يُعد عزلًا آمنًا للكود غير الموثوق.
* **لا تدمير للمستودع الأصلي**: الاختبارات تعمل على **نسخة عمل
  مستقلة** من الملفات المتأثرة — الأصل للقراءة فقط افتراضيًا.
* **كل تنفيذ ينتج دليلًا**: ``RunResult`` يحمل الأمر والرمز والمخرجات
  والزمن — قابل للتخزين كدليل ``test_result`` أو ``replay``.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import time
try:
    import resource
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

__all__ = ["RunResult", "SandboxLimits", "WorkspaceRunner"]

#: مفاتيح البيئة التي لا تُورَّث للعملية المعزولة أبدًا.
_STRIPPED_ENV_KEYS = ("token", "secret", "key", "password", "credential")


@dataclass(frozen=True)
class SandboxLimits:
    """حدود العزل المعلنة — نفس قيم السياسة التشغيلية افتراضيًا."""

    timeout_s: int = 120
    mem_mb: int = 512
    cpu_s: int = 60
    network: bool = False  # إعداد معلن فقط؛ مشغّل العملية لا يحجب الشبكة
    container_runner: str = ""   # قيمة قديمة؛ غير الفارغ مرفوض لأن الحاويات غير مدعومة
    container_image: str = ""
    container_enabled: bool = False
    container_approved: bool = False
    allow_process: bool = False

    def __post_init__(self) -> None:
        if self.container_runner:
            raise NotImplementedError(
                "WorkspaceRunner does not implement container execution"
            )
        if self.allow_process and (
            self.container_image or self.container_enabled or self.container_approved
        ):
            raise ValueError("host process mode cannot be combined with container isolation")


@dataclass(frozen=True)
class RunResult:
    """نتيجة تنفيذ معزول — دليل كامل قابل للتخزين."""

    command: list[str]
    returncode: int
    stdout: str
    stderr: str
    duration_ms: float
    timed_out: bool = False
    isolation: str = "process"
    cwd_label: str = ""

    def summary(self) -> str:
        """سطر ملخص حتمي للدليل."""
        state = "مهلة" if self.timed_out else f"رمز {self.returncode}"
        return f"{self.command[:1]} → {state} في {self.duration_ms:.0f}ms"

    def to_detail(self) -> dict[str, Any]:
        """تفصيل الدليل للمخزن — مخرجات مقصوصة بسقف معلن."""
        cap = 8000
        return {
            "command": self.command,
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "duration_ms": round(self.duration_ms, 2),
            "isolation": self.isolation,
            "cwd_label": self.cwd_label,
            "stdout": self.stdout[:cap],
            "stderr": self.stderr[:cap],
        }


def _preexec_limits(limits: SandboxLimits) -> None:
    """تطبيق حدود الموارد في العملية الابن فقط."""
    if resource is None:
        return
    try:
        mem = limits.mem_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_s, limits.cpu_s + 1))
    except (ValueError, OSError):  # pragma: no cover — بيئات بلا rlimit
        pass


def _sanitized_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """بيئة مُنقّحة — لا مفتاح ولا سر ولا توكن موروث."""
    clean = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": tempfile.gettempdir(),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
    }
    if os.name == "nt":
        clean.update({key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR")
                      if os.environ.get(key)})
    for k, v in (extra or {}).items():
        key_parts = set(k.casefold().replace("-", "_").split("_"))
        if key_parts.intersection(_STRIPPED_ENV_KEYS):
            raise ValueError(f"sensitive environment variable is not allowed: {k}")
        if k.upper() in clean:
            raise ValueError(f"sandbox environment variable cannot be overridden: {k}")
        clean[k] = v
    return clean


class WorkspaceRunner:
    """مُشغّل أوامر معزول على مجلد عمل — أساس قسم الجودة والتحقق."""

    def __init__(self, limits: SandboxLimits | None = None) -> None:
        self.limits = limits or SandboxLimits()

    def run(self, command: list[str], workspace: Path,
            extra_env: dict[str, str] | None = None) -> RunResult:
        """تنفيذ أمر داخل مجلد عمل معزول بحدود المعلنة."""
        t0 = time.time()
        timed_out = False
        if not self.limits.allow_process:
            from src.coder.container_sandbox import (
                ContainerSandboxError,
                run_in_container,
            )

            image = self.limits.container_image or os.environ.get(
                "NEXUS_CONTAINER_IMAGE", ""
            )
            enabled = self.limits.container_enabled or (
                os.environ.get("NEXUS_ENABLE_CONTAINER_SANDBOX") == "1"
            )
            if not image or not enabled or not self.limits.container_approved:
                duration = (time.time() - t0) * 1000.0
                return RunResult(
                    command=command,
                    returncode=-3,
                    stdout="",
                    stderr="container isolation required; missing pinned image, opt-in, or approval",
                    duration_ms=duration,
                    timed_out=False,
                    isolation="none",
                    cwd_label=workspace.name,
                )
            try:
                result = run_in_container(
                    command,
                    workspace,
                    image=image,
                    enabled=True,
                    approved=True,
                    timeout=self.limits.timeout_s,
                    memory=f"{min(16384, max(128, self.limits.mem_mb))}m",
                    cpus=str(min(8, max(1, (self.limits.cpu_s + 29) // 30))),
                )
            except (ContainerSandboxError, OSError, RuntimeError) as exc:
                duration = (time.time() - t0) * 1000.0
                return RunResult(
                    command=command,
                    returncode=-3,
                    stdout="",
                    stderr=f"container isolation unavailable: {exc}",
                    duration_ms=duration,
                    timed_out=False,
                    isolation="none",
                    cwd_label=workspace.name,
                )
            duration = (time.time() - t0) * 1000.0
            timed_out = bool(result.get("timeout"))
            exit_code = result.get("exit_code")
            if not isinstance(exit_code, int):
                exit_code = 0 if result.get("ok") is True else -3
            return RunResult(
                command=command,
                returncode=-1 if timed_out else exit_code,
                stdout=str(result.get("stdout", "")),
                stderr=str(result.get("stderr", "")),
                duration_ms=duration,
                timed_out=timed_out,
                isolation="container",
                cwd_label=workspace.name,
            )
        try:
            run_kwargs: dict[str, Any] = {}
            if os.name != "nt" and resource is not None:
                run_kwargs["preexec_fn"] = lambda: _preexec_limits(self.limits)
            proc = subprocess.run(
                command,
                cwd=str(workspace),
                env=_sanitized_env(extra_env),
                capture_output=True,
                text=True,
                timeout=self.limits.timeout_s,
                check=False,
                **run_kwargs,
            )
            returncode, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            returncode = -1
            stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
        except FileNotFoundError as exc:
            # أمر غير موجود — دليل فشل صريح لا استثناء يُسقط المُشغّل
            returncode = -2
            stdout, stderr = "", f"أمر غير موجود: {exc.filename}"
        duration = (time.time() - t0) * 1000.0
        isolation = "process"
        return RunResult(
            command=command, returncode=returncode, stdout=stdout,
            stderr=stderr, duration_ms=duration, timed_out=timed_out,
            isolation=isolation, cwd_label=workspace.name,
        )

    def run_python_tests(self, workspace: Path, *,
                         target: str = "") -> RunResult:
        """تشغيل اختبارات pytest داخل نسخة العمل المعزولة."""
        cmd = [sys.executable, "-m", "pytest", "-q", "--no-header"]
        if target:
            cmd.append(target)
        return self.run(cmd, workspace)

    def run_python(self, code: str) -> RunResult:
        """تشغيل مقتطف Python معزول (مسبار تحقق) — بلا مجلد مستودع."""
        with tempfile.TemporaryDirectory(prefix="org-probe-") as tmp:
            script = Path(tmp) / "probe.py"
            script.write_text(code, encoding="utf-8")
            return self.run([sys.executable, "probe.py"], Path(tmp))


@dataclass
class Worktree:
    """نسخة عمل مستقلة من ملفات المستودع — الأصل للقراءة لا للتخريب.

    تُنسخ الملفات المتأثرة فقط (أو المجلد المعلن) إلى مجلد مؤقت؛
    الرقعة تُطبَّق هنا والاختبارات تُشغَّل هنا، والأصل لا يُلمس.
    """

    root: Path
    _owned: bool = field(default=False, repr=False)

    @classmethod
    def from_source(cls, source: Path, files: list[str] | None = None,
                    whole: bool = False) -> "Worktree":
        """نسخ ملفات/مجلدات معلنة من المصدر إلى مجلد مؤقت مملوك."""
        tmp = Path(tempfile.mkdtemp(prefix="org-worktree-"))
        wt = cls(root=tmp)
        wt._owned = True
        src = Path(source).resolve()
        try:
            if whole:
                for item in sorted(src.iterdir()):
                    if item.name in (".git", "__pycache__", ".venv", "node_modules"):
                        continue
                    target = tmp / item.name
                    if item.is_dir():
                        _copy_tree(item, target)
                    else:
                        _copy_file(item, target)
            else:
                for rel in files or []:
                    src_file = _source_file(src, rel)
                    if not src_file.is_file():
                        continue
                    dst = tmp / rel.replace("\\", "/")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    _copy_file(src_file, dst)
        except BaseException:
            wt.cleanup()
            raise
        return wt

    def write(self, rel_path: str, content: str) -> None:
        """كتابة ملف داخل نسخة العمل — المسار مقيد داخل الجذر."""
        target = (self.root / rel_path).resolve()
        if self.root.resolve() not in target.parents:
            raise ValueError(f"مسار خارج نسخة العمل مرفوض: {rel_path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def read(self, rel_path: str) -> str:
        target = (self.root / rel_path).resolve()
        if self.root.resolve() not in target.parents:
            raise ValueError(f"مسار خارج نسخة العمل مرفوض: {rel_path}")
        return target.read_text(encoding="utf-8")

    def apply_changes(self, changes: list[dict[str, str]]) -> list[str]:
        """تطبيق ملفات مُعدَّلة من وكيل التطوير — يعيد قائمة المسارات."""
        applied: list[str] = []
        for change in changes:
            path = change.get("path", "")
            content = change.get("content", "")
            if not path or not isinstance(content, str):
                continue
            self.write(path, content)
            applied.append(path)
        return applied

    def cleanup(self) -> None:
        """حذف نسخة العمل المؤقتة — آمن لأنها مملوكة حتميًا."""
        if self._owned and self.root.exists():
            import shutil
            shutil.rmtree(self.root, ignore_errors=True)


def _is_link_or_reparse_point(path: Path) -> bool:
    """Fail closed for symlinks and Windows reparse points."""
    try:
        if path.is_symlink():
            return True
        if os.name == "nt":
            attributes = getattr(path.lstat(), "st_file_attributes", 0)
            reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            return bool(attributes & reparse_point)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        raise ValueError(f"تعذر التحقق من الرابط أو نقطة إعادة التحليل: {path}")


def _copy_tree(src: Path, dst: Path) -> None:
    """نسخ شجرة مجلدات مع تخطي مخلفات التشغيل."""
    if _is_link_or_reparse_point(src):
        raise ValueError(f"نسخ الرابط الرمزي مرفوض: {src}")
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        if item.name in ("__pycache__", ".git", ".venv", "node_modules"):
            continue
        target = dst / item.name
        if item.is_dir():
            _copy_tree(item, target)
        else:
            _copy_file(item, target)


def _copy_file(src: Path, dst: Path) -> None:
    if _is_link_or_reparse_point(src):
        raise ValueError(f"نسخ الرابط الرمزي مرفوض: {src}")
    dst.write_bytes(src.read_bytes())


def _source_file(root: Path, relative: str) -> Path:
    normalized = relative.replace("\\", "/")
    rel_path = Path(normalized)
    if (
        not normalized
        or rel_path.is_absolute()
        or PureWindowsPath(normalized).drive
        or ".." in rel_path.parts
    ):
        raise ValueError(f"مسار مصدر خارج الجذر مرفوض: {relative}")

    candidate = root / rel_path
    current = root
    for part in rel_path.parts:
        current /= part
        if _is_link_or_reparse_point(current):
            raise ValueError(f"نسخ الرابط الرمزي مرفوض: {relative}")
    if root not in candidate.resolve().parents:
        raise ValueError(f"مسار مصدر خارج الجذر مرفوض: {relative}")
    return candidate


def runner_from_ops_policy(policy: Any) -> WorkspaceRunner:
    """بناء مُشغّل من سياسة العزل التشغيلية المعلنة (دمج الموجتين).

    يقرأ حدود الموارد من ``SandboxPolicy``. لا يطبق مشغّل العملية عزل
    الشبكة أو الحاويات؛ لذلك يرفض سياسة تتضمن ``container_runner`` بدلاً
    من الادعاء أن التنفيذ جرى داخل حاوية.
    """
    timeout = int(getattr(policy, "timeout_sec", 120) or 120)
    container = getattr(policy, "container_runner", None)
    if container is not None:
        raise NotImplementedError(
            "WorkspaceRunner does not implement the configured container_runner"
        )
    limits = SandboxLimits(
        timeout_s=timeout,
        mem_mb=int(getattr(policy, "memory_bytes", 512 * 1024 * 1024)
                   // (1024 * 1024)) or 512,
        cpu_s=max(1, int(getattr(policy, "cpu_seconds", timeout) or timeout)),
        network=str(getattr(policy, "network", "none")) != "none",
    )
    return WorkspaceRunner(limits)
