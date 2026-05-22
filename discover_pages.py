"""Open the configured web app, discover navigable pages, and generate task YAML files."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent.config import load_config
from agent.discovery import discover_pages, write_discovered_tasks


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="遍历导航页面并生成自然语言 task 文件")
    parser.add_argument("--config", type=Path, default=Path("test_cases/_defaults.yaml"),
                        help="用于登录、域名和浏览器配置的 YAML 文件")
    parser.add_argument("--out-dir", type=Path, default=Path("tasks/discovered"),
                        help="生成 task 文件的目录")
    parser.add_argument("--max-pages", type=int, default=50, help="最多生成多少个页面 task")
    parser.add_argument("--max-clicks", type=int, default=300, help="最多尝试点击多少个导航入口")
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    parser.add_argument("--url", help="覆盖配置中的起始 URL")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cfg_argv = ["--task-file", str(args.config), "遍历系统导航并生成相关页面任务"]
    if args.headed:
        cfg_argv.append("--headed")
    if args.url:
        cfg_argv.extend(["--url", args.url])

    config = load_config(cfg_argv)
    pages = discover_pages(config, max_pages=args.max_pages, max_clicks=args.max_clicks)
    written = write_discovered_tasks(pages, args.out_dir, config)

    print("\n=== DISCOVERY OUTPUT ===")
    print(f"pages: {len(pages)}")
    print(f"output_dir: {args.out_dir}")
    for path in written:
        print(f"  - {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
