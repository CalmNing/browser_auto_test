"""逻辑层测试：不依赖真实 openai/playwright，仅验证 config/tools 等代码路径。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 把 stubs 放最前
sys.path.insert(0, "/tmp/stubs")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("OPENAI_API_KEY", "stub")
os.environ.setdefault("OPENAI_BASE_URL", "https://example.invalid/v1")
os.environ.setdefault("OPENAI_MODEL", "stub-model")
os.environ.setdefault("LUBAN_USERNAME", "anning")
os.environ.setdefault("LUBAN_PASSWORD", "An@123456")

import pytest  # noqa: E402

from agent.config import load_config, _render_task, _merge_variables  # noqa: E402
from agent.runner import _require_llm_config  # noqa: E402
from agent.tools import tool_schema, normalize_key, _preserve_current_query_for_hash_route  # noqa: E402
from agent.observe import _OBSERVE_JS  # noqa: E402
from agent.discovery import DiscoveredPage, make_task_yaml, slugify_label, _public_task_url  # noqa: E402
from agent.api_discovery import (  # noqa: E402
    build_cases_for_module,
    make_crud_task_yaml,
    parse_menus,
    parse_modules,
    task_policy,
)
from main import _task_files_from_path  # noqa: E402
from run_api_cases import case_files as api_case_files  # noqa: E402
from tests.test_e2e_cases import _case_files  # noqa: E402


@pytest.fixture
def tmp_yaml(tmp_path: Path) -> str:
    path = tmp_path / "case.yaml"
    path.write_text(
        """
url: https://lubantest.sg.luban.cn
allow_domains:
  - lubantest.sg.luban.cn
max_steps: 60
variables:
  username: ${LUBAN_USERNAME}
  dashboard: "{url}/#/dashboard"
task: "login as {username}, then open {dashboard}"
pre_steps:
  - tool: input
    target:
      selector: 'input[name="username"]'
    text: "{username}"
  - tool: wait_for
    url_contains: /dashboard
    timeout_ms: 5000
assertions:
  - URL 包含 dashboard
""".strip(),
        encoding="utf-8",
    )
    return str(path)


def test_normalize_key():
    assert normalize_key("ENTER") == "Enter"
    assert normalize_key("ctrl") == "Control"
    assert normalize_key("ArrowDown") == "ArrowDown"
    assert normalize_key("a") == "a"
    print("[OK] normalize_key")


def test_tool_schema():
    schema = tool_schema()
    names = [t["function"]["name"] for t in schema]
    expected = {
        "observe", "click", "input", "press", "scroll", "hover",
        "select", "navigate", "get_text", "screenshot", "wait", "done",
        "dropdown_pick", "pick_overlay", "pick_by_text", "wait_for",
    }
    missing = expected - set(names)
    assert not missing, f"missing tools: {missing}"
    # 校验 schema 形状
    for tool in schema:
        f = tool["function"]
        assert "name" in f and "description" in f and "parameters" in f
        p = f["parameters"]
        assert p["type"] == "object"
        assert "properties" in p and "required" in p
        if f["name"] == "select":
            assert "value" not in p["required"]
        if f["name"] == "dropdown_pick":
            assert not p["required"]
    print(f"[OK] tool_schema -> {len(names)} tools: {names}")


def test_variable_expansion():
    vars_in = {"u": "${LUBAN_USERNAME}", "p": "${LUBAN_PASSWORD}", "x": "literal"}
    out = _merge_variables(vars_in)
    assert out["u"] == "anning", out
    assert out["p"] == "An@123456"
    assert out["x"] == "literal"
    assert _render_task("hi {u}", out) == "hi anning"
    print("[OK] variable expansion + render_task")


def test_config_from_yaml(tmp_yaml: str):
    cfg = load_config(["--task-file", tmp_yaml])
    assert cfg.url == "https://lubantest.sg.luban.cn", cfg.url
    assert cfg.max_steps == 60
    assert "anning" in cfg.task, cfg.task
    assert cfg.allow_domains == ["lubantest.sg.luban.cn"]
    assert cfg.variables.get("username") == "anning"
    if cfg.pre_steps:
        assert cfg.pre_steps[0]["text"] == "anning"
        assert cfg.pre_steps[1]["url_contains"] == "/dashboard"
    print(f"[OK] load_config(yaml): task='{cfg.task[:60]}...'")


def test_llm_config_from_openai_env(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ignored-deepseek-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://ignored.example.test")
    monkeypatch.setenv("DEEPSEEK_MODEL", "ignored-model")

    cfg = load_config(["open the homepage"])

    assert cfg.llm_api_key == "openai-key"
    assert cfg.llm_base_url == "https://llm.example.test/v1"
    assert cfg.llm_model == "test-model"
    assert not hasattr(cfg, "deepseek_api_key")
    print("[OK] llm config reads OPENAI_* only")


@pytest.mark.parametrize("missing", ["OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"])
def test_llm_config_allows_missing_openai_env_until_run(monkeypatch, missing: str):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://llm.example.test/v1")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ignored-deepseek-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://ignored.example.test")
    monkeypatch.setenv("DEEPSEEK_MODEL", "ignored-model")
    monkeypatch.delenv(missing, raising=False)

    cfg = load_config(["open the homepage"])

    field_by_env = {
        "OPENAI_API_KEY": "llm_api_key",
        "OPENAI_BASE_URL": "llm_base_url",
        "OPENAI_MODEL": "llm_model",
    }
    assert getattr(cfg, field_by_env[missing]) is None
    with pytest.raises(RuntimeError, match=missing):
        _require_llm_config(cfg)
    print(f"[OK] missing {missing} is allowed during config load")


def test_config_cli_only():
    cfg = load_config(["--url", "https://example.com",
                        "--allow-domain", "example.com",
                        "--max-steps", "5",
                        "open the homepage"])
    assert cfg.task == "open the homepage"
    assert cfg.url == "https://example.com"
    assert cfg.allow_domains == ["example.com"]
    assert cfg.max_steps == 5
    print("[OK] load_config(cli)")


def test_task_file_directory_expansion(tmp_path: Path):
    task_dir = tmp_path / "tasks"
    task_dir.mkdir()
    (task_dir / "_defaults.yaml").write_text("max_steps: 1\n", encoding="utf-8")
    (task_dir / "002_second.yaml").write_text("task: second\n", encoding="utf-8")
    (task_dir / "001_first.yml").write_text("task: first\n", encoding="utf-8")

    files = _task_files_from_path(task_dir)

    assert [p.name for p in files] == ["001_first.yml", "002_second.yaml"]
    print("[OK] task-file directory expansion")


def test_e2e_case_files_scan_subdirectories(tmp_path: Path):
    root = tmp_path / "test_cases"
    nested = root / "api_discovered"
    nested.mkdir(parents=True)
    (root / "top.yaml").write_text("task: top\n", encoding="utf-8")
    (nested / "_defaults.yaml").write_text("max_steps: 1\n", encoding="utf-8")
    (nested / "nested.yml").write_text("task: nested\n", encoding="utf-8")

    files = _case_files(root)

    assert [p.relative_to(root).as_posix() for p in files] == ["api_discovered/nested.yml", "top.yaml"]
    print("[OK] e2e case scan subdirectories")


def test_api_case_runner_file_selection(tmp_path: Path):
    case_dir = tmp_path / "api_discovered"
    case_dir.mkdir()
    (case_dir / "_defaults.yaml").write_text("max_steps: 1\n", encoding="utf-8")
    (case_dir / "001_a.yaml").write_text("task: a\n", encoding="utf-8")
    (case_dir / "002_b.yaml").write_text("task: b\n", encoding="utf-8")
    (case_dir / "003_c.yml").write_text("task: c\n", encoding="utf-8")

    files = api_case_files(case_dir, "*.y*", start_from="002_", limit=1)

    assert [p.name for p in files] == ["002_b.yaml"]
    print("[OK] api case runner file selection")


def test_api_discovery_builds_menu_cases():
    modules = parse_modules({
        "code": 200,
        "data": [
            {"id": "m1", "name": "Project", "code": "project", "url": "/builder", "isLink": 0},
        ],
    })
    menus = parse_menus({
        "code": 200,
        "data": [
            {
                "id": "d1",
                "name": "Project Settings",
                "type": "dir",
                "parentId": "-1",
                "orderNum": 1,
                "url": "/basic-data-web",
                "sysModuleCode": "project_basicdata",
            },
            {
                "id": "n1",
                "name": "WBS Template",
                "type": "menu",
                "parentId": "d1",
                "orderNum": 2,
                "url": "/configuration/wbsTemplate",
                "sysModuleCode": "project_basicdata",
            },
            {
                "id": "n2",
                "name": "No URL",
                "type": "menu",
                "parentId": "d1",
                "orderNum": 3,
                "url": None,
                "sysModuleCode": "project_basicdata",
            },
            {
                "id": "d2",
                "name": "Control Center",
                "type": "dir",
                "parentId": "-1",
                "orderNum": 4,
                "url": "/iot-web",
                "sysModuleCode": "project_iot",
            },
            {
                "id": "d3",
                "name": "Spray",
                "type": "dir",
                "parentId": "d2",
                "orderNum": 5,
                "url": "/main/controlCenter",
                "sysModuleCode": "project_iot",
            },
            {
                "id": "n3",
                "name": "Spray Control",
                "type": "menu",
                "parentId": "d3",
                "orderNum": 6,
                "url": "/main/controlCenter/sprayControl",
                "sysModuleCode": "project_iot",
            },
        ],
    })

    cases, skipped = build_cases_for_module(
        modules[0],
        menus,
        page_base_url="http://192.168.13.178:8182",
    )

    assert len(cases) == 2
    assert cases[0].url == "http://192.168.13.178:8182/#/home/builder/basic-data-web/configuration/wbsTemplate"
    assert cases[0].menu_path == ["Project Settings", "WBS Template"]
    assert cases[1].url == "http://192.168.13.178:8182/#/home/builder/iot-web/main/controlCenter/sprayControl"
    assert len(skipped) == 1
    assert skipped[0].reason == "menu url is empty"
    print("[OK] api discovery builds menu cases")


def test_api_discovery_crud_yaml():
    modules = parse_modules({
        "data": [{"id": "m1", "name": "Project", "code": "project", "url": "/builder"}],
    })
    menus = parse_menus({
        "data": [
            {"id": "d1", "name": "Settings", "type": "dir", "parentId": "-1", "url": "/basic-data-web"},
            {"id": "n1", "name": "Users", "type": "menu", "parentId": "d1", "url": "/configuration/users"},
        ],
    })
    cases, _skipped = build_cases_for_module(modules[0], menus, page_base_url="http://host")

    text = make_crud_task_yaml(cases[0])

    assert "AUTO_CRUD_" in text
    assert "新增" in text
    assert "修改" in text
    assert "删除" in text
    assert "url_contains" in text
    assert "#/home/builder/basic-data-web/configuration/users" in text
    print("[OK] api discovery CRUD yaml")


def test_api_discovery_policy_specific_yaml():
    read_only = parse_modules({
        "data": [{"id": "m1", "name": "Workbench", "code": "workbench", "url": "/workbench"}],
    })[0]
    project = parse_modules({
        "data": [{"id": "m2", "name": "Project", "code": "project", "url": "/builder"}],
    })[0]
    read_only_menu = parse_menus({
        "data": [{"id": "n1", "name": "Dashboard", "type": "menu", "parentId": "-1", "url": "/index"}],
    })[0]
    control_menu = parse_menus({
        "data": [{"id": "n2", "name": "Spray Control", "type": "menu", "parentId": "-1", "url": "/iot-web/main/controlCenter/sprayControl"}],
    })[0]
    entry_menu = parse_menus({
        "data": [{"id": "n3", "name": "党务信息录入", "type": "menu", "parentId": "-1", "url": "/general-web/main/party"}],
    })[0]
    setting_menu = parse_menus({
        "data": [{"id": "n4", "name": "环境监测", "type": "menu", "parentId": "-1", "url": "/iot-web/main/settingCenter/environment"}],
    })[0]

    read_cases, _ = build_cases_for_module(read_only, [read_only_menu], page_base_url="http://host")
    control_cases, _ = build_cases_for_module(project, [control_menu], page_base_url="http://host")
    entry_cases, _ = build_cases_for_module(project, [entry_menu], page_base_url="http://host")
    setting_cases, _ = build_cases_for_module(project, [setting_menu], page_base_url="http://host")

    assert task_policy(read_cases[0]) == "read_only"
    assert task_policy(control_cases[0]) == "no_real_action"
    assert task_policy(entry_cases[0]) == "no_real_action"
    assert task_policy(setting_cases[0]) == "crud"
    assert "只读页面" in make_crud_task_yaml(read_cases[0])
    assert "高风险页面" in make_crud_task_yaml(control_cases[0])
    assert "状态变更" in make_crud_task_yaml(entry_cases[0])
    assert "AUTO_CRUD_" not in make_crud_task_yaml(read_cases[0])
    print("[OK] api discovery policy-specific yaml")


def test_persona_case_is_natural_language_driven():
    cfg = load_config(["--task-file", "test_cases/persona_info.yaml"])
    assert not cfg.pre_steps
    assert not cfg.assertions
    assert "personaInfo" in cfg.task
    assert "作业人员" in cfg.task
    print("[OK] persona case is natural-language driven")


def test_allow_domain_strips_port():
    cfg = load_config(["--url", "http://localhost:3000",
                        "--allow-domain", "localhost:3000",
                        "open local app"])
    assert cfg.allow_domains == ["localhost"]
    print("[OK] allow-domain strips port")


def test_preserve_query_for_hash_route():
    class DummyPage:
        url = "https://example.com/?encryptionToken=abc#/home/401"

    out = _preserve_current_query_for_hash_route(
        DummyPage(),
        "https://example.com/#/home/builder/basic-data-web/configuration/personaInfo",
    )
    assert out == "https://example.com/?encryptionToken=abc#/home/builder/basic-data-web/configuration/personaInfo"
    print("[OK] preserve query for hash route")


def test_discovery_task_generation():
    page = DiscoveredPage(
        label="人员信息",
        url="https://lubantest.sg.luban.cn/#/home/personaInfo",
        buttons=["查询", "新增"],
        filters=["请输入姓名"],
    )
    text = make_task_yaml(page)
    assert text.startswith("task: |")
    assert "进入人员信息页面" in text
    assert "不要新增、修改、删除" in text
    assert slugify_label("人员信息 / 作业人员") == "人员信息-作业人员"
    assert _public_task_url("https://lubantest.sg.luban.cn/?encryptionToken=abc#/home/a") == (
        "https://lubantest.sg.luban.cn/#/home/a"
    )
    print("[OK] discovery task generation")


def test_observe_js_syntax():
    # 至少包含必需的字段名
    for token in ("element_id", "visible_text", "elements", "bbox"):
        assert token in _OBSERVE_JS, token
    print("[OK] observe JS contains expected fields")


if __name__ == "__main__":
    test_normalize_key()
    test_tool_schema()
    test_variable_expansion()
    test_observe_js_syntax()
    test_config_cli_only()
    test_persona_case_is_natural_language_driven()
    test_allow_domain_strips_port()
    test_preserve_query_for_hash_route()
    test_discovery_task_generation()
    test_config_from_yaml(sys.argv[1] if len(sys.argv) > 1 else "tasks/luban_login.yaml")
    print("\nALL LOGIC TESTS PASSED")
