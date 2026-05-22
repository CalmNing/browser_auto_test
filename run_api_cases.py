"""Run generated API-discovered CRUD cases with one browser session."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

from agent import load_config, run_agent_on_page
from agent.browser import open_browser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run test_cases/api_discovered YAML cases.")
    parser.add_argument("--case-dir", type=Path, default=Path("test_cases/api_discovered"))
    parser.add_argument("--pattern", default="*.y*", help="Filename glob, e.g. '055_*.yaml'.")
    parser.add_argument("--start-from", default="", help="Skip files before this filename.")
    parser.add_argument("--limit", type=int, default=0, help="Run at most N cases. 0 means no limit.")
    parser.add_argument("--list", action="store_true", help="Only list matching case files, then exit.")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--max-steps", type=int, default=None)
    parser.add_argument("--stop-on-fail", action="store_true")
    parser.add_argument("--no-trace", action="store_true")
    return parser


def configure_output_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def case_files(case_dir: Path, pattern: str, start_from: str = "", limit: int = 0) -> list[Path]:
    files = sorted(
        path for path in case_dir.glob(pattern)
        if path.is_file() and path.suffix.lower() in {".yaml", ".yml"} and not path.name.startswith("_")
    )
    if start_from:
        files = [path for path in files if path.name >= start_from]
    if limit > 0:
        files = files[:limit]
    return files


def argv_for_case(path: Path, args: argparse.Namespace) -> list[str]:
    argv = ["--task-file", str(path)]
    if args.headed:
        argv.append("--headed")
    if args.max_steps is not None:
        argv.extend(["--max-steps", str(args.max_steps)])
    if args.no_trace:
        argv.append("--no-trace")
    return argv


def print_result(result: Any) -> None:
    print("\n=== AGENT OUTPUT ===")
    print(f"status: {result.status}")
    print(f"summary: {result.summary}")
    if result.failed_assertions:
        print("\nfailed assertions:")
        for item in result.failed_assertions:
            print(f"  - {item}")
    if result.error:
        print(f"\nerror: {result.error}")
    if result.trace_dir:
        print(f"\ntrace: {result.trace_dir}")


def main() -> int:
    configure_output_encoding()
    args = build_parser().parse_args()
    files = case_files(args.case_dir, args.pattern, args.start_from, args.limit)
    if not files:
        print(f"No case files matched: {args.case_dir}\\{args.pattern}", file=sys.stderr)
        return 2

    if args.list:
        for path in files:
            print(path)
        print(f"\ntotal_selected: {len(files)}")
        return 0

    configs = [load_config(argv_for_case(path, args)) for path in files]
    executed = 0
    failed = 0

    with open_browser(configs[0]) as (_browser, _context, page):
        for idx, (path, config) in enumerate(zip(files, configs), start=1):
            executed += 1
            print(f"\n=== RUN {idx}/{len(files)} {path} ===")
            result = run_agent_on_page(
                config,
                page,
                prepare_session=(idx == 1),
                navigate_start=False,
            )
            print_result(result)
            if result.status != "passed":
                failed += 1
                if args.stop_on_fail:
                    break

    print("\n=== API CASE SUMMARY ===")
    print(f"total_selected: {len(files)}")
    print(f"executed: {executed}")
    print(f"passed: {executed - failed}")
    print(f"failed: {failed}")
    if executed < len(files):
        print(f"not_run: {len(files) - executed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
