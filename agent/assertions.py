"""测试断言：YAML 中描述的后置条件求值，返回失败项列表。"""
from __future__ import annotations

import time
from typing import Any

from playwright.sync_api import Page


SUPPORTED_TYPES = {"url_contains", "page_text_contains", "element_visible", "title_contains"}

import re

# 自然语言断言模式 → 内部 type-keyed 结构
# 规则：每个 pattern 是 (正则, 生成 dict 的函数)。正则 group(1) = 目标字符串。
_NL_PATTERNS = [
    # URL 包含 X / 网址包含 X / url contains X
    (re.compile(r"^(?:页面)?(?:url|URL|网址|地址)\s*(?:应)?(?:当|该)?(?:包含|含有|有|contains?)\s*[:：]?\s*[\"\u201c\u300c]?(.+?)[\"\u201d\u300d]?\s*$", re.I),
     lambda m: {"type": "url_contains", "value": m.group(1).strip()}),
    # 标题包含 X / title contains X
    (re.compile(r"^(?:浏览器)?(?:标题|title|页面标题)\s*(?:应)?(?:当|该)?(?:包含|含有|有|contains?)\s*[:：]?\s*[\"\u201c\u300c]?(.+?)[\"\u201d\u300d]?\s*$", re.I),
     lambda m: {"type": "title_contains", "value": m.group(1).strip()}),
    # 页面文本/内容包含 X / 页面包含 X / page contains X
    (re.compile(r"^(?:页面|page)(?:的)?(?:文本|文字|内容|text|content)?\s*(?:应)?(?:当|该)?(?:包含|含有|有|contains?)\s*[:：]?\s*[\"\u201c\u300c]?(.+?)[\"\u201d\u300d]?\s*$", re.I),
     lambda m: {"type": "page_text_contains", "value": m.group(1).strip()}),
    # 看到/能看到/显示/可见 X
    (re.compile(r"^(?:能?看到|显示|可见|出现|see|visible)\s*(?:了)?\s*[:：]?\s*[\"\u201c\u300c]?(.+?)[\"\u201d\u300d]?\s*$", re.I),
     lambda m: {"type": "element_visible", "text": m.group(1).strip()}),
    # X 可见 / X 显示
    (re.compile(r"^[\"\u201c\u300c]?(.+?)[\"\u201d\u300d]?\s*(?:可见|显示|出现)$", re.I),
     lambda m: {"type": "element_visible", "text": m.group(1).strip()}),
]


def parse_nl_assertion(line: str) -> dict | None:
    """把一行自然语言转成 type-keyed assertion dict。无法匹配返回 None。"""
    s = line.strip().rstrip("。.")
    if not s:
        return None
    for pat, fn in _NL_PATTERNS:
        m = pat.match(s)
        if m:
            return fn(m)
    return None


def normalize_assertions(raw: list) -> list[dict]:
    """接收原始 assertions 列表（混合 dict / 自然语言字符串），统一成 dict 列表。
    无法解析的字符串会被替换为一个特殊 dict，求值时报告失败。
    """
    out: list[dict] = []
    for item in raw or []:
        if isinstance(item, dict):
            out.append(item)
        elif isinstance(item, str):
            parsed = parse_nl_assertion(item)
            if parsed is None:
                out.append({"type": "__unparsed__", "raw": item})
            else:
                out.append(parsed)
        else:
            out.append({"type": "__unparsed__", "raw": repr(item)})
    return out




_COLLECT_TEXT_JS = r"""
() => {
  const out = [];
  const visit = (doc) => {
    if (!doc) return;
    try {
      const t = doc.documentElement && doc.documentElement.innerText;
      if (t) out.push(t);
    } catch (e) {}
    // 同 doc 内的 shadow roots
    try {
      const all = doc.querySelectorAll('*');
      for (const el of all) {
        if (el.shadowRoot) {
          try {
            const t = el.shadowRoot.textContent;
            if (t) out.push(t);
          } catch (e) {}
        }
      }
    } catch (e) {}
    // iframe
    try {
      const iframes = doc.querySelectorAll('iframe, frame');
      for (const f of iframes) {
        try {
          if (f.contentDocument) visit(f.contentDocument);
        } catch (e) {}
      }
    } catch (e) {}
  };
  visit(document);
  return out.join('\n');
}
"""


def _stabilize(page: Page) -> None:
    for _ in range(3):
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3000)
            break
        except Exception:
            time.sleep(0.3)
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Exception:
        pass
    time.sleep(0.5)


def _safe(fn, default=""):
    try:
        return fn()
    except Exception:
        try:
            time.sleep(0.5)
            return fn()
        except Exception:
            return default


def _read_all_text(page: Page) -> str:
    """递归 iframe + shadow DOM 拿所有 innerText/textContent。"""
    try:
        text = page.evaluate(_COLLECT_TEXT_JS) or ""
        if text:
            return text
    except Exception:
        pass
    # Playwright frame API 兜底
    parts = []
    try:
        for fr in page.frames:
            try:
                t = fr.locator("body").text_content(timeout=1500)
                if t:
                    parts.append(t)
            except Exception:
                pass
    except Exception:
        pass
    return "\n".join(parts)


def _read_text_with_retry(page: Page, must_contain: list[str], retries: int = 6, interval: float = 1.0) -> str:
    """轮询读取页面文本，直到所有目标关键词都出现，或重试用尽。"""
    text = ""
    for attempt in range(retries):
        text = _read_all_text(page)
        if all((kw in text) for kw in must_contain if kw):
            return text
        time.sleep(interval)
    return text


def evaluate(page: Page, assertions: list[dict[str, Any]]) -> list[str]:
    failures: list[str] = []
    assertions = normalize_assertions(assertions)
    if not assertions:
        return failures

    _stabilize(page)

    url = _safe(lambda: page.url, "")
    title = _safe(lambda: page.title(), "")

    # 把所有 page_text_contains 的关键词集中起来，让 _read_text_with_retry 一次轮询
    must_contain = [
        str(a.get("value", "")) for a in assertions
        if isinstance(a, dict) and a.get("type") == "page_text_contains"
    ]
    body_text = _read_text_with_retry(page, must_contain) if must_contain else _read_all_text(page)

    for i, a in enumerate(assertions):
        if not isinstance(a, dict):
            failures.append(f"#{i} 断言不是 dict: {a!r}")
            continue
        atype = a.get("type")
        if atype == "__unparsed__":
            failures.append(f"#{i} 无法解析的自然语言断言: {a.get('raw')!r}")
            continue
        if atype not in SUPPORTED_TYPES:
            failures.append(f"#{i} 未知断言类型: {atype}")
            continue

        try:
            if atype == "url_contains":
                value = str(a.get("value", ""))
                if value not in url:
                    failures.append(f"#{i} url_contains '{value}' 未满足（实际 url='{url}'）")
            elif atype == "title_contains":
                value = str(a.get("value", ""))
                if value not in title:
                    failures.append(f"#{i} title_contains '{value}' 未满足（实际 title='{title}'）")
            elif atype == "page_text_contains":
                value = str(a.get("value", ""))
                if value not in body_text:
                    failures.append(
                        f"#{i} page_text_contains '{value}' 未满足"
                        f"（页面文本长度={len(body_text)}, 前 80 字符: {body_text[:80]!r}）"
                    )
            elif atype == "element_visible":
                selector = a.get("selector")
                text = a.get("text")
                if not selector and not text:
                    failures.append(f"#{i} element_visible 需要 selector 或 text")
                    continue
                if selector:
                    loc = page.locator(selector)
                else:
                    safe_text = str(text).replace('"', '\\"')
                    loc = page.locator(f':visible:has-text("{safe_text}")')
                visible = False
                if loc.count() > 0:
                    try:
                        loc.first.wait_for(state="visible", timeout=2000)
                        visible = True
                    except Exception:
                        visible = False
                if not visible:
                    failures.append(
                        f"#{i} element_visible 未通过 (selector={selector!r}, text={text!r})"
                    )
        except Exception as exc:
            failures.append(f"#{i} {atype} 求值异常: {exc}")

    return failures
