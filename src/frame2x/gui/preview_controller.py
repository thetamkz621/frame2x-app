"""Resolve preview sources and maintain transient in-progress preview streams."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from ..core.data_types import DATA_TYPES
from ..core.executor import PreviewStream
from ..core.graph import NodeInstance
from ..core.groups import resolve_group_output
from ..core.image_queue import ImageQueueIssue, inspect_image_queue, issue_label
from ..core.media_formats import IMAGE_EXTENSIONS
from ..core.pseudo import PSEUDO_NODE_TYPE
from ..core.source_inputs import (
    frame_sequence_source_settings,
    image_input_paths,
    video_source_path,
)
from . import node_text
from .canvas import NodeCanvas
from .node_item import NodeItem
from .preview import PreviewPanel

SOURCE_NODE_TYPES = frozenset({"video_source", "frame_sequence_source", "image_input"})
PREVIEW_KINDS = frozenset({"video", "frames", "images"})


@dataclass(frozen=True)
class SourcePreviewData:
    """Result of resolving an input node's current parameters off the UI thread."""

    kind: str = "message"
    paths: tuple[Path, ...] = ()
    fps: float = 0.0
    detail: str = ""
    message: str = ""
    error: bool = False
    skipped: int = 0


@dataclass(frozen=True)
class StreamScan:
    stream: PreviewStream
    paths: tuple[Path, ...]


class _TaskWorker(QObject):
    """A single background task slot that keeps only the newest pending job."""

    completed = Signal(int, object, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._condition = threading.Condition()
        self._pending: tuple[int, object] | None = None
        self._stop = False
        self._thread = threading.Thread(
            target=self._loop, name="frame2x-preview-task", daemon=True
        )
        self._thread.start()

    def submit(self, token: int, task) -> None:
        with self._condition:
            if self._stop:
                return
            self._pending = (token, task)
            self._condition.notify()

    def close(self) -> None:
        """Stop accepting work and let the daemon exit after its current scan."""
        with self._condition:
            self._stop = True
            self._pending = None
            self._condition.notify_all()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=0.3)

    def _loop(self) -> None:
        while True:
            with self._condition:
                while self._pending is None and not self._stop:
                    self._condition.wait()
                if self._stop:
                    return
                token, task = self._pending
                self._pending = None
            try:
                result = task()
                error = ""
            except Exception as exc:  # noqa: BLE001 - preview failures stay local
                result = None
                error = str(exc) or type(exc).__name__
            self.completed.emit(token, result, error)


class _StableFileScanner:
    """Expose files only after their size and mtime survive two scans.

    Processing directories are append-only, so known stable files are never
    stat'ed or sorted again.  Large 4K sequences can contain tens of thousands
    of frames; re-walking and re-sorting the whole directory every poll made
    the preview compete with the encoder while producing no new information.
    """

    def __init__(self, hold_seconds: float = 0.16) -> None:
        self._hold_seconds = hold_seconds
        self._directory: Path | None = None
        self._paths_by_name: dict[str, Path] = {}
        self._pending: dict[Path, tuple[int, int, float]] = {}
        self._stable: list[Path] = []
        self._stable_set: set[Path] = set()
        self._ready_tuple: tuple[Path, ...] = ()

    def _reset(self, directory: Path | None = None) -> None:
        self._directory = directory
        self._paths_by_name.clear()
        self._pending.clear()
        self._stable.clear()
        self._stable_set.clear()
        self._ready_tuple = ()

    def scan(self, directory: Path, now: float | None = None) -> tuple[Path, ...]:
        timestamp = time.monotonic() if now is None else now
        directory = Path(directory)
        if self._directory != directory:
            self._reset(directory)
        known_present = 0
        present_names: list[str] = []
        new_paths: list[Path] = []
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    name = entry.name
                    if name in self._paths_by_name:
                        known_present += 1
                        present_names.append(name)
                        continue
                    if Path(name).suffix.lower() not in IMAGE_EXTENSIONS:
                        continue
                    try:
                        if not entry.is_file():
                            continue
                    except OSError:
                        continue
                    path = Path(entry.path)
                    self._paths_by_name[name] = path
                    present_names.append(name)
                    new_paths.append(path)
        except OSError:
            self._reset(directory)
            return ()

        old_known = len(self._paths_by_name) - len(new_paths)
        if known_present != old_known:
            # A file disappeared (or the directory was replaced). Rebuild once
            # so the incremental cache never displays stale paths.
            self._reset(directory)
            new_paths = []
            for name in present_names:
                path = directory / name
                self._paths_by_name[name] = path
                new_paths.append(path)

        pending_before = list(self._pending.items())
        for path in new_paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            self._pending[path] = (
                stat.st_size,
                stat.st_mtime_ns,
                timestamp,
            )

        newly_stable: list[Path] = []
        for path, previous in pending_before:
            try:
                stat = path.stat()
            except OSError:
                self._pending.pop(path, None)
                continue
            signature = (stat.st_size, stat.st_mtime_ns)
            if previous[:2] != signature:
                self._pending[path] = (signature[0], signature[1], timestamp)
                continue
            if timestamp - previous[2] >= self._hold_seconds:
                self._pending.pop(path, None)
                if path not in self._stable_set:
                    newly_stable.append(path)

        if newly_stable:
            from ..core.data import image_path_sort_key

            newly_stable.sort(key=image_path_sort_key)
            if (
                not self._stable
                or image_path_sort_key(self._stable[-1])
                <= image_path_sort_key(newly_stable[0])
            ):
                self._stable.extend(newly_stable)
            else:
                self._stable.extend(newly_stable)
                self._stable.sort(key=image_path_sort_key)
            self._stable_set.update(newly_stable)
            self._ready_tuple = tuple(self._stable)
        return self._ready_tuple


class PreviewStreamWatcher(QObject):
    """Poll a declared output directory and report changed stable frame lists."""

    updated = Signal(object)

    def __init__(self, parent=None, *, interval_ms: int = 220) -> None:
        super().__init__(parent)
        self._worker = _TaskWorker(self)
        self._worker.completed.connect(self._on_scan_complete)
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._request_scan)
        self._stream: PreviewStream | None = None
        self._scanner = _StableFileScanner()
        self._generation = 0
        self._last_paths: tuple[Path, ...] | None = None

    @property
    def stream(self) -> PreviewStream | None:
        return self._stream

    def start(self, stream: PreviewStream) -> None:
        if self._stream == stream:
            return
        self._stream = stream
        self._scanner = _StableFileScanner()
        self._last_paths = None
        self._generation += 1
        self._timer.start()
        self._request_scan()

    def stop(self) -> None:
        self._generation += 1
        self._stream = None
        self._last_paths = None
        self._timer.stop()

    def shutdown(self) -> None:
        self.stop()
        self._worker.close()

    def _request_scan(self) -> None:
        stream = self._stream
        if stream is None:
            return
        generation = self._generation
        scanner = self._scanner

        def task() -> StreamScan:
            return StreamScan(stream, scanner.scan(stream.directory))

        self._worker.submit(generation, task)

    def _on_scan_complete(self, generation: int, result, error: str) -> None:
        if error or generation != self._generation or not isinstance(result, StreamScan):
            return
        # The incremental scanner returns its cached tuple when nothing became
        # stable, so identity is enough and avoids comparing tens of thousands
        # of paths on the GUI thread on every poll.
        if result.paths is self._last_paths:
            return
        self._last_paths = result.paths
        self.updated.emit(result)


class PreviewController(QObject):
    """Decide what the preview dock should show for the current selection."""

    def __init__(
        self,
        canvas: NodeCanvas,
        panel: PreviewPanel,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.canvas = canvas
        self.panel = panel
        self._source_worker = _TaskWorker(self)
        self._source_worker.completed.connect(self._on_source_complete)
        self._source_timer = QTimer(self)
        self._source_timer.setSingleShot(True)
        self._source_timer.setInterval(140)
        self._source_timer.timeout.connect(self.refresh)
        self._source_token = 0
        self._watcher = PreviewStreamWatcher(self)
        self._watcher.updated.connect(self._on_stream_updated)
        self._streams: dict[str, PreviewStream] = {}
        self._stream_scans: dict[tuple[str, int], tuple[Path, ...]] = {}
        self._run_outputs: dict[str, dict] = {}
        self._current_output_ids: set[str] = set()
        self._result_graph: object | None = None
        self._running = False

    # ------------------------------------------------------------- lifecycle
    def refresh(self, *, delay_source: bool = False) -> None:
        self._source_timer.stop()
        if delay_source and self._selected_source_node() is not None:
            # Invalidate any in-flight lookup immediately. The old preview may
            # stay visible during the short debounce, but a late result from
            # the previous parameter value can no longer replace it.
            self._source_token += 1
            self._source_timer.start()
            return
        self._refresh_now()

    def retranslate_current(self) -> None:
        """Refresh preview chrome without resolving or reloading its media."""
        self.panel.retranslate_ui()

    def selected_is_live_source(self) -> bool:
        item = self._selected_single()
        return item is not None and item.node.type in SOURCE_NODE_TYPES

    def on_run_started(self) -> None:
        self._running = True
        self._streams.clear()
        self._stream_scans.clear()
        self._run_outputs.clear()
        self._current_output_ids.clear()
        self._result_graph = self.canvas.root_graph
        self._watcher.stop()
        self._refresh_now()

    def on_run_finished(self, outputs: dict[str, dict]) -> None:
        self._running = False
        self._streams.clear()
        self._stream_scans.clear()
        self._run_outputs.clear()
        self._watcher.stop()
        self._current_output_ids = set(outputs)
        self._result_graph = self.canvas.root_graph
        self._refresh_now()

    def on_node_output(self, node_id: str, outputs: dict) -> None:
        if not self._running:
            return
        self._run_outputs[node_id] = dict(outputs)
        # A scheduler output notification is always terminal for that node.
        # Drop its transient stream here so the final value wins regardless of
        # which queued Qt signal arrives first.
        stream = self._streams.pop(node_id, None)
        if stream is not None:
            self._stream_scans.pop((node_id, stream.operation_id), None)
            watched = self._watcher.stream
            if watched is not None and watched.node_id == node_id:
                self._watcher.stop()
        if self._output_matches_selection(node_id):
            self._refresh_now()

    def on_node_state(self, node_id: str, state: str) -> None:
        stream = self._streams.get(node_id)
        if stream is not None and state in {
            "succeeded",
            "cached",
            "replayed",
            "failed",
            "cancelled",
            "blocked",
            "skipped",
        }:
            self._streams.pop(node_id, None)
            self._stream_scans.pop((node_id, stream.operation_id), None)
            watched = self._watcher.stream
            if watched is not None and watched.node_id == node_id:
                self._watcher.stop()
            self._refresh_now()

    def on_preview_stream(self, stream: PreviewStream) -> None:
        self._streams[stream.node_id] = stream
        self._stream_scans.pop((stream.node_id, stream.operation_id), None)
        if self._selected_single() is not None:
            expanded, _node = self._selection_info()
            if expanded == stream.node_id:
                self._watcher.start(stream)
                self.panel.show_processing(
                    self._node_label(_node),
                    stream.kind,
                    (),
                    expected=stream.expected_count,
                    stage=stream.stage,
                    fps=self._stream_fps(stream),
                )

    def shutdown(self) -> None:
        self._source_timer.stop()
        self._watcher.shutdown()
        self._source_worker.close()
        self._source_token += 1
        self.panel.release_media()

    # ------------------------------------------------------------- selection
    def _selected_single(self) -> NodeItem | None:
        selected = [
            item
            for item in self.canvas.scene().selectedItems()
            if isinstance(item, NodeItem)
        ]
        return selected[0] if len(selected) == 1 else None

    def _selected_items(self) -> list[NodeItem]:
        return [
            item
            for item in self.canvas.scene().selectedItems()
            if isinstance(item, NodeItem)
        ]

    def _selection_info(self) -> tuple[str, NodeInstance] | tuple[None, None]:
        item = self._selected_single()
        if item is None:
            return None, None
        return self.canvas.expanded_node_id(item.node.id), item.node

    def _selected_source_node(self) -> NodeItem | None:
        item = self._selected_single()
        if item is not None and item.node.type in SOURCE_NODE_TYPES:
            return item
        return None

    def _node_label(self, node: NodeInstance | None) -> str:
        if node is None:
            return ""
        item = self.canvas.node_items.get(node.id)
        return node_text.translate(item.definition.label) if item is not None else node.type

    @staticmethod
    def _stream_fps(stream: PreviewStream) -> float:
        return float(stream.fps or 0.0)

    # ------------------------------------------------------------------ main
    def _refresh_now(self) -> None:
        self._source_token += 1
        selected = self._selected_items()
        if not selected:
            self._watcher.stop()
            self.panel.show_prompt()
            return
        if len(selected) > 1:
            self._watcher.stop()
            self.panel.show_message(self.tr("请选择一个节点以预览"))
            return

        item = selected[0]
        node = item.node
        expanded = self.canvas.expanded_node_id(node.id)
        label = node_text.translate(item.definition.label)

        stream = self._streams.get(expanded)
        if stream is not None:
            self._watcher.start(stream)
            paths = self._stream_scans.get(
                (stream.node_id, stream.operation_id), ()
            )
            self.panel.show_processing(
                label,
                stream.kind,
                paths,
                expected=stream.expected_count,
                stage=stream.stage,
                fps=self._stream_fps(stream),
            )
            return

        if node.type in SOURCE_NODE_TYPES:
            self._schedule_source_preview(item, expanded, label)
            return

        self._watcher.stop()
        outputs, used_output_ids = self._outputs_for(node, expanded)
        preview = self._pick_preview(outputs, item)
        if preview is None:
            self.panel.show_message(
                self.tr("运行该节点以显示预览")
                if self._has_previewable_output(item)
                else self.tr("该节点暂不支持预览")
            )
            return
        _kind, value = preview
        status, status_kind = self._output_status(node, expanded, used_output_ids)
        self._show_value(label, value, status=status, status_kind=status_kind)

    # ---------------------------------------------------------- source inputs
    def _schedule_source_preview(
        self, item: NodeItem, _expanded: str, label: str
    ) -> None:
        node = item.node
        token = self._source_token
        parameters = dict(node.parameters)
        variant = node.variant or ""
        workspace = self.canvas.workspace
        selected_video = None
        if node.type == "video_source" and variant == "queue":
            from .path_list_editor import PathListEditor

            editor = item.param_editor("paths")
            if isinstance(editor, PathListEditor):
                selected_video = editor.current_path()

        def task() -> SourcePreviewData:
            return self._resolve_source(
                node.type,
                parameters,
                variant,
                workspace,
                selected_video=selected_video,
            )

        self.panel.show_waiting(
            self.tr("正在准备即时预览…"),
            status=self.tr("即时预览"),
            status_kind="live",
        )
        self._source_worker.submit(token, task)

    def _resolve_source(
        self,
        node_type: str,
        parameters: dict,
        variant: str,
        workspace: Path,
        *,
        selected_video: Path | None = None,
    ) -> SourcePreviewData:
        if node_type == "video_source":
            if variant == "queue":
                path = selected_video
                if path is None:
                    return SourcePreviewData(
                        message=self.tr("选择队列项以预览视频")
                    )
            else:
                path = video_source_path(parameters, workspace)
            if path is None:
                return SourcePreviewData(
                    message=self.tr("选择视频文件后即可预览")
                )
            if not path.is_file():
                return SourcePreviewData(
                    message=self.tr("视频文件不存在"),
                    detail=str(path),
                    error=True,
                )
            return SourcePreviewData(
                kind="video", paths=(path,), detail=path.name
            )

        if node_type == "frame_sequence_source":
            directory, fps = frame_sequence_source_settings(parameters, workspace)
            if directory is None:
                return SourcePreviewData(
                    message=self.tr("选择帧序列目录后即可预览")
                )
            if not directory.is_dir():
                return SourcePreviewData(
                    message=self.tr("帧序列目录不存在"),
                    detail=str(directory),
                    error=True,
                )
            from ..core.data import scan_image_files

            paths = tuple(scan_image_files(directory))
            if not paths:
                return SourcePreviewData(
                    message=self.tr("目录中没有图像帧"), detail=str(directory)
                )
            return SourcePreviewData(
                kind="frames",
                paths=paths,
                fps=fps,
                detail=self.tr("{} 帧 · {:g} fps").format(len(paths), fps),
            )

        if node_type == "image_input":
            mode = variant or "single"
            if mode == "folder":
                raw = str(parameters.get("directory") or "").strip()
                if not raw:
                    return SourcePreviewData(
                        message=self.tr("选择或添加图片后即可预览")
                    )
                from ..core.data import resolve_path

                directory = resolve_path(raw, workspace)
                if not directory.is_dir():
                    return SourcePreviewData(
                        message=self.tr("图片目录不存在"),
                        detail=str(directory),
                        error=True,
                    )
            paths = image_input_paths(parameters, workspace, mode)
            if paths is None:
                return SourcePreviewData(
                    message=self.tr("未知的图片输入模式"), error=True
                )
            if not paths:
                if mode == "folder":
                    return SourcePreviewData(
                        message=self.tr("目录中没有图片"), detail=str(directory)
                    )
                return SourcePreviewData(
                    message=self.tr("选择或添加图片后即可预览")
                )

            skipped = 0
            if mode == "queue":
                entries = inspect_image_queue(paths)
                available = tuple(entry.path for entry in entries if entry.available)
                skipped = len(entries) - len(available)
                if entries and not available:
                    issue_counts: dict[ImageQueueIssue, int] = {}
                    for entry in entries:
                        if entry.issue is not None:
                            issue_counts[entry.issue] = (
                                issue_counts.get(entry.issue, 0) + 1
                            )
                    reasons = " · ".join(
                        f"{issue_label(issue)} × {count}"
                        for issue, count in issue_counts.items()
                    )
                    return SourcePreviewData(
                        message=self.tr("图片队列中没有可用的图片"),
                        detail=reasons,
                        error=True,
                    )
                paths = list(available)

            detail = self.tr("{} 张图片").format(len(paths))
            if mode == "folder":
                detail = self.tr("{} 张图片 · {}").format(
                    len(paths), directory.name
                )
            elif len(paths) == 1:
                detail = self.tr("{} · 1 张图片").format(paths[0].name)
            if skipped:
                detail = self.tr("{} 张可用图片 · 已跳过 {} 项").format(
                    len(paths), skipped
                )
            return SourcePreviewData(
                kind="images",
                paths=tuple(paths),
                detail=detail,
                skipped=skipped,
            )

        return SourcePreviewData(message=self.tr("该节点暂不支持预览"))

    def _on_source_complete(self, token: int, result, error: str) -> None:
        if token != self._source_token:
            return
        item = self._selected_source_node()
        if item is None:
            return
        label = node_text.translate(item.definition.label)
        if error or not isinstance(result, SourcePreviewData):
            self.panel.show_waiting(
                self.tr("无法生成即时预览"),
                status=self.tr("即时预览"),
                status_kind="error",
                detail=error,
            )
            return
        if result.kind == "message":
            self.panel.show_waiting(
                result.message,
                status=self.tr("即时预览"),
                status_kind="error" if result.error else "live",
                detail=result.detail,
            )
            return
        if result.kind == "video":
            self.panel.show_video_path(
                label,
                result.paths[0],
                result.detail,
                status=self.tr("即时预览"),
                status_kind="live",
            )
            return
        self.panel.show_image_paths(
            label,
            result.paths,
            result.detail,
            status=(
                self.tr("即时预览 · 跳过 {} 项").format(result.skipped)
                if result.skipped
                else self.tr("即时预览")
            ),
            status_kind="warning" if result.skipped else "live",
            fps=result.fps if result.kind == "frames" else 0.0,
        )

    # ----------------------------------------------------------------- outputs
    def _ensure_result_graph(self) -> None:
        if self._result_graph is self.canvas.root_graph:
            return
        self._result_graph = self.canvas.root_graph
        self._run_outputs.clear()
        self._current_output_ids.clear()
        self._streams.clear()
        self._stream_scans.clear()
        self._watcher.stop()

    def _value_for_id(self, node_id: str, port_id: str):
        outputs = self._run_outputs.get(node_id)
        if outputs is None:
            outputs = self.canvas.node_outputs.get(node_id) or {}
        return outputs.get(port_id)

    def _outputs_for(
        self, node: NodeInstance, expanded: str
    ) -> tuple[dict, set[str]]:
        self._ensure_result_graph()
        if node.type == PSEUDO_NODE_TYPE:
            return dict(self.canvas.available_outputs(node.id)), {node.id}
        direct = self._run_outputs.get(expanded)
        if direct is not None:
            return dict(direct), {expanded}
        graph = self.canvas.root_graph
        group = graph.groups.get(node.type)
        if group is not None:
            outputs: dict = {}
            source_ids: set[str] = set()
            for port in group.outputs:
                target = resolve_group_output(graph, expanded, group, port.id)
                if target is None:
                    continue
                source_id, source_port = target
                value = self._value_for_id(source_id, source_port)
                if value is not None:
                    outputs[port.id] = value
                    source_ids.add(source_id)
            return outputs, source_ids
        return dict(self.canvas.node_outputs.get(expanded) or {}), {expanded}

    def _pick_preview(self, outputs: dict, item: NodeItem):
        ordered: list[str] = []
        for port in item.definition.interface(item.node.variant).outputs:
            ordered.append(port.id)
        ordered.extend(port_id for port_id in outputs if port_id not in ordered)
        for port_id in ordered:
            value = outputs.get(port_id)
            spec = DATA_TYPES.for_value(value)
            if spec is not None and spec.preview_kind in PREVIEW_KINDS:
                return spec.preview_kind, value
        return None

    def _has_previewable_output(self, item: NodeItem) -> bool:
        for port in item.definition.interface(item.node.variant).outputs:
            spec = DATA_TYPES.get(port.type)
            if spec is not None and spec.preview_kind in PREVIEW_KINDS:
                return True
        return False

    def _output_status(
        self,
        node: NodeInstance,
        expanded: str,
        used_ids: set[str],
    ) -> tuple[str, str]:
        state = self.canvas.node_states.get(expanded) or self.canvas.node_states.get(
            node.id
        )
        if state is not None and state[0] == "stale":
            return self.tr("上次结果"), "stale"
        if any(node_id in self._run_outputs for node_id in used_ids):
            return self.tr("本次结果"), "final"
        if not self._running and used_ids & self._current_output_ids:
            return self.tr("本次结果"), "final"
        if self._running:
            return self.tr("上次结果"), "stale"
        return self.tr("当前结果"), "neutral"

    def _show_value(
        self,
        label: str,
        value,
        *,
        status: str,
        status_kind: str,
    ) -> None:
        spec = DATA_TYPES.for_value(value)
        kind = spec.preview_kind if spec is not None else ""
        if kind == "images":
            self.panel.show_images(
                label, value, status=status, status_kind=status_kind
            )
        elif kind == "frames":
            self.panel.show_frames(
                label, value, status=status, status_kind=status_kind
            )
        elif kind == "video":
            self.panel.show_video_data(
                label, value, status=status, status_kind=status_kind
            )

    def _output_matches_selection(self, node_id: str) -> bool:
        item = self._selected_single()
        if item is None:
            return False
        expanded = self.canvas.expanded_node_id(item.node.id)
        if expanded == node_id:
            return True
        graph = self.canvas.root_graph
        group = graph.groups.get(item.node.type)
        if group is None:
            return False
        for port in group.outputs:
            target = resolve_group_output(graph, expanded, group, port.id)
            if target is not None and target[0] == node_id:
                return True
        return False

    # ----------------------------------------------------------- progress scan
    def _on_stream_updated(self, result: StreamScan) -> None:
        stream = result.stream
        self._stream_scans[(stream.node_id, stream.operation_id)] = result.paths
        item = self._selected_single()
        if item is None:
            return
        if self.canvas.expanded_node_id(item.node.id) != stream.node_id:
            return
        current = self._streams.get(stream.node_id)
        if current != stream:
            return
        self.panel.show_processing(
            node_text.translate(item.definition.label),
            stream.kind,
            result.paths,
            expected=stream.expected_count,
            stage=stream.stage,
            fps=self._stream_fps(stream),
        )
