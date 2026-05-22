"""OpenAI 兼容 function-calling 工具集：定义 + 调度。"""
from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse, urlunparse

from playwright.sync_api import Page

from .browser import assert_allowed_url
from .observe import observe_json, overlay_json


# 各家 UI 库的下拉容器（更具体）
OVERLAY_CONTAINER_SEL_LIST = [
    ".el-select-dropdown:visible",
    ".el-cascader-panel:visible",
    ".ant-select-dropdown:visible",
    ".ant-cascader-menus:visible",
    ".n-base-select-menu:visible",          # NaiveUI
    "[data-lbui-comp='select-popup']:visible",
    "[data-lbui-comp='select-popup']",
    "[data-lbui-comp='select-dropdown']:visible",
    "[data-lbui-comp='select-dropdown']",
    "[data-lbui-comp='dropdown']:visible",
    "[data-lbui-comp='dropdown']",
    "[data-lbui-comp='popover']:visible",
    "[data-lbui-comp='popover']",
    "[class*='select-dropdown']:visible",
    "[class*='select-dropdown']",
    "[class*='dropdown-menu']:visible",
    "[class*='dropdown-menu']",
    "[class*='popper']:visible",
    "[class*='popper']",
    "[class*='select-menu']:visible",
    "[class*='select-menu']",
    "[class*='select-option']:visible",
    "[role='listbox']:visible",
    "[role='listbox']",
    "[role='menu']:visible",
    "[role='menu']",
]
# 下拉容器内的选项
OVERLAY_ITEM_SEL_LIST = [
    ".el-select-dropdown__item",
    ".ant-select-item",
    ".n-base-select-option",
    "[class*='select-popupDom-dropdownItem']",
    "[data-lbui-comp='select-option']",
    "[data-lbui-comp='option']",
    "[role='option']",
    "[class*='dropdown-item']",
    "[class*='option-item']",
    "[class*='select-option']",
    "[class*='menu-item']",
    "li",
]

INVALID_OPTION_TEXTS = {
    "",
    "暂无数据",
    "无数据",
    "没有数据",
    "no data",
    "no options",
    "loading",
    "加载中",
}


def normalize_key(key: str) -> str:
    key_map = {
        "ENTER": "Enter", "RETURN": "Enter", "ESC": "Escape", "ESCAPE": "Escape",
        "TAB": "Tab", "SPACE": "Space", "BACKSPACE": "Backspace",
        "DELETE": "Delete", "DEL": "Delete", "HOME": "Home", "END": "End",
        "PAGEUP": "PageUp", "PAGEDOWN": "PageDown",
        "UP": "ArrowUp", "DOWN": "ArrowDown", "LEFT": "ArrowLeft", "RIGHT": "ArrowRight",
        "ARROWUP": "ArrowUp", "ARROWDOWN": "ArrowDown",
        "ARROWLEFT": "ArrowLeft", "ARROWRIGHT": "ArrowRight",
        "CTRL": "Control", "CONTROL": "Control", "SHIFT": "Shift",
        "OPTION": "Alt", "ALT": "Alt", "META": "Meta", "CMD": "Meta", "COMMAND": "Meta",
    }
    return key_map.get(key.upper(), key)


def tool_schema() -> list[dict[str, Any]]:
    def fn(name, desc, properties, required):
        return {"type": "function", "function": {
            "name": name, "description": desc,
            "parameters": {"type": "object", "properties": properties, "required": required},
        }}

    return [
        fn("observe", "Re-scan the page; return URL/title/text/elements with element_id.", {}, []),
        fn("list_overlay", "Return ONLY elements inside currently visible popup/dropdown layers.", {}, []),
        fn("dropdown_pick",
           "ONE-CALL custom-dropdown selection. Clicks the trigger, waits, locates the popup, "
           "and picks an option by index/text, or the first valid option if neither is provided. "
           "Use this for Element UI / AntD / NaiveUI / Luban selects. Returns the text actually picked.",
           {
               "trigger_element_id": {"type": "string", "description": "element_id of the dropdown input/button"},
               "target": {"type": "object", "description": "Optional target selector object, e.g. {selector: 'input'}"},
               "index": {"type": "integer", "minimum": 0, "description": "0-based option index"},
               "query": {"type": "string", "description": "text to match (alternative to index)"},
           },
           []),
        fn("pick_overlay",
           "Click the N-th option (0-based) inside an already-open popup layer. "
           "Strict: errors if no popup container is open. Returns the picked text.",
           {"index": {"type": "integer", "minimum": 0}}, ["index"]),
        fn("click", "Click an element by element_id.",
           {"element_id": {"type": "string"},
            "target": {"type": "object", "description": "Optional target selector object, e.g. {selector: 'button'}"}},
           []),
        fn("input", "Clear and type text into an input by element_id.",
           {"element_id": {"type": "string"},
            "target": {"type": "object", "description": "Optional target selector object, e.g. {selector: 'input'}"},
            "text": {"type": "string"}},
           ["text"]),
        fn("press", "Press a keyboard key (Enter/Tab/Escape/ArrowDown ...).",
           {"key": {"type": "string"}}, ["key"]),
        fn("scroll", "Scroll the page (up/down/top/bottom).",
           {"direction": {"type": "string", "enum": ["up", "down", "top", "bottom"]},
            "amount": {"type": "integer", "minimum": 50, "maximum": 5000}}, ["direction"]),
        fn("hover", "Hover over an element by element_id.",
           {"element_id": {"type": "string"},
            "target": {"type": "object", "description": "Optional target selector object, e.g. {selector: 'button'}"}},
           []),
        fn("pick_by_text",
           "Click first visible item whose text matches the query. Returns the picked text.",
           {"query": {"type": "string"}, "tag": {"type": "string"}}, ["query"]),
        fn("select", "Select a native <option> by visible text/value, or the first valid option if value is omitted.",
           {"element_id": {"type": "string"},
            "target": {"type": "object", "description": "Optional target selector object, e.g. {selector: 'select'}"},
            "value": {"type": "string"}}, []),
        fn("navigate", "Navigate to a URL.", {"url": {"type": "string"}}, ["url"]),
        fn("get_text", "Return the inner text of an element by element_id.",
           {"element_id": {"type": "string"},
            "target": {"type": "object", "description": "Optional target selector object, e.g. {selector: 'h1'}"}},
           []),
        fn("screenshot", "Take a screenshot.", {}, []),
        fn("wait", "Pause 1-10 seconds.",
           {"seconds": {"type": "integer", "minimum": 1, "maximum": 10}}, ["seconds"]),
        fn("wait_for", "Wait until URL contains text, page text appears, or a selector is visible.",
           {
               "url_contains": {"type": "string"},
               "text": {"type": "string"},
               "selector": {"type": "string"},
               "timeout_ms": {"type": "integer", "minimum": 500, "maximum": 60000},
           }, []),
        fn("done", "Finish the task with a concise summary.",
           {"summary": {"type": "string"}}, ["summary"]),
    ]


class ToolError(RuntimeError):
    pass


def _locator(page: Page, element_id: str):
    return page.locator(f'[data-agent-id="{element_id}"]')


def _target_locator(page: Page, args: dict[str, Any], element_key: str = "element_id"):
    if args.get(element_key):
        loc = _locator(page, str(args[element_key]))
        if loc.count() == 0:
            raise ToolError(f"未找到 {element_key}={args[element_key]}，请重新 observe 获取新的 element_id")
        return loc

    target = args.get("target") or {}
    selector = target.get("selector") if isinstance(target, dict) else None
    if selector:
        loc = page.locator(str(selector))
        if loc.count() == 0:
            raise ToolError(f"未找到 selector={selector!r}")
        return loc.first

    raise ToolError(f"缺少 {element_key} 或 target.selector")


def _click_with_fallback(locator) -> None:
    try:
        locator.click(timeout=5000); return
    except Exception: pass
    try:
        locator.scroll_into_view_if_needed(timeout=2000); locator.click(timeout=5000); return
    except Exception: pass
    try:
        locator.click(force=True, timeout=5000); return
    except Exception: pass
    box = locator.bounding_box(timeout=2000)
    if not box:
        raise ToolError("元素无法定位 bounding box")
    page = locator.page
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def _wait_dom_stable(page: Page, timeout_ms: int = 3000) -> None:
    for state in ("domcontentloaded", "networkidle"):
        try: page.wait_for_load_state(state, timeout=timeout_ms)
        except Exception: pass
    time.sleep(0.3)


def _safe_inner_text(locator, default: str = "") -> str:
    try: return locator.inner_text(timeout=1500).strip()[:200]
    except Exception: return default


def _is_visible(locator) -> bool:
    try:
        return bool(locator.evaluate("""el => {
          const style = window.getComputedStyle(el);
          const rect = el.getBoundingClientRect();
          return style.visibility !== 'hidden' && style.display !== 'none'
            && rect.width > 0 && rect.height > 0
            && rect.bottom >= 0 && rect.right >= 0
            && rect.top <= window.innerHeight && rect.left <= window.innerWidth;
        }"""))
    except Exception:
        return False


def _looks_like_overlay_container(locator) -> bool:
    try:
        return bool(locator.evaluate("""el => {
          const style = window.getComputedStyle(el);
          const z = parseInt(style.zIndex || '0', 10);
          const cls = String(el.className || '').toLowerCase();
          const comp = String(el.getAttribute('data-lbui-comp') || '').toLowerCase();
          const role = String(el.getAttribute('role') || '').toLowerCase();
          const floating = ['fixed', 'absolute'].includes(style.position) || (!Number.isNaN(z) && z >= 10);
          const named = /dropdown|popper|select|option|cascader|menu|popover/.test(cls + ' ' + comp);
          return floating || named || role === 'listbox';
        }"""))
    except Exception:
        return False


def _looks_like_dropdown_trigger(locator) -> bool:
    try:
        return bool(locator.evaluate("""el => {
          const tag = String(el.tagName || '').toLowerCase();
          const role = String(el.getAttribute('role') || '').toLowerCase();
          const aria = String(el.getAttribute('aria-haspopup') || '').toLowerCase();
          const placeholder = String(el.getAttribute('placeholder') || '').toLowerCase();
          const cls = String(el.className || '').toLowerCase();
          const comp = String(el.getAttribute('data-lbui-comp') || '').toLowerCase();
          let parent = el.parentElement;
          let parentText = '';
          for (let i = 0; parent && i < 3; i++, parent = parent.parentElement) {
            parentText += ' ' + String(parent.className || '').toLowerCase();
            parentText += ' ' + String(parent.getAttribute('data-lbui-comp') || '').toLowerCase();
          }
          const haystack = [role, aria, placeholder, cls, comp, parentText].join(' ');
          if (role === 'menuitem' || aria === 'menu') return false;
          if (tag === 'select' || role === 'combobox' || aria === 'listbox') return true;
          return /select|combobox|请选择|选择/.test(haystack);
        }"""))
    except Exception:
        return False


def _is_valid_option(locator) -> bool:
    if not _is_visible(locator):
        return False
    try:
        state = locator.evaluate("""el => {
          const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase();
          const cls = String(el.className || '').toLowerCase();
          const disabled = el.disabled === true
            || el.getAttribute('disabled') !== null
            || el.getAttribute('aria-disabled') === 'true'
            || cls.includes('disabled');
          return { disabled, text };
        }""")
    except Exception:
        return False
    if isinstance(state, dict):
        text = str(state.get("text", "")).strip().lower()
        if state.get("disabled"):
            return False
        if text in INVALID_OPTION_TEXTS:
            return False
        return bool(text)
    return False


def _first_valid_item(items, start: int = 0):
    total = items.count()
    for idx in range(start, total):
        candidate = items.nth(idx)
        if _is_valid_option(candidate):
            return candidate
    return None


def _pick_option(locator) -> str:
    text = _safe_inner_text(locator, "<no-text>")
    _click_with_fallback(locator)
    time.sleep(0.3)
    return text


def _find_overlay_container(page: Page):
    """严格查找下拉容器：按 SEL 列表顺序，先 match 的胜出。返回 Locator 或 None。"""
    for sel in OVERLAY_CONTAINER_SEL_LIST:
        loc = page.locator(sel)
        n = loc.count()
        for i in range(n - 1, -1, -1):
            candidate = loc.nth(i)
            if _is_visible(candidate) and _looks_like_overlay_container(candidate):
                return candidate  # 最后一个 = 最上层
    return None


def _find_overlay_items(container):
    """在容器里按 ITEM SEL 列表找最具体的项集合。"""
    for sel in OVERLAY_ITEM_SEL_LIST:
        loc = container.locator(sel)
        if loc.count() > 0:
            return loc
    return None


def _pick_overlay_strict(page: Page, index: int) -> str:
    container = _find_overlay_container(page)
    if container is None:
        raise ToolError("没找到打开的下拉容器；请先 click 触发器或调用 dropdown_pick 一站式工具。")
    items = _find_overlay_items(container)
    if items is None or items.count() == 0:
        raise ToolError("下拉容器内没有选项。")
    target = _first_valid_item(items, start=index)
    if target is None:
        raise ToolError(f"从 index={index} 开始没有可选的有效下拉项")
    return _pick_option(target)


def _wait_overlay_container(page: Page, timeout_s: float = 5.0):
    deadline = time.time() + timeout_s
    container = None
    while time.time() < deadline:
        container = _find_overlay_container(page)
        if container is not None:
            return container
        time.sleep(0.1)
    return container


def auto_pick_dropdown_if_open(page: Page, trigger=None) -> str | None:
    if trigger is not None and not _looks_like_dropdown_trigger(trigger):
        return None
    container = _find_overlay_container(page)
    if container is None:
        return None
    items = _find_overlay_items(container)
    if items is None or items.count() == 0:
        return None
    target = _first_valid_item(items)
    if target is None:
        return None
    return _pick_option(target)


def _pick_from_open_dropdown(page: Page, args: dict[str, Any]) -> str | None:
    container = _find_overlay_container(page)
    if container is None:
        return None
    items = _find_overlay_items(container)
    if items is None or items.count() == 0:
        return None
    query = args.get("query")
    if query is not None:
        candidate = items.filter(has_text=query)
        if candidate.count() == 0:
            raise ToolError(f"下拉中找不到含文本 '{query}' 的项")
        target = _first_valid_item(candidate)
        if target is None:
            raise ToolError(f"下拉中含文本 '{query}' 的项都不可选")
    else:
        target = _first_valid_item(items, start=int(args.get("index", 0)))
        if target is None:
            raise ToolError("下拉中没有可选的有效选项")
    return _pick_option(target)


def _dropdown_pick(page: Page, args: dict[str, Any]) -> str:
    """端到端：click trigger → wait → 严格找容器 → 选项点击。"""
    already_open = _pick_from_open_dropdown(page, args)
    if already_open is not None:
        return already_open

    trigger_args = dict(args)
    if "trigger_element_id" in trigger_args:
        trigger_args["element_id"] = trigger_args.pop("trigger_element_id")
    trigger = _target_locator(page, trigger_args)
    _click_with_fallback(trigger)
    container = _wait_overlay_container(page, timeout_s=5.0)
    if container is None:
        # 有些自定义 Select 第一次 click 只聚焦，第二次才打开；也可能被前一步关闭。
        _click_with_fallback(trigger)
        container = _wait_overlay_container(page, timeout_s=3.0)
    if container is None:
        raise ToolError("点击 trigger 后没等到下拉容器出现")

    items = _find_overlay_items(container)
    if items is None or items.count() == 0:
        raise ToolError("下拉容器找到但没有选项")

    picked = _pick_from_open_dropdown(page, args)
    if picked is None:
        raise ToolError("下拉中没有可选的有效选项")
    return picked


def _select_native(loc, value: str | None) -> str:
    if value:
        try:
            loc.select_option(value=value, timeout=5000)
        except Exception:
            loc.select_option(label=value, timeout=5000)
        return value

    option = loc.evaluate("""el => {
      const invalid = new Set(['', '暂无数据', '无数据', '没有数据', 'no data', 'no options']);
      for (const opt of Array.from(el.options || [])) {
        const text = (opt.innerText || opt.textContent || '').replace(/\\s+/g, ' ').trim();
        if (!opt.disabled && text && !invalid.has(text.toLowerCase())) {
          return { value: opt.value, label: text };
        }
      }
      return null;
    }""")
    if not option:
        raise ToolError("原生 select 中没有可选的有效 option")
    loc.select_option(value=option["value"], timeout=5000)
    return str(option.get("label") or option["value"])


def _preserve_current_query_for_hash_route(page: Page, url: str) -> str:
    """Luban 登录后会把 encryptionToken 放在 query；直跳 hash 路由时要保留它。"""
    try:
        target = urlparse(url)
        current = urlparse(page.url)
    except Exception:
        return url
    if not target.scheme or not target.netloc or target.query or not target.fragment:
        return url
    if target.scheme != current.scheme or target.netloc != current.netloc or not current.query:
        return url
    return urlunparse((target.scheme, target.netloc, target.path or "/", target.params, current.query, target.fragment))


def _wait_for(page: Page, args: dict[str, Any]) -> str:
    timeout_ms = int(args.get("timeout_ms", 10000))
    deadline = time.time() + max(0.5, min(timeout_ms, 60000) / 1000)
    last_state = ""

    while time.time() < deadline:
        if args.get("url_contains"):
            value = str(args["url_contains"])
            if value in (page.url or ""):
                return f"wait_for matched url_contains={value!r}"
            last_state = f"url={page.url!r}"

        if args.get("selector"):
            selector = str(args["selector"])
            loc = page.locator(selector)
            try:
                if loc.count() > 0:
                    loc.first.wait_for(state="visible", timeout=300)
                    return f"wait_for matched selector={selector!r}"
            except Exception:
                pass
            last_state = f"selector={selector!r} not visible"

        if args.get("text"):
            text = str(args["text"])
            try:
                body = page.locator("body").inner_text(timeout=500)
            except Exception:
                body = ""
            if text in body:
                return f"wait_for matched text={text!r}"
            last_state = f"text={text!r} not found"

        time.sleep(0.2)

    raise ToolError(f"wait_for 超时: {last_state or '没有提供等待条件'}")


def _pick_by_text_native(page: Page, query: str, tag: str | None) -> str:
    """先在 overlay 内、再在主 frame、最后所有 iframe 里找含 query 的可点击元素。
    使用 get_by_text 优先返回 leaf，避免点到 body 祖先。
    """
    contexts = []

    # 1) overlay 优先
    container = _find_overlay_container(page)
    if container is not None:
        contexts.append(container)

    # 2) 所有 frame（主 frame + iframes）
    try:
        for fr in page.frames:
            contexts.append(fr)
    except Exception:
        contexts.append(page)

    for ctx in contexts:
        try:
            loc = ctx.get_by_text(query, exact=False)
        except Exception:
            continue
        try:
            n = loc.count()
        except Exception:
            continue
        if n == 0:
            continue
        if tag:
            for i in range(min(n, 10)):
                cand = loc.nth(i)
                try:
                    ancestor = cand.locator(f"xpath=ancestor-or-self::{tag}").first
                    if ancestor.count() > 0:
                        text = _safe_inner_text(ancestor, query)
                        _click_with_fallback(ancestor)
                        return text
                except Exception:
                    continue
        target = loc.first
        text = _safe_inner_text(target, query)
        try:
            _click_with_fallback(target)
            return text
        except Exception:
            continue

    raise ToolError(f"页面（含所有 frame）找不到含文本 '{query}' 的元素")

def dispatch(page: Page, name: str, args: dict[str, Any], allow_domains: list[str], on_screenshot=None) -> str:
    picked_text: str | None = None
    try:
        if name == "observe":
            return observe_json(page)
        if name == "list_overlay":
            return overlay_json(page)

        if name == "dropdown_pick":
            picked_text = _dropdown_pick(page, args)
        elif name == "pick_overlay":
            picked_text = _pick_overlay_strict(page, int(args.get("index", 0)))
        elif name == "pick_by_text":
            picked_text = _pick_by_text_native(page, args["query"], args.get("tag"))
        elif name == "click":
            loc = _target_locator(page, args)
            _click_with_fallback(loc)
            picked_text = auto_pick_dropdown_if_open(page, trigger=loc)
        elif name == "input":
            loc = _target_locator(page, args)
            loc.fill("", timeout=5000)
            loc.fill(args["text"], timeout=10000)
        elif name == "press":
            page.keyboard.press(normalize_key(args["key"]))
        elif name == "scroll":
            direction = args["direction"]
            amount = int(args.get("amount", 600))
            if direction == "down": page.mouse.wheel(0, amount)
            elif direction == "up": page.mouse.wheel(0, -amount)
            elif direction == "top": page.evaluate("window.scrollTo(0, 0)")
            elif direction == "bottom": page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            else: raise ToolError(f"未知 scroll direction: {direction}")
        elif name == "hover":
            _target_locator(page, args).hover(timeout=10000)
        elif name == "select":
            loc = _target_locator(page, args)
            picked_text = _select_native(loc, args.get("value"))
        elif name == "navigate":
            page.goto(_preserve_current_query_for_hash_route(page, args["url"]), wait_until="domcontentloaded")
            _wait_dom_stable(page)
        elif name == "get_text":
            text = _target_locator(page, args).inner_text(timeout=5000)
            return text.strip()[:2000]
        elif name == "screenshot":
            path = on_screenshot() if on_screenshot else None
            return f"screenshot saved: {path}" if path else "screenshot taken"
        elif name == "wait":
            time.sleep(max(1, min(int(args.get("seconds", 2)), 10)))
        elif name == "wait_for":
            return _wait_for(page, args)
        elif name == "done":
            return str(args.get("summary", ""))
        else:
            raise ToolError(f"未知工具: {name}")
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(f"{name} 调用失败: {exc}") from exc

    assert_allowed_url(page, allow_domains)
    time.sleep(0.2)
    base = observe_json(page)
    if picked_text is not None:
        return f'[picked: "{picked_text}"]\n{base}'
    return base
