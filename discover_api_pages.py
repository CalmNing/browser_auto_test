"""Generate CRUD test cases from ACL module/menu APIs."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from agent.api_discovery import (
    build_cases_for_module,
    fetch_module_menus,
    fetch_modules,
    write_api_discovered_tasks,
)
from agent.config import load_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fetch ACL web modules/menus and generate CRUD YAML cases.")
    parser.add_argument("--api-base-url", default=os.getenv("LUBAN_API_BASE_URL", "http://192.168.13.178:8182"))
    parser.add_argument("--page-base-url", default=os.getenv("LUBAN_PAGE_BASE_URL", None))
    parser.add_argument("--access-token", default=os.getenv("LUBAN_ACCESS_TOKEN", ""))
    parser.add_argument("--cookie", default=os.getenv("LUBAN_COOKIE", ""))
    parser.add_argument("--res-id", default=os.getenv("LUBAN_RES_ID", "1910176296979087362"))
    parser.add_argument("--referer", default=os.getenv("LUBAN_REFERER", ""))
    parser.add_argument("--out-dir", type=Path, default=Path("test_cases/api_discovered"))
    parser.add_argument("--module-code", action="append", default=None,
                        help="Only generate cases for this module code. Can be used more than once.")
    parser.add_argument("--max-cases", type=int, default=0,
                        help="Limit generated cases for smoke checking. 0 means no limit.")
    parser.add_argument("--max-steps", type=int, default=60)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--storage-state", type=Path, default=Path("state/luban.json"))
    parser.add_argument("--trace-dir", type=Path, default=Path("traces"))
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not args.access_token:
        print("Missing LUBAN_ACCESS_TOKEN or --access-token", file=sys.stderr)
        return 2

    page_base_url = args.page_base_url or args.api_base_url
    referer = args.referer or f"{page_base_url}/"
    allow_domain = urlparse(page_base_url).hostname or page_base_url

    cfg_argv = [
        "--url", page_base_url,
        "--allow-domain", allow_domain,
        "--max-steps", str(args.max_steps),
        "--storage-state", str(args.storage_state),
        "--trace-dir", str(args.trace_dir),
        "generated CRUD API discovery case defaults",
    ]
    if args.headed:
        cfg_argv.append("--headed")
    config = load_config(cfg_argv)

    modules = fetch_modules(
        args.api_base_url,
        access_token=args.access_token,
        cookie=args.cookie,
        res_id=args.res_id,
        referer=referer,
    )
    wanted = set(args.module_code or [])
    if wanted:
        modules = [module for module in modules if module.code in wanted]

    all_cases = []
    all_skipped = []
    for module in modules:
        menus = fetch_module_menus(
            args.api_base_url,
            module.code,
            access_token=args.access_token,
            cookie=args.cookie,
            res_id=args.res_id,
            referer=referer,
        )
        cases, skipped = build_cases_for_module(module, menus, page_base_url=page_base_url)
        all_cases.extend(cases)
        all_skipped.extend(skipped)
        print(f"[api-discover] {module.name} ({module.code}): cases={len(cases)} skipped={len(skipped)}")

    if args.max_cases and args.max_cases > 0:
        all_cases = all_cases[:args.max_cases]

    written = write_api_discovered_tasks(all_cases, all_skipped, args.out_dir, config)

    print("\n=== API DISCOVERY OUTPUT ===")
    print(f"modules: {len(modules)}")
    print(f"cases: {len(all_cases)}")
    print(f"skipped: {len(all_skipped)}")
    print(f"output_dir: {args.out_dir}")
    for path in written:
        print(f"  - {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
