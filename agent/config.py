"""配置加载：环境变量 + CLI + YAML/JSON 任务配置。"""
from __future__ import annotations

import argparse
import json
import os
import string
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()


@dataclass
class AgentConfig:
    task: str
    url: str = "https://lubantest.sg.luban.cn"
    allow_domains: list[str] = field(default_factory=lambda: ["lubantest.sg.luban.cn"])
    max_steps: int = 40
    headed: bool = False
    navigation_timeout_ms: int = 90000
    viewport_width: int = 1440
    viewport_height: int = 900

    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None

    storage_state_path: Path | None = None
    trace_dir: Path | None = None
    save_trace: bool = True

    variables: dict[str, str] = field(default_factory=dict)
    pre_steps: list[dict[str, Any]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)


def _load_task_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("加载 YAML 任务需要 pyyaml，请 pip install pyyaml") from exc
        return yaml.safe_load(text) or {}
    if path.suffix.lower() == ".json":
        return json.loads(text)
    raise ValueError(f"不支持的任务文件扩展名: {path.suffix}")



def _deep_merge(base: dict, override: dict) -> dict:
    """浅合并 dict；遇到 dict 字段做一层 shallow merge，list/scalar 直接覆盖。"""
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


def _load_with_defaults(path: Path) -> dict:
    """加载 task 文件，并自动 merge 同目录下的 _defaults.yaml / _defaults.yml（若存在）。"""
    data = _load_task_file(path)
    for cand in ("_defaults.yaml", "_defaults.yml"):
        defaults_path = path.parent / cand
        if defaults_path.exists() and defaults_path.resolve() != path.resolve():
            defaults = _load_task_file(defaults_path)
            data = _deep_merge(defaults, data)
            break
    return _expand_env_in_value(data)



_ENV_PAT = __import__("re").compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")
_REQUIRED_LLM_ENV_VARS = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")


def _load_llm_env() -> dict[str, str | None]:
    return {
        key: (value if (value := (os.getenv(key) or "").strip()) else None)
        for key in _REQUIRED_LLM_ENV_VARS
    }


def _expand_env_in_value(v):
    if isinstance(v, str):
        return _ENV_PAT.sub(lambda m: os.getenv(m.group(1), ""), v)
    if isinstance(v, list):
        return [_expand_env_in_value(x) for x in v]
    if isinstance(v, dict):
        return {k: _expand_env_in_value(x) for k, x in v.items()}
    return v


def _merge_variables(cfg_vars: dict[str, Any]) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for key, raw in (cfg_vars or {}).items():
        if isinstance(raw, str) and raw.startswith("${") and raw.endswith("}"):
            env_key = raw[2:-1]
            resolved[key] = os.getenv(env_key, "")
        else:
            resolved[key] = "" if raw is None else str(raw)
    return resolved


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _render_task(task: str, variables: dict[str, str]) -> str:
    """未知占位符保留原样，避免一个 typo 导致整段不替换。"""
    if not variables:
        return task
    try:
        return string.Formatter().vformat(task, (), _SafeDict(variables))
    except Exception:
        return task


def _render_value(value: Any, variables: dict[str, str]) -> Any:
    """递归渲染配置中的字符串字段，供 task/pre_steps 共用。"""
    if isinstance(value, str):
        return _render_task(value, variables)
    if isinstance(value, list):
        return [_render_value(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: _render_value(item, variables) for key, item in value.items()}
    return value




def _resolve_variable_refs(variables: dict[str, str], max_iter: int = 5) -> dict[str, str]:
    """让 variables 内部能互相引用（如 roster_url: "{base_url}/path"）。最多迭代 5 轮。"""
    for _ in range(max_iter):
        changed = False
        new = {}
        for k, v in variables.items():
            try:
                rendered = string.Formatter().vformat(v, (), _SafeDict(variables))
            except Exception:
                rendered = v
            if rendered != v:
                changed = True
            new[k] = rendered
        variables = new
        if not changed:
            break
    return variables


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AI 浏览器自动化（OpenAI 兼容 function-calling）")
    parser.add_argument("--task-file", type=Path, help="YAML/JSON 任务配置文件路径")
    parser.add_argument("task", nargs="?", help="任务描述（与 --task-file 二选一）")
    parser.add_argument("--url", help="起始 URL")
    parser.add_argument("--allow-domain", action="append", default=None, help="允许的域名（可多次）")
    parser.add_argument("--max-steps", type=int, default=None)
    parser.add_argument("--headed", action="store_true", help="显示浏览器界面")
    parser.add_argument("--navigation-timeout-ms", type=int, default=None)
    parser.add_argument("--storage-state", type=Path, default=None)
    parser.add_argument("--trace-dir", type=Path, default=None)
    parser.add_argument("--no-trace", action="store_true", help="禁用调试追踪")
    return parser


def load_config(argv: list[str] | None = None) -> AgentConfig:
    args = build_arg_parser().parse_args(argv)
    llm_env = _load_llm_env()

    cfg_data: dict[str, Any] = {}
    if args.task_file:
        cfg_data = _load_with_defaults(args.task_file)

    task_text = args.task or cfg_data.get("task")
    if not task_text:
        task_text = (
            "Login with username from LUBAN_USERNAME and password from LUBAN_PASSWORD. "
            "If asked to choose an enterprise, choose the entry for user anning."
        )

    url_value = args.url or cfg_data.get("url", "https://lubantest.sg.luban.cn")

    variables = _merge_variables(cfg_data.get("variables", {}))
    for env_key in ("LUBAN_USERNAME", "LUBAN_PASSWORD"):
        variables.setdefault(env_key.lower(), os.getenv(env_key, ""))
    variables.setdefault("url", str(url_value))

    variables = _resolve_variable_refs(variables)
    task_text = _render_task(task_text, variables)
    pre_steps = _render_value(list(cfg_data.get("pre_steps") or []), variables)

    allow_domains = args.allow_domain or cfg_data.get("allow_domains") or ["lubantest.sg.luban.cn"]
    # 兼容写 url 全串：把 https://host/path 规范化为 host
    from urllib.parse import urlparse
    def _to_host(d: str) -> str:
        d = str(d).strip()
        if "://" in d:
            return urlparse(d).hostname or d
        # 去掉可能的 path 与端口；assert_allowed_url 使用 hostname 比较。
        return d.split("/", 1)[0].split(":", 1)[0]
    allow_domains = [_to_host(d) for d in allow_domains if d]

    return AgentConfig(
        task=task_text,
        url=url_value,
        allow_domains=list(allow_domains),
        max_steps=args.max_steps or int(cfg_data.get("max_steps", 40)),
        headed=args.headed or bool(cfg_data.get("headed", False)),
        navigation_timeout_ms=(args.navigation_timeout_ms or int(cfg_data.get("navigation_timeout_ms", 90000))),
        viewport_width=int(cfg_data.get("viewport_width", 1440)),
        viewport_height=int(cfg_data.get("viewport_height", 900)),
        llm_model=llm_env["OPENAI_MODEL"],
        llm_base_url=llm_env["OPENAI_BASE_URL"],
        llm_api_key=llm_env["OPENAI_API_KEY"],
        storage_state_path=args.storage_state or (Path(cfg_data["storage_state"]) if cfg_data.get("storage_state") else None),
        trace_dir=args.trace_dir or (Path(cfg_data["trace_dir"]) if cfg_data.get("trace_dir") else None),
        save_trace=not args.no_trace,
        variables=variables,
        pre_steps=pre_steps,
        assertions=list(cfg_data.get("assertions") or []),
    )
