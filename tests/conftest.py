"""pytest 公共配置：把项目根目录加到 sys.path。"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def pytest_addoption(parser) -> None:
    group = parser.getgroup("browser-auto-test")
    group.addoption("--case-dir", default=str(PROJECT_ROOT / "test_cases"), help="YAML case directory to scan recursively.")
    group.addoption("--case-pattern", default="*.y*", help="Filename glob, e.g. '055_*.yaml'.")
    group.addoption("--case-start-from", default="", help="Skip case files before this filename.")
    group.addoption("--case-limit", type=int, default=0, help="Run at most N cases. 0 means no limit.")
