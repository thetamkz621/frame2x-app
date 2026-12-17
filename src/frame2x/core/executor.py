"""Execution primitives shared by node executors.

This module knows how to run external programs safely (streaming logs,
cooperative cancellation, process-tree termination) and nothing about video
processing itself.
"""

from __future__ import annotations

import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .i18n import tr

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[float | None], None]


@dataclass(frozen=True)
class PreviewStream:
    """Ephemeral location of frames an executor is producing.

    A stream is a hint for the GUI only. It is never an output value, is never
    serialized, and cannot be consumed by downstream nodes. ``revision``
    changes whenever an executor starts a new stage such as the next RIFE pass.
    """

    node_id: str
    operation_id: str
    kind: str
    directory: Path
    expected_count: int | None = None
    stage: str = ""
    fps: float = 0.0
    revision: int = 0


PreviewCallback = Callable[[PreviewStream], None]


class ExecutionError(RuntimeError):
    """A node failed for an expected, reportable reason."""


class NodeCancelled(Exception):
    """Raised inside an executor after a cancellation request."""


DEFAULT_CANCEL_TIMEOUT = 5.0


def cancel_timeout_seconds() -> float:
    """Configured grace period before an external process is killed."""
    raw = os.environ.get("FRAME2X_CANCEL_TIMEOUT")
    if raw is not None and raw.strip():
        try:
            value = float(raw)
        except ValueError:
            return DEFAULT_CANCEL_TIMEOUT
        if value > 0:
            return value
    return DEFAULT_CANCEL_TIMEOUT


class NodeExecutor:
    """Base class for node executors.

    Executors are stateless: a fresh instance is used for every node run.
    Set gpu = True for nodes that must not run concurrently on one GPU.
    """

    gpu = False

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        raise NotImplementedError


@dataclass
class ProcessResult:
    returncode: int
    lines: list[str]

    @property
    def tail(self) -> str:
        return "\n".join(self.lines[-30:])


def quote_command(cmd: Iterable[str]) -> str:
    parts = [str(part) for part in cmd]
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    return " ".join(shlex.quote(part) for part in parts)


class ExecutionContext:
    """Per-node execution context: paths, cancellation and reporting."""

    def __init__(
        self,
        node_id: str,
        label: str,
        work_dir: Path,
        workspace: Path,
        cancel_event: threading.Event,
        log: LogCallback,
        progress: ProgressCallback,
        progress_detail: Callable[[str], None] | None = None,
        cancel_timeout: float | None = None,
        preview: PreviewCallback | None = None,
    ) -> None:
        self.node_id = node_id
        self.label = label
        self.work_dir = Path(work_dir)
        self.workspace = Path(workspace)
        self.cancel_event = cancel_event
        self._log = log
        self._progress = progress
        self._progress_detail = progress_detail
        self._preview = preview
        self._preview_operation = uuid.uuid4().hex
        self._preview_revision = 0
        self.cancel_timeout = (
            cancel_timeout_seconds() if cancel_timeout is None else max(0.01, float(cancel_timeout))
        )
        self.work_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- reporting
    def log(self, message: str) -> None:
        self._log(str(message))

    def progress(self, value: float | None, detail: str | None = None) -> None:
        if value is None:
            self._progress(None)
        else:
            self._progress(max(0.0, min(1.0, float(value))))
        if detail is not None and self._progress_detail is not None:
            self._progress_detail(str(detail))

    def preview_stream(
        self,
        kind: str,
        directory: str | Path,
        *,
        expected_count: int | None = None,
        stage: str = "",
        fps: float = 0.0,
    ) -> None:
        """Publish an ephemeral frame directory for in-progress GUI previews.

        Preview publication is best-effort and deliberately isolated from the
        execution result: a broken or unavailable preview consumer must never
        fail a node run.
        """
        if kind not in {"images", "frames"}:
            return
        path = Path(directory).expanduser().resolve()
        self._preview_revision += 1
        stream = PreviewStream(
            node_id=self.node_id,
            operation_id=self._preview_operation,
            kind=kind,
            directory=path,
            expected_count=(
                max(0, int(expected_count)) if expected_count is not None else None
            ),
            stage=str(stage or ""),
            fps=max(0.0, float(fps or 0.0)),
            revision=self._preview_revision,
        )
        if self._preview is None:
            return
        try:
            self._preview(stream)
        except Exception:  # noqa: BLE001, S110 - preview is advisory only
            pass

    # ------------------------------------------------------------ cancellation
    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise NodeCancelled()

    # ---------------------------------------------------------------- paths
    def resolve(self, value: str | Path) -> Path:
        path = Path(str(value)).expanduser()
        if not path.is_absolute():
            path = self.workspace / path
        return path.resolve()

    def fresh_dir(self, name: str) -> Path:
        path = self.work_dir / name
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def subdir(self, name: str) -> Path:
        path = self.work_dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path


def _terminate_process(proc: subprocess.Popen, timeout: float = 5.0) -> bool:
    if proc.poll() is not None:
        return False
    try:
        if os.name == "nt":  # pragma: no cover - exercised on Windows
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            proc.terminate()
        except OSError:
            return False
    try:
        proc.wait(timeout=max(0.01, float(timeout)))
        return False
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name == "nt":  # pragma: no cover
            proc.kill()
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass
    return True


def run_process(
    cmd: list[str],
    ctx: ExecutionContext,
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    on_line: Callable[[str], None] | None = None,
    log_filter: Callable[[str], bool] | None = None,
    log_command: bool = True,
) -> ProcessResult:
    """Run a command, stream its combined output and support cancellation."""
    ctx.check_cancel()
    if log_command:
        ctx.log("$ " + quote_command(cmd))
    popen_kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
        "cwd": str(cwd) if cwd else None,
        "env": env,
    }
    if os.name == "nt":  # pragma: no cover - exercised on Windows
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except OSError as exc:
        raise ExecutionError(tr("无法启动外部程序: {}", exc)) from exc

    lines: list[str] = []
    output_queue: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                output_queue.put(raw.rstrip("\r\n"))
        finally:
            output_queue.put(None)

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()
    cancelled = False
    while True:
        if ctx.cancelled and proc.poll() is None:
            cancelled = True
            ctx.log(tr("正在终止外部程序…"))
            forced = _terminate_process(proc, ctx.cancel_timeout)
            if forced:
                ctx.log(
                    tr(
                        "外部程序未在 {} 秒内退出，已强制终止",
                        ctx.cancel_timeout,
                    )
                )
        try:
            line = output_queue.get(timeout=0.1)
        except queue.Empty:
            if proc.poll() is not None and not reader_thread.is_alive():
                break
            continue
        if line is None:
            break
        if line.strip():
            lines.append(line)
            if log_filter is None or not log_filter(line):
                ctx.log(line)
            if on_line is not None:
                try:
                    on_line(line)
                except Exception:  # noqa: BLE001, S110 - a broken progress parser must not fail the run
                    pass
    try:
        returncode = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover - defensive
        _terminate_process(proc, ctx.cancel_timeout)
        returncode = proc.wait()
    reader_thread.join(timeout=2)
    if cancelled or ctx.cancelled:
        raise NodeCancelled()
    return ProcessResult(returncode=returncode, lines=lines)


class NcnnProgress:
    """Parse ncnn -v per-frame "done" lines into 0..1 progress."""

    @classmethod
    def is_frame_line(cls, line: str) -> bool:
        # TNTwise's rife-ncnn-vulkan fork will append `(q - {quality_present}%)`
        # Temporary fix
        return line.rstrip().endswith((" done", "%)"))

    def __init__(
        self,
        ctx: ExecutionContext,
        total_frames: int | None,
        *,
        base: float = 0.0,
        span: float = 1.0,
        describe: Callable[[int, int], str] | None = None,
    ) -> None:
        self.ctx = ctx
        self.total = int(total_frames) if total_frames else 0
        self.base = float(base)
        self.span = float(span)
        self.describe = describe
        self.done = 0

    def __call__(self, line: str) -> None:
        if not self.total or not self.is_frame_line(line):
            return
        self.done += 1
        value = self.base + self.span * min(1.0, self.done / self.total)
        detail = self.describe(self.done, self.total) if self.describe else None
        self.ctx.progress(min(0.99, value), detail)


class FFmpegProgress:
    """Parse ffmpeg -progress key=value output into 0..1 progress."""

    _LINE_RE = re.compile(r"^[a-z0-9_]+=")

    @classmethod
    def is_progress_line(cls, line: str) -> bool:
        return bool(cls._LINE_RE.match(line))

    def __init__(
        self,
        ctx: ExecutionContext,
        total_frames: int | None,
        *,
        base: float = 0.0,
        span: float = 1.0,
    ) -> None:
        self.ctx = ctx
        self.total = int(total_frames) if total_frames else 0
        self.base = max(0.0, min(1.0, float(base)))
        self.span = max(0.0, min(1.0 - self.base, float(span)))

    def __call__(self, line: str) -> None:
        if not self.total or not line.startswith("frame="):
            return
        try:
            frame = int(line.split("=", 1)[1].strip())
        except (ValueError, IndexError):
            return
        self.ctx.progress(min(1.0, self.base + self.span * frame / self.total))
