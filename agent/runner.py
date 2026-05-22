"""主循环：调用 OpenAI 兼容 LLM，分发工具调用，重试 + 错误恢复 + 断言。"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openai import APIError, OpenAI, RateLimitError
from playwright.sync_api import Page

from . import assertions as assertions_mod
from .browser import assert_allowed_url, open_browser
from .config import AgentConfig
from .observe import observe_json
from .tools import ToolError, dispatch, tool_schema
from .tracer import Tracer


SYSTEM_PROMPT = (
    "You are a browser automation agent. Use the provided tools to inspect and operate the page. "
    "Always call `observe` first or after any DOM mutation to get fresh element_ids.\n\n"
    "URL is a strong signal: if the task text gives you a target URL (full https:// or a {var} that expands to one), prefer `navigate(url=...)` to jump there directly. Do NOT try to reach the same page by clicking through sidebar/menus — app routing is unreliable and you will get lost.\n\n"
    "Custom dropdowns / comboboxes (Element UI, AntD, NaiveUI, etc.):\n"
    "  STRONGLY PREFER `dropdown_pick(trigger_element_id, index|query)` — it clicks the trigger, "
    "  waits for the popup, and picks the option in ONE atomic call. If you only need to choose any "
    "  valid option, omit index/query and the tool will pick the first valid option automatically. "
    "  After it returns, the result starts with [picked: \"<actual text>\"] — verify it matches what you wanted.\n"
    "  Only fall back to manual click+wait+pick_overlay/pick_by_text if dropdown_pick fails.\n\n"
    "Tool result contract: after a successful click/pick, the result line starts with "
    "[picked: \"<text>\"] so you can verify what you actually selected.\n\n"
    "If a dropdown shows '暂无数据' / 'No data', you typed into a search box that filtered everything out — "
    "clear it (input text='') and retry.\n\n"
    "Tabs / page tabs: when the task asks to click a tab such as `作业人员tab页签`, use `pick_by_text(query=\"作业人员\")`, then observe and verify the tab content changed before calling done.\n\n"
    "Other rules:\n"
    "- Stay within allowed domains.\n"
    "- Never invent or guess usernames/passwords. If a login page needs credentials, call input on the visible fields; the runner will use configured credentials for login fields.\n"
    "- Do NOT repeat the exact same tool+args; change approach if a step had no effect.\n"
    "- When done, call `done` with a concise summary."
)

MAX_TOOL_RESULT_CHARS = 12000
MAX_HISTORY_MESSAGES = 24


@dataclass
class AgentResult:
    status: str  # "passed" | "failed" | "error"
    summary: str
    failed_assertions: list[str] = field(default_factory=list)
    trace_dir: Path | None = None
    error: str | None = None

    def __bool__(self) -> bool:
        return self.status == "passed"


def _trim_history(messages: list[dict[str, Any]]) -> None:
    if len(messages) <= MAX_HISTORY_MESSAGES:
        return
    keep_tail = 8
    head_end = len(messages) - keep_tail
    for i in range(2, head_end):
        msg = messages[i]
        if msg.get("role") == "tool" and isinstance(msg.get("content"), str) and len(msg["content"]) > 500:
            msg["content"] = msg["content"][:500] + " ...[truncated]"


def _call_model(client, model, messages, tools):
    last_exc = None
    for attempt in range(4):
        try:
            return client.chat.completions.create(
                model=model, messages=messages, tools=tools,
                tool_choice="auto", stream=False,
            )
        except RateLimitError as exc:
            last_exc = exc; time.sleep(2 ** attempt)
        except APIError as exc:
            last_exc = exc
            if attempt == 3: raise
            time.sleep(1.5 * (attempt + 1))
    if last_exc: raise last_exc
    raise RuntimeError("Model call failed without exception")


def _short_result_preview(result: str) -> str:
    """提取 [picked: ...] 行或开头 80 字符用于打印。"""
    if not isinstance(result, str):
        return ""
    if result.startswith("[picked:"):
        first_line = result.split("\n", 1)[0]
        return first_line[:160]
    return result[:80].replace("\n", " ")


def _is_login_page(page: Page) -> bool:
    try:
        url = (page.url or "").lower()
    except Exception:
        return False
    return "/sso" in url or "/login" in url


def _input_locator(page: Page, args: dict[str, Any]):
    if args.get("element_id"):
        return page.locator(f'[data-agent-id="{args["element_id"]}"]').first
    target = args.get("target") or {}
    selector = target.get("selector") if isinstance(target, dict) else None
    if selector:
        return page.locator(str(selector)).first
    return None


def _input_meta(page: Page, args: dict[str, Any]) -> dict[str, str]:
    loc = _input_locator(page, args)
    if loc is None:
        return {}
    try:
        return loc.evaluate("""el => ({
          tag: String(el.tagName || '').toLowerCase(),
          type: String(el.getAttribute('type') || '').toLowerCase(),
          placeholder: String(el.getAttribute('placeholder') || '').toLowerCase(),
          name: String(el.getAttribute('name') || '').toLowerCase(),
          id: String(el.getAttribute('id') || '').toLowerCase(),
          autocomplete: String(el.getAttribute('autocomplete') || '').toLowerCase()
        })""") or {}
    except Exception:
        return {}


def _looks_like_password_input(meta: dict[str, str]) -> bool:
    haystack = " ".join(str(v) for v in meta.values()).lower()
    return meta.get("type") == "password" or "password" in haystack or "密码" in haystack


def _looks_like_username_input(meta: dict[str, str]) -> bool:
    haystack = " ".join(str(v) for v in meta.values()).lower()
    return any(token in haystack for token in ("user", "username", "account", "login", "账号", "用户", "手机", "用户名"))


def _credential(config: AgentConfig, key: str) -> str:
    return (
        config.variables.get(key)
        or config.variables.get(f"luban_{key}")
        or ""
    )


def _apply_configured_credentials(page: Page, name: str, args: dict[str, Any], config: AgentConfig) -> dict[str, Any]:
    if name != "input" or not _is_login_page(page):
        return args

    meta = _input_meta(page, args)
    if not meta:
        return args

    out = dict(args)
    if _looks_like_password_input(meta):
        password = _credential(config, "password")
        if not password:
            raise ToolError("登录页需要密码，但配置变量 password 为空；拒绝猜测密码")
        out["text"] = password
    elif _looks_like_username_input(meta):
        username = _credential(config, "username")
        if not username:
            raise ToolError("登录页需要用户名，但配置变量 username 为空；拒绝猜测用户名")
        out["text"] = username
    return out


def _redact_args_for_log(page: Page, name: str, args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    if name == "input":
        meta = _input_meta(page, args)
        target = args.get("target") or {}
        selector = target.get("selector") if isinstance(target, dict) else ""
        if _looks_like_password_input(meta) or "password" in str(selector).lower() or "密码" in str(selector):
            out["text"] = "***"
    return out


def _pre_step_args(step: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    name = step.get("tool") or step.get("name")
    if not name:
        raise ValueError(f"pre_steps 条目缺少 tool/name: {step!r}")
    args = {k: v for k, v in step.items() if k not in {"tool", "name", "optional"}}
    return str(name), args


def _run_pre_steps(page: Page, config: AgentConfig, tracer: Tracer) -> None:
    if not config.pre_steps:
        return

    for idx, step in enumerate(config.pre_steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"pre_steps[{idx}] 必须是 dict，实际为 {step!r}")
        name, args = _pre_step_args(step)
        args = _apply_configured_credentials(page, name, args, config)
        log_args = _redact_args_for_log(page, name, args)
        print(f"[pre {idx}] {name}({log_args})")
        tracer.log({"event": "pre_step_call", "index": idx, "tool": name, "args": log_args})
        try:
            result = dispatch(
                page, name, args, config.allow_domains,
                on_screenshot=lambda lbl=f"pre_{idx}_{name}": tracer.snapshot(page, lbl),
            )
        except ToolError as exc:
            if step.get("optional"):
                print(f"          -> SKIP optional pre_step: {exc}")
                tracer.log({
                    "event": "pre_step_skip",
                    "index": idx,
                    "tool": name,
                    "error": str(exc),
                    "url": page.url,
                })
                continue
            tracer.log({"event": "pre_step_error", "index": idx, "tool": name, "error": str(exc), "url": page.url})
            raise RuntimeError(f"pre_steps[{idx}] {name} 失败: {exc}") from exc

        preview = _short_result_preview(result)
        if preview:
            print(f"          -> {preview}")
        tracer.snapshot(page, f"pre_{idx}_{name}")
        tracer.log({"event": "pre_step_ok", "index": idx, "tool": name, "url": page.url, "preview": preview})




def _auto_login_if_needed(page, config: AgentConfig) -> bool:
    """登录页检测：URL 含 /sso/ 或 /login 时，用 variables 里的 username/password 自动登录。
    成功返回 True；条件不满足或失败时返回 False，由 LLM 接管。
    """
    import time
    try:
        cur_url = page.url or ""
    except Exception:
        return False
    if "/sso/" not in cur_url and "/login" not in cur_url.lower():
        return False

    username = (
        config.variables.get("username")
        or config.variables.get("luban_username")
        or ""
    )
    password = (
        config.variables.get("password")
        or config.variables.get("luban_password")
        or ""
    )
    if not username or not password:
        print("[auto-login] 检测到登录页但 variables 没有 username/password，跳过自动登录")
        return False

    try:
        # 用户名输入框：placeholder 含 用户/账号 或第一个非 password 的 input
        user_loc = page.locator(
            'input[placeholder*="用户"], input[placeholder*="账号"], '
            'input[type="text"]:visible'
        ).first
        user_loc.fill(username, timeout=5000)

        pwd_loc = page.locator('input[type="password"]:visible').first
        pwd_loc.fill(password, timeout=5000)

        # 登录按钮
        try:
            page.locator('button:has-text("登录")').first.click(timeout=5000)
        except Exception:
            page.locator('button:has-text("Login")').first.click(timeout=5000)

        # 等跳转或企业选择弹窗出现
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        for _ in range(20):
            try:
                if page.locator('text=切换企业').count() > 0:
                    print("[auto-login] 登录后检测到企业选择弹窗")
                    return True
            except Exception:
                pass
            if "/sso/" not in (page.url or ""):
                break
            time.sleep(0.5)

        # 简单判断：URL 不再在 /sso/，视为登录成功
        if "/sso/" in (page.url or ""):
            print("[auto-login] 提交后仍在 sso 页，登录可能失败，交给 LLM 接管")
            return False
        print(f"[auto-login] 登录成功，URL: {page.url}")
        return True
    except Exception as exc:
        print(f"[auto-login] 自动登录异常: {exc}，交给 LLM 接管")
        return False




def _click_first_visible_button(page, labels: tuple[str, ...]) -> bool:
    for label in labels:
        try:
            loc = page.locator(f'button:has-text("{label}")')
            count = min(loc.count(), 8)
        except Exception:
            continue
        for idx in range(count):
            button = loc.nth(idx)
            try:
                if not button.is_visible(timeout=500):
                    continue
                disabled = button.evaluate(
                    """el => el.disabled === true
                    || el.getAttribute('disabled') !== null
                    || el.getAttribute('aria-disabled') === 'true'
                    || String(el.className || '').toLowerCase().includes('disabled')"""
                )
                if disabled:
                    continue
                button.click(force=True, timeout=3000)
                return True
            except Exception:
                continue
    return False


def _click_last_visible_button(page) -> bool:
    try:
        loc = page.locator("button")
        count = loc.count()
    except Exception:
        return False
    for idx in range(count - 1, -1, -1):
        button = loc.nth(idx)
        try:
            button.click(force=True, timeout=3000)
            return True
        except Exception:
            continue
    return False


def _auto_pick_enterprise_if_needed(page) -> bool:
    """登录后如果出现"切换企业"对话框，自动选第一个企业并确认。
    LLM 不用关心这一步。
    """
    import time
    try:
        # 检测对话框
        dialog = page.locator('text=切换企业').first
        if dialog.count() == 0:
            return False
        dialog.wait_for(state="visible", timeout=2000)
    except Exception:
        return False

    try:
        print("[auto-enterprise] 检测到切换企业对话框，自动选第一个企业")
        dispatch(
            page,
            "dropdown_pick",
            {"target": {"selector": 'input[placeholder*="请选择企业"]'}},
            [],
        )

        # 点确定
        for _ in range(4):
            clicked = _click_last_visible_button(page)
            if not clicked:
                clicked = _click_first_visible_button(page, ("确定", "确认", "进入"))
            if clicked:
                time.sleep(2.0)
            if "/sso/" not in (page.url or ""):
                break

        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        for _ in range(20):
            if "/sso/" not in (page.url or ""):
                break
            time.sleep(0.5)
        if "/sso/" in (page.url or ""):
            print(f"[auto-enterprise] 企业已选择，但仍停留在 sso，URL: {page.url}")
            return False
        print(f"[auto-enterprise] 企业选择完成，URL: {page.url}")
        return True
    except Exception as exc:
        print(f"[auto-enterprise] 异常 {exc}，交给 LLM")
        return False


def _require_llm_config(config: AgentConfig) -> None:
    missing = []
    if not config.llm_api_key:
        missing.append("OPENAI_API_KEY")
    if not config.llm_base_url:
        missing.append("OPENAI_BASE_URL")
    if not config.llm_model:
        missing.append("OPENAI_MODEL")
    if missing:
        joined = ", ".join(missing)
        raise RuntimeError(
            f"缺少 LLM 环境变量: {joined}。请在 .env 中配置 "
            "OPENAI_API_KEY、OPENAI_BASE_URL、OPENAI_MODEL。"
        )


def _run_loop(page: Page, config: AgentConfig, tracer: Tracer) -> str:
    _require_llm_config(config)

    client = OpenAI(api_key=config.llm_api_key, base_url=config.llm_base_url)
    tools = tool_schema()

    initial_state = observe_json(page)
    tracer.snapshot(page, "initial")
    tracer.log({"event": "initial_observe", "url": page.url})

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"Task: {config.task}\n\n"
            f"Allowed domains: {', '.join(config.allow_domains)}\n"
            f"Initial page observation:\n{initial_state}"
        )},
    ]
    recent_calls: list[str] = []

    for step in range(1, config.max_steps + 1):
        _trim_history(messages)
        response = _call_model(client, config.llm_model, messages, tools)
        message = response.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        tool_calls = message.tool_calls or []

        if not tool_calls:
            content = message.content or ""
            tracer.log({"event": "model_final", "content": content})
            return content

        for tool_call in tool_calls:
            name = tool_call.function.name
            try:
                args = json.loads(tool_call.function.arguments or "{}")
            except json.JSONDecodeError as exc:
                tracer.log({"event": "bad_args", "tool": name, "raw": tool_call.function.arguments})
                messages.append({"role": "tool", "tool_call_id": tool_call.id,
                                 "content": f"参数 JSON 解析失败: {exc}"})
                continue

            try:
                args = _apply_configured_credentials(page, name, args, config)
            except ToolError as exc:
                result = f"ERROR: {exc}"
                print(f"[step {step}] {name}({_redact_args_for_log(page, name, args)})")
                print(f"          -> ERROR: {exc}")
                tracer.log({"event": "tool_error", "tool": name, "error": str(exc)})
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result,
                })
                continue

            log_args = _redact_args_for_log(page, name, args)
            print(f"[step {step}] {name}({log_args})")
            tracer.log({"event": "tool_call", "tool": name, "args": log_args})

            try:
                result = dispatch(
                    page, name, args, config.allow_domains,
                    on_screenshot=lambda lbl=name: tracer.snapshot(page, lbl),
                )
            except ToolError as exc:
                result = f"ERROR: {exc}"
                print(f"          -> ERROR: {exc}")
                tracer.log({"event": "tool_error", "tool": name, "error": str(exc)})
            else:
                tracer.snapshot(page, name)
                preview = _short_result_preview(result)
                if preview:
                    print(f"          -> {preview}")
                if name not in {"observe", "list_overlay", "screenshot", "get_text"}:
                    tracer.log({"event": "tool_ok", "tool": name, "url": page.url,
                                "preview": preview})

            if name == "done":
                tracer.log({"event": "done", "summary": result})
                return result

            sig = f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"
            recent_calls.append(sig)
            if len(recent_calls) > 6:
                recent_calls.pop(0)
            hard_loop = len(recent_calls) >= 5 and len(set(recent_calls[-5:])) == 1
            same_tail = len(recent_calls) >= 3 and len(set(recent_calls[-3:])) == 1
            if hard_loop:
                msg = f"[loop-breaker] 检测到 5 次完全相同的动作 {sig}，熔断退出。"
                tracer.log({"event": "loop_break", "sig": sig})
                tracer.summary(msg)
                return msg
            if same_tail:
                loop_hint = (
                    "\n\n[loop-detector] 最近三步动作完全相同。换策略："
                    "用 dropdown_pick 一次性完成下拉选择，不要分多步。"
                )
                result = (result if isinstance(result, str) else str(result)) + loop_hint

            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": result[:MAX_TOOL_RESULT_CHARS] if isinstance(result, str) else str(result),
            })

    raise TimeoutError(f"达到最大步数 {config.max_steps} 仍未完成任务")


def run_agent_on_page(
    config: AgentConfig,
    page: Page,
    *,
    prepare_session: bool = True,
    navigate_start: bool = True,
) -> AgentResult:
    trace_root = config.trace_dir or (Path("traces") if config.save_trace else None)
    tracer = Tracer(trace_root, enabled=config.save_trace)
    tracer.log({"event": "run_start", "task": config.task, "url": config.url})

    summary = ""
    failed_assertions: list[str] = []
    error: str | None = None

    page.set_default_navigation_timeout(config.navigation_timeout_ms)
    page.set_default_timeout(15000)

    try:
        if navigate_start:
            page.goto(config.url, wait_until="domcontentloaded")
            assert_allowed_url(page, config.allow_domains)
        if config.pre_steps:
            _run_pre_steps(page, config, tracer)
        elif prepare_session:
            # Legacy Luban fallback: only prepare login/enterprise when requested.
            _auto_login_if_needed(page, config)
            tracer.snapshot(page, 'after_auto_login')
            _auto_pick_enterprise_if_needed(page)
            tracer.snapshot(page, 'after_auto_enterprise')
        summary = _run_loop(page, config, tracer)
    except Exception as exc:
        error = repr(exc)
        tracer.snapshot(page, "error")
        tracer.save_html(page, "error")
        tracer.log({"event": "fatal", "error": error})
    try:
        failed_assertions = assertions_mod.evaluate(page, config.assertions)
    except Exception as exc:
        failed_assertions = [f"assertion eval crashed: {exc}"]

    if error:
        status = "error"
    elif failed_assertions:
        status = "failed"
    else:
        status = "passed"

    result = AgentResult(
        status=status, summary=summary, failed_assertions=failed_assertions,
        trace_dir=getattr(tracer, "dir", None) if tracer.enabled else None,
        error=error,
    )
    tracer.log({"event": "run_end", "status": status, "failed_assertions": failed_assertions})
    tracer.summary(f"status={status}\nsummary={summary}\nfailed={failed_assertions}\nerror={error or ''}")
    return result


def run_agent(config: AgentConfig) -> AgentResult:
    trace_root = config.trace_dir or (Path("traces") if config.save_trace else None)
    tracer = Tracer(trace_root, enabled=config.save_trace)
    tracer.log({"event": "run_start", "task": config.task, "url": config.url})

    summary = ""
    failed_assertions: list[str] = []
    error: str | None = None

    with open_browser(config) as (_browser, _context, page):
        try:
            if config.pre_steps:
                _run_pre_steps(page, config, tracer)
            else:
                # 兼容旧鲁班用例：未配置 pre_steps 时才启用硬编码兜底。
                _auto_login_if_needed(page, config)
                tracer.snapshot(page, 'after_auto_login')
                _auto_pick_enterprise_if_needed(page)
                tracer.snapshot(page, 'after_auto_enterprise')
            summary = _run_loop(page, config, tracer)
        except Exception as exc:
            error = repr(exc)
            tracer.snapshot(page, "error")
            tracer.save_html(page, "error")
            tracer.log({"event": "fatal", "error": error})
        try:
            failed_assertions = assertions_mod.evaluate(page, config.assertions)
        except Exception as exc:
            failed_assertions = [f"assertion eval crashed: {exc}"]

    if error:
        status = "error"
    elif failed_assertions:
        status = "failed"
    else:
        status = "passed"

    result = AgentResult(
        status=status, summary=summary, failed_assertions=failed_assertions,
        trace_dir=getattr(tracer, "dir", None) if tracer.enabled else None,
        error=error,
    )
    tracer.log({"event": "run_end", "status": status, "failed_assertions": failed_assertions})
    tracer.summary(f"status={status}\nsummary={summary}\nfailed={failed_assertions}\nerror={error or ''}")
    return result
