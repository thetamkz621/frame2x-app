"""Headless runner: useful for smoke tests and batch execution."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__, nodes, tools  # noqa: F401  (registers built-in nodes)
from .core.batch import BatchHooks, BatchRunner, prepare_batch
from .core.graph import GraphError, WorkflowGraph
from .core.history import HistoryStore
from .core.i18n import set_language, tr
from .core.logging import LOGGER, install_excepthooks, setup_logging
from .core.plugins import load_configured_plugins
from .core.registry import REGISTRY
from .core.scheduler import Scheduler, SchedulerHooks
from .core.session import SessionStore
from .core.settings import (
    Settings,
    SettingsError,
    SettingsStore,
    load_quiet,
    workspace_path,
)
from .paths import default_workspace, ensure_workspace


def _log(node_id: str, label: str, message: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    prefix = f"[{stamp}] [{label}]" if label else f"[{stamp}]"
    print(f"{prefix} {message}", file=sys.stderr, flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="frame2x-run", description="Run a frame2x-app workflow headlessly"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "workflow",
        type=Path,
        nargs="?",
        help="workflow .json file (required unless --check-env is used)",
    )
    parser.add_argument(
        "--check-env",
        action="store_true",
        help="print external tool and model status, then exit",
    )
    parser.add_argument("--target", action="append", default=None, help="node id to run (repeatable)")
    parser.add_argument(
        "--force",
        action="store_true",
        help="ignore cached results for the target nodes; ancestors still use the cache",
    )
    parser.add_argument(
        "--skip",
        action="append",
        default=None,
        metavar="NODE_ID",
        help="skip a node and block its downstream dependencies (repeatable)",
    )
    parser.add_argument("--workspace", type=Path, default=None, help="workspace directory")
    parser.add_argument(
        "--batch-output",
        type=Path,
        default=None,
        help="parent directory for outputs produced by a video queue",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="maximum concurrent nodes (default: settings runtime.cpu_workers)",
    )
    parser.add_argument("--quiet", action="store_true", help="only print the final summary")
    parser.add_argument(
        "--no-cache", action="store_true", help="ignore cached node results and force execution"
    )
    parser.add_argument(
        "--no-history", action="store_true", help="do not write the execution history"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    from .vulkan import PROBE_FLAG
    from .vulkan import _main as probe_vulkan_main

    raw_args = sys.argv[1:] if argv is None else argv
    if PROBE_FLAG in raw_args:
        return probe_vulkan_main()

    setup_logging()
    install_excepthooks()
    plugin_report = load_configured_plugins()
    for problem in plugin_report.errors:
        LOGGER.warning("plugin: %s", problem)
    args = build_parser().parse_args(argv)
    if args.check_env:
        set_language(load_quiet().ui.language)
        report = tools.check_environment(refresh=True)
        print(tr("设置文件: {}", report.settings_path))
        if report.settings_error:
            print(tr("设置错误: {}", report.settings_error), file=sys.stderr)
        for status in report.tools:
            state = "OK" if status.ok else "MISSING"
            line = f"[{state:7}] {status.label}: {status.path or '-'} [{status.source}]"
            if status.models:
                line += f" models={len(status.models)}"
            if status.error:
                line += f" - {status.error}"
            print(line)
        return 0 if report.ok else 1
    if args.workflow is None:
        print(tr("需要工作流文件（或使用 --check-env）"), file=sys.stderr)
        return 2
    try:
        graph = WorkflowGraph.load(args.workflow)
    except (OSError, GraphError, ValueError) as exc:
        print(tr("无法读取工作流: {}", exc), file=sys.stderr)
        return 2

    store = SettingsStore()
    try:
        settings = store.load()
    except SettingsError as exc:
        settings = Settings()
        print(tr("设置文件错误: {}", exc), file=sys.stderr)

    if args.workspace is not None:
        workspace = ensure_workspace(args.workspace)
    else:
        selected = workspace_path(settings, store.path.parent)
        workspace = ensure_workspace(selected) if selected is not None else default_workspace()
    set_language(settings.ui.language)
    workers = args.workers if args.workers is not None else settings.runtime.cpu_workers

    LOGGER.info(
        "workflow=%s workspace=%s workers=%s cache=%s history=%s",
        args.workflow,
        workspace,
        workers,
        not args.no_cache,
        not args.no_history,
    )
    try:
        stale_runs = HistoryStore(workspace).mark_stale_running()
    except OSError as exc:
        stale_runs = 0
        LOGGER.warning("%s", tr("标记中断历史失败: {}", exc))
    if stale_runs:
        LOGGER.warning("%s", tr("已将 {} 条未完成的执行历史标记为中断", stale_runs))
    session = SessionStore(workspace)
    stale = session.read()
    if stale is not None:
        LOGGER.warning(
            "%s",
            tr(
                "上次未正常退出: pid={} started_at={} workspace={}",
                stale.pid,
                stale.started_at,
                stale.workspace,
            ),
        )
    session.start()
    hooks = SchedulerHooks(log=None if args.quiet else _log)
    scheduler = Scheduler(
        registry=REGISTRY,
        workspace=workspace,
        hooks=hooks,
        max_workers=workers,
        use_cache=not args.no_cache,
        record_history=not args.no_history,
        workflow_path=args.workflow,
        session_id=session.session_id,
    )
    targets = args.target or graph.terminal_nodes()
    try:
        try:
            batch_plan = prepare_batch(
                graph,
                targets,
                registry=REGISTRY,
                workspace=workspace,
                output_parent=args.batch_output or (workspace / "outputs"),
                force=targets if args.force else (),
                skip=args.skip or (),
            )
            if batch_plan is not None:
                batch_hooks = BatchHooks(
                    log=None if args.quiet else _log,
                    job_state=lambda index, state, message: _log(
                        "", tr("批次"), f"{index}: {state} {message}".strip()
                    )
                    if not args.quiet
                    else None,
                )
                batch_report = BatchRunner(
                    workspace=workspace,
                    hooks=batch_hooks,
                    max_workers=workers,
                    use_cache=not args.no_cache,
                    record_history=not args.no_history,
                    workflow_path=args.workflow,
                    session_id=session.session_id,
                ).run(batch_plan)
                print(
                    tr(
                        "批量运行 {}: {} ({:.1f}s)",
                        batch_report.batch_id,
                        batch_report.state,
                        batch_report.elapsed,
                    )
                )
                for job in batch_report.jobs:
                    print(f"  {job.job.index:04d} {job.state:<10} {job.job.source}")
                    for output in job.outputs:
                        print(f"    {output}")
                print(tr("输出目录: {}", batch_report.output_root))
                if batch_report.history_path is not None:
                    print(tr("执行历史: {}", batch_report.history_path))
                return 0 if batch_report.state == "succeeded" else 1

            report = scheduler.run(
                graph,
                targets=args.target,
                force=targets if args.force else (),
                skip=args.skip or (),
            )
        except GraphError as exc:
            print(tr("工作流无效:\n{}", exc), file=sys.stderr)
            return 2

        LOGGER.info("run %s state=%s elapsed=%.1fs", report.run_id, report.state, report.elapsed)
        print(
            tr("运行 {}: {} ({:.1f}s)", report.run_id, report.state, report.elapsed)
        )
        for record in report.records.values():
            line = f"  {record.label:<14} {record.state.value:<10} {record.message}"
            print(line.rstrip())
            if record.error and record.error != record.message:
                print("    " + record.error.replace("\n", "\n    "))
        print(tr("运行目录: {}", report.run_dir))
        if report.history_path is not None:
            print(tr("执行历史: {}", report.history_path))
        return 0 if report.state == "succeeded" else 1
    finally:
        session.finish()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
