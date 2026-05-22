"""Command-line entry point."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

from agent import load_config, run_agent, run_agent_on_page
from agent.browser import open_browser


def _configure_output_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _print_result(result: Any) -> None:
    print("\n=== AGENT OUTPUT ===")
    print(f"status: {result.status}")
    print(f"summary: {result.summary}")
    if result.failed_assertions:
        print("\nfailed assertions:")
        for f in result.failed_assertions:
            print(f"  - {f}")
    if result.error:
        print(f"\nerror: {result.error}")
    if result.trace_dir:
        print(f"\ntrace: {result.trace_dir}")


def _task_files_from_path(path: Path) -> list[Path]:
    if not path.is_dir():
        return [path]

    files = sorted(
        [
            p for p in list(path.glob("*.yaml")) + list(path.glob("*.yml"))
            if not p.name.startswith("_")
        ],
        key=lambda p: p.name,
    )
    if not files:
        raise ValueError(f"No YAML task files found in directory: {path}")
    return files


def _task_file_arg(argv: list[str]) -> Path | None:
    for idx, arg in enumerate(argv):
        if arg == "--task-file" and idx + 1 < len(argv):
            return Path(argv[idx + 1])
        if arg.startswith("--task-file="):
            return Path(arg.split("=", 1)[1])
    return None


def _replace_task_file_arg(argv: list[str], task_file: Path) -> list[str]:
    out = list(argv)
    for idx, arg in enumerate(out):
        if arg == "--task-file" and idx + 1 < len(out):
            out[idx + 1] = str(task_file)
            return out
        if arg.startswith("--task-file="):
            out[idx] = f"--task-file={task_file}"
            return out
    return ["--task-file", str(task_file), *out]


def _run_task_file_batch(argv: list[str], task_files: list[Path]) -> int:
    configs = [load_config(_replace_task_file_arg(argv, task_file)) for task_file in task_files]
    failed = 0

    with open_browser(configs[0]) as (_browser, _context, page):
        for idx, (task_file, config) in enumerate(zip(task_files, configs), start=1):
            print(f"\n=== RUN {idx}/{len(task_files)} {task_file} ===")
            result = run_agent_on_page(
                config,
                page,
                prepare_session=(idx == 1),
                navigate_start=False,
            )
            _print_result(result)
            if result.status != "passed":
                failed += 1

    print("\n=== DIRECTORY SUMMARY ===")
    print(f"total: {len(task_files)}")
    print(f"passed: {len(task_files) - failed}")
    print(f"failed: {failed}")
    return 0 if failed == 0 else 1


def main() -> int:
    _configure_output_encoding()
    argv = sys.argv[1:]
    task_path = _task_file_arg(argv)
    task_files: list[Path | None] = _task_files_from_path(task_path) if task_path else [None]

    if task_path and len(task_files) > 1:
        return _run_task_file_batch(argv, [p for p in task_files if p is not None])

    failed = 0
    for idx, task_file in enumerate(task_files, start=1):
        run_argv = _replace_task_file_arg(argv, task_file) if task_file else None
        if task_file and len(task_files) > 1:
            print(f"\n=== RUN {idx}/{len(task_files)} {task_file} ===")
        config = load_config(run_argv)
        result = run_agent(config)
        _print_result(result)
        if result.status != "passed":
            failed += 1

    if len(task_files) > 1:
        print("\n=== DIRECTORY SUMMARY ===")
        print(f"total: {len(task_files)}")
        print(f"passed: {len(task_files) - failed}")
        print(f"failed: {failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
