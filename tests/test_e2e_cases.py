"""End-to-end YAML cases: scan test_cases recursively and run agent + assertions."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from agent import load_config, run_agent


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CASE_DIR = PROJECT_ROOT / "test_cases"
REQUIRED_LLM_ENV_VARS = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")


def _case_files(
    case_dir: Path,
    pattern: str = "*.y*",
    start_from: str = "",
    limit: int = 0,
) -> list[Path]:
    if not case_dir.exists():
        return []
    files = sorted(
        path for path in case_dir.rglob(pattern)
        if path.is_file()
        and path.suffix.lower() in {".yaml", ".yml"}
        and not path.name.startswith("_")
    )
    if start_from:
        files = [path for path in files if path.name >= start_from]
    if limit > 0:
        files = files[:limit]
    return files


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("browser-auto-test")
    group.addoption("--case-dir", default=str(CASE_DIR), help="YAML case directory to scan recursively.")
    group.addoption("--case-pattern", default="*.y*", help="Filename glob, e.g. '055_*.yaml'.")
    group.addoption("--case-start-from", default="", help="Skip case files before this filename.")
    group.addoption("--case-limit", type=int, default=0, help="Run at most N cases. 0 means no limit.")


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "case_path" not in metafunc.fixturenames:
        return
    case_dir = Path(str(metafunc.config.getoption("--case-dir"))).resolve()
    pattern = str(metafunc.config.getoption("--case-pattern"))
    start_from = str(metafunc.config.getoption("--case-start-from"))
    limit = int(metafunc.config.getoption("--case-limit"))
    cases = _case_files(case_dir, pattern, start_from, limit)
    if not cases:
        pytest.skip(f"{case_dir} has no matching cases")
    metafunc.parametrize(
        "case_path",
        cases,
        ids=lambda p: str(p.relative_to(case_dir)).replace("\\", "/"),
    )


def test_e2e_case(case_path: Path) -> None:
    missing = [key for key in REQUIRED_LLM_ENV_VARS if not (os.getenv(key) or "").strip()]
    if missing:
        pytest.skip(f"requires {', '.join(REQUIRED_LLM_ENV_VARS)}")

    cfg = load_config(["--task-file", str(case_path)])
    result = run_agent(cfg)
    msg_lines = [
        f"status: {result.status}",
        f"summary: {result.summary}",
        f"trace: {result.trace_dir}",
    ]
    if result.error:
        msg_lines.append(f"error: {result.error}")
    if result.failed_assertions:
        msg_lines.append("failed_assertions:")
        for f in result.failed_assertions:
            msg_lines.append(f"  - {f}")
    if result.status != "passed":
        pytest.fail("\n".join(msg_lines))
