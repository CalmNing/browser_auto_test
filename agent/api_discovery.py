"""API-driven menu discovery and CRUD task generation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from .config import AgentConfig
from .discovery import slugify_label


@dataclass(frozen=True)
class WebModule:
    id: str
    name: str
    code: str
    url: str
    is_link: int = 0
    order_num: int = 0


@dataclass(frozen=True)
class ApiMenu:
    id: str
    name: str
    type: str
    parent_id: str
    order_num: int
    url: str | None
    redirect: str | None
    is_link: int
    sys_module_code: str


@dataclass(frozen=True)
class GeneratedCase:
    module_name: str
    module_code: str
    menu_name: str
    menu_path: list[str]
    url: str
    menu_id: str
    sys_module_code: str


@dataclass(frozen=True)
class SkippedMenu:
    module_name: str
    module_code: str
    menu_name: str
    menu_path: list[str]
    menu_id: str
    reason: str


def fetch_modules(
    api_base_url: str,
    *,
    access_token: str,
    cookie: str = "",
    res_id: str = "",
    referer: str = "",
) -> list[WebModule]:
    payload = _get_json(
        f"{_trim_slash(api_base_url)}/service/acl/biz/modules?{urlencode({'type': 'web'})}",
        access_token=access_token,
        cookie=cookie,
        res_id=res_id,
        referer=referer,
    )
    return parse_modules(payload)


def fetch_module_menus(
    api_base_url: str,
    module_code: str,
    *,
    access_token: str,
    cookie: str = "",
    res_id: str = "",
    referer: str = "",
) -> list[ApiMenu]:
    payload = _get_json(
        f"{_trim_slash(api_base_url)}/service/acl/biz/module/menus?{urlencode({'sysModuleCode': module_code})}",
        access_token=access_token,
        cookie=cookie,
        res_id=res_id,
        referer=referer,
    )
    return parse_menus(payload)


def parse_modules(payload: dict[str, Any]) -> list[WebModule]:
    modules: list[WebModule] = []
    for item in _payload_items(payload):
        code = str(item.get("code") or "").strip()
        name = str(item.get("name") or code).strip()
        url = str(item.get("url") or "").strip()
        if not code or not url:
            continue
        modules.append(WebModule(
            id=str(item.get("id") or ""),
            name=name,
            code=code,
            url=url,
            is_link=_int_value(item.get("isLink")),
            order_num=_int_value(item.get("orderNum")),
        ))
    return sorted(modules, key=lambda m: (m.order_num, m.name, m.code))


def parse_menus(payload: dict[str, Any]) -> list[ApiMenu]:
    menus: list[ApiMenu] = []
    for item in _payload_items(payload):
        menu_id = str(item.get("id") or "").strip()
        if not menu_id:
            continue
        menus.append(ApiMenu(
            id=menu_id,
            name=str(item.get("name") or menu_id).strip(),
            type=str(item.get("type") or "").strip(),
            parent_id=str(item.get("parentId") or "").strip(),
            order_num=_int_value(item.get("orderNum")),
            url=_none_if_blank(item.get("url")),
            redirect=_none_if_blank(item.get("redirect")),
            is_link=_int_value(item.get("isLink")),
            sys_module_code=str(item.get("sysModuleCode") or "").strip(),
        ))
    return sorted(menus, key=lambda m: (m.order_num, m.name, m.id))


def build_cases_for_module(
    module: WebModule,
    menus: list[ApiMenu],
    *,
    page_base_url: str,
) -> tuple[list[GeneratedCase], list[SkippedMenu]]:
    by_id = {menu.id: menu for menu in menus}
    cases: list[GeneratedCase] = []
    skipped: list[SkippedMenu] = []

    for menu in sorted((m for m in menus if m.type == "menu"), key=lambda m: (m.order_num, m.name, m.id)):
        path = menu_path(menu, by_id)
        url, reason = build_menu_url(page_base_url, module, menu, path)
        if not url:
            skipped.append(SkippedMenu(
                module_name=module.name,
                module_code=module.code,
                menu_name=menu.name,
                menu_path=[m.name for m in path],
                menu_id=menu.id,
                reason=reason or "unable to build URL",
            ))
            continue
        cases.append(GeneratedCase(
            module_name=module.name,
            module_code=module.code,
            menu_name=menu.name,
            menu_path=[m.name for m in path],
            url=url,
            menu_id=menu.id,
            sys_module_code=menu.sys_module_code,
        ))
    return cases, skipped


def menu_path(menu: ApiMenu, by_id: dict[str, ApiMenu]) -> list[ApiMenu]:
    chain = [menu]
    seen = {menu.id}
    parent_id = menu.parent_id
    while parent_id and parent_id != "-1" and parent_id in by_id:
        parent = by_id[parent_id]
        if parent.id in seen:
            break
        chain.append(parent)
        seen.add(parent.id)
        parent_id = parent.parent_id
    return list(reversed(chain))


def build_menu_url(
    page_base_url: str,
    module: WebModule,
    menu: ApiMenu,
    path: list[ApiMenu],
) -> tuple[str | None, str | None]:
    if not menu.url:
        return None, "menu url is empty"
    if _is_absolute_url(menu.url):
        return menu.url, None
    if menu.is_link and not menu.url.startswith("/"):
        return None, "external link menu has no absolute url"

    module_url = module.url.strip()
    if _is_absolute_url(module_url):
        base = module_url
    else:
        base = _trim_slash(page_base_url)

    if "#" in module_url:
        return _join_origin_path(base, module_url, menu.url), None

    parts: list[str] = [_clean_url_part(module_url)]
    for ancestor in path[:-1]:
        part = _clean_url_part(ancestor.url or "")
        if part and part not in parts and part != "#":
            parts.append(part)
    menu_part = _clean_url_part(menu.url)
    if not menu_part or menu_part == "#":
        return None, "menu url has no route path"
    while parts and menu_part.startswith(f"{parts[-1].strip('/')}/"):
        parts.pop()
    parts.append(menu_part)
    route = "/".join(part.strip("/") for part in parts if part.strip("/"))
    if not route:
        return None, "route is empty"
    return f"{_trim_slash(page_base_url)}/#/home/{route}", None


def task_policy(case: GeneratedCase) -> str:
    """Return read_only, no_real_action, or crud for a generated menu case."""
    url = case.url.lower()
    path_text = " / ".join(case.menu_path)
    read_only_tokens = (
        "/bigscreen/",
        "/datacenter/",
        "/workbench/index",
        "看板",
        "首页",
        "分析",
        "监测",
        "报表",
        "统计",
    )
    no_action_tokens = (
        "/controlcenter/",
        "/ledgercenter",
        "控制中心",
        "告警处理",
        "台账中心",
        "信息录入",
        "快速建模",
    )
    if any(token.lower() in url for token in no_action_tokens) or any(token in path_text for token in no_action_tokens):
        return "no_real_action"
    if "/settingcenter/" in url:
        return "crud"
    if any(token.lower() in url for token in read_only_tokens) or any(token in path_text for token in read_only_tokens):
        return "read_only"
    return "crud"


def make_crud_task_yaml(case: GeneratedCase, config: AgentConfig | None = None) -> str:
    full_path = " / ".join(case.menu_path)
    test_key = slugify_label("-".join([case.module_code, *case.menu_path]), "api-case")
    policy = task_policy(case)
    if policy == "read_only":
        body = (
            "  这是只读页面或看板/监测/分析页面，只执行页面加载、筛选查询、下拉选择和列表/图表观察验证。\n"
            "  不要点击新增、编辑、删除、保存、提交、确认、导入、导出或任何会改变业务数据的按钮。\n"
            "  如果页面存在筛选输入框或下拉框，可以选择一个有效条件或输入安全关键字后点击查询，并验证页面刷新或结果区域仍可见。\n"
            "  总结页面上的主要按钮、筛选项、下拉框、图表、列表或表格内容；如果没有可操作控件，说明页面为只读展示。\n"
        )
    elif policy == "no_real_action":
        body = (
            "  这是可能触发业务录入、设备控制、告警处理或台账状态变更的高风险页面，只做安全观察和查询验证。\n"
            "  可以观察主要按钮、筛选项、下拉框和列表/表格内容；可以执行不会改变数据的查询、重置或展开查看。\n"
            "  禁止点击新增、编辑、保存、提交、确认、删除、处理告警、设备控制、导入、导出等会改变业务数据、现场设备或流程状态的按钮。\n"
            "  如果页面存在详情入口，只能在确认不会触发状态变更时打开查看；无法确认时跳过并在总结说明。\n"
        )
    else:
        body = (
            "  使用真实增删改查流程验证页面，但只操作本次自动创建的测试数据。\n"
            f"  测试数据名称前缀固定为 AUTO_CRUD_{test_key}_，后缀使用当前运行时间或随机短码，避免碰撞。\n"
            "  先确认页面加载完成，观察主要按钮、筛选项、下拉框和列表/表格内容。\n"
            "  查询：如果存在筛选输入框或下拉框，选择一个有效条件或输入刚创建的测试数据关键字，点击查询并验证列表刷新。\n"
            "  新增：只有在能可靠识别新增入口、必填字段和保存按钮时才创建测试数据；字段值优先使用测试数据名称、当前日期、首个有效下拉选项或安全默认值。\n"
            "  修改：只修改刚创建的测试数据，优先修改名称、备注、描述等文本字段，修改值追加 _EDITED，并验证保存后页面出现修改值。\n"
            "  删除：只删除刚创建的测试数据，必须确认删除成功或列表中不再出现该测试数据。\n"
            "  如果无法可靠推断某个写操作所需字段或按钮，跳过该阶段并在总结里说明原因；不要操作非本次创建的数据。\n"
        )
    return (
        "task: |\n"
        f"  进入{case.module_name} / {full_path}页面，地址是 {case.url}。\n"
        f"{body}"
        "assertions:\n"
        f"  - type: url_contains\n    value: \"{_assert_url_fragment(case.url)}\"\n"
    )


def write_api_discovered_tasks(
    cases: list[GeneratedCase],
    skipped: list[SkippedMenu],
    output_dir: Path,
    config: AgentConfig,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    defaults_path = output_dir / "_defaults.yaml"
    defaults_path.write_text(_defaults_yaml(config), encoding="utf-8")
    written.append(defaults_path)

    used_names: dict[str, int] = {}
    manifest: dict[str, Any] = {"cases": [], "skipped": []}
    for index, case in enumerate(cases, start=1):
        base = slugify_label("-".join([case.module_name, *case.menu_path]), f"case-{index:03d}")
        count = used_names.get(base, 0) + 1
        used_names[base] = count
        name = base if count == 1 else f"{base}-{count}"
        path = output_dir / f"{index:03d}_{name}.yaml"
        path.write_text(make_crud_task_yaml(case, config), encoding="utf-8")
        written.append(path)
        manifest["cases"].append({
            "file": path.name,
            "module": case.module_name,
            "module_code": case.module_code,
            "menu": case.menu_name,
            "menu_path": case.menu_path,
            "url": case.url,
            "menu_id": case.menu_id,
            "sys_module_code": case.sys_module_code,
        })

    for item in skipped:
        manifest["skipped"].append({
            "module": item.module_name,
            "module_code": item.module_code,
            "menu": item.menu_name,
            "menu_path": item.menu_path,
            "menu_id": item.menu_id,
            "reason": item.reason,
        })

    index_path = output_dir / "index.json"
    index_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    written.append(index_path)
    return written


def _get_json(
    url: str,
    *,
    access_token: str,
    cookie: str,
    res_id: str,
    referer: str,
) -> dict[str, Any]:
    headers = {
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "User-Agent": "Mozilla/5.0",
        "access-token": access_token,
    }
    if cookie:
        headers["Cookie"] = cookie
    if res_id:
        headers["resId"] = res_id
    if referer:
        headers["Referer"] = referer

    req = Request(url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GET {url} failed: HTTP {exc.code}: {body[:300]}") from exc
    except URLError as exc:
        raise RuntimeError(f"GET {url} failed: {exc}") from exc
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError(f"GET {url} returned non-object JSON")
    if data.get("code") not in (None, 200) and not data.get("success"):
        raise RuntimeError(f"GET {url} returned error: {data}")
    return data


def _payload_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data")
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("records", "list", "items", "rows"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        return [data]
    return []


def _defaults_yaml(config: AgentConfig) -> str:
    lines = [
        f"url: {config.url}",
        "allow_domains:",
    ]
    for domain in config.allow_domains:
        lines.append(f"  - {domain}")
    lines.extend([
        "",
        f"max_steps: {config.max_steps}",
        f"headed: {str(config.headed).lower()}",
        f"navigation_timeout_ms: {config.navigation_timeout_ms}",
    ])
    if config.storage_state_path:
        lines.append(f"storage_state: {config.storage_state_path.as_posix()}")
    if config.trace_dir:
        lines.append(f"trace_dir: {config.trace_dir.as_posix()}")
    lines.extend([
        "",
        "variables:",
        f"  base_url: {config.url}",
        "  username: ${LUBAN_USERNAME}",
        "  password: ${LUBAN_PASSWORD}",
        "",
    ])
    return "\n".join(lines)


def _join_origin_path(page_base_url: str, module_url: str, menu_url: str) -> str:
    if _is_absolute_url(module_url):
        prefix = module_url
    else:
        prefix = f"{_trim_slash(page_base_url)}/{module_url.lstrip('/')}"
    if not menu_url or menu_url == "/#":
        return prefix
    if "#" in prefix:
        return f"{prefix.rstrip('/')}/{menu_url.lstrip('/')}"
    return f"{prefix.rstrip('/')}/{menu_url.lstrip('/')}"


def _clean_url_part(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme and parsed.netloc:
        value = parsed.path
    value = value.split("?", 1)[0]
    value = value.strip("/")
    if value in {"#", ""}:
        return ""
    return value


def _assert_url_fragment(url: str) -> str:
    parsed = urlparse(url)
    if parsed.fragment:
        return parsed.fragment
    if parsed.path:
        return parsed.path
    return url


def _is_absolute_url(url: str) -> bool:
    parsed = urlparse(url or "")
    return bool(parsed.scheme and parsed.netloc)


def _none_if_blank(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int_value(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _trim_slash(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))
    return re.sub(r"/+$", "", url)
