"""页面观测：注入 JS，给可交互元素打标，返回 URL/title/visible_text/elements。"""
from __future__ import annotations

import json
from typing import Any

from playwright.sync_api import Page

_OBSERVE_JS = r"""
() => {
  let seq = 1;
  const elements = [];
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style && style.visibility !== 'hidden' && style.display !== 'none'
      && rect.width > 0 && rect.height > 0
      && rect.bottom >= 0 && rect.right >= 0
      && rect.top <= window.innerHeight && rect.left <= window.innerWidth;
  };
  const label = (el) => {
    const text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    return text || el.getAttribute('aria-label') || el.getAttribute('placeholder')
      || el.getAttribute('title') || el.value || '';
  };
  const SELECTOR = [
    'input', 'textarea', 'button', 'a', 'select',
    'li',
    '[role="button"]', '[role="option"]', '[role="link"]', '[role="tab"]',
    '[role="menuitem"]', '[role="combobox"]', '[role="listbox"]', '[role="treeitem"]',
    '[contenteditable="true"]', '[tabindex]',
    '[class*="option"]:not(option)',
    '[class*="dropdown-item"]', '[class*="dropdown__item"]',
    '[class*="select-item"]', '[class*="menu-item"]'
  ].join(',');
  const inOverlay = (el) => {
    let cur = el;
    while (cur && cur !== document.body) {
      const s = window.getComputedStyle(cur);
      const z = parseInt(s.zIndex, 10);
      if ((s.position === 'fixed' || s.position === 'absolute') && !isNaN(z) && z >= 100) {
        return true;
      }
      cur = cur.parentElement;
    }
    return false;
  };
  const walk = (root) => {
    const nodes = root.querySelectorAll ? root.querySelectorAll(SELECTOR) : [];
    for (const el of nodes) {
      if (!visible(el)) continue;
      if (el.tagName === 'LI' && el.querySelector('button, a, input, [role="option"]')) continue;
      const id = `e${seq++}`;
      el.setAttribute('data-agent-id', id);
      const rect = el.getBoundingClientRect();
      elements.push({
        element_id: id,
        tag: el.tagName.toLowerCase(),
        type: el.getAttribute('type') || el.getAttribute('role') || '',
        text: label(el).slice(0, 160),
        placeholder: el.getAttribute('placeholder') || '',
        value: el.tagName === 'INPUT' && el.type === 'password' ? '<password>' : (el.value || ''),
        href: el.getAttribute('href') || '',
        disabled: el.disabled === true || el.getAttribute('aria-disabled') === 'true',
        in_overlay: inOverlay(el),
        bbox: { x: Math.round(rect.x), y: Math.round(rect.y), w: Math.round(rect.width), h: Math.round(rect.height) },
      });
    }
    const all = root.querySelectorAll ? root.querySelectorAll('*') : [];
    for (const el of all) {
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  return {
    url: location.href,
    title: document.title,
    visible_text: (document.body.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 4000),
    elements,
  };
}
"""


def observe_state(page: Page) -> dict[str, Any]:
    """注入 JS，返回结构化观测结果（dict）。"""
    return page.evaluate(_OBSERVE_JS)


def overlay_json(page: Page, max_chars: int = 6000) -> str:
    """只返回弹层（in_overlay=true）元素，用于诊断下拉/弹框。"""
    state = observe_state(page)
    overlay = [e for e in state.get("elements", []) if e.get("in_overlay")]
    payload = {
        "url": state["url"],
        "overlay_count": len(overlay),
        "elements": overlay,
    }
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) <= max_chars:
        return text
    # 太长时优先保留 li / option 类
    priority = {"li": 0, "option": 0}
    overlay.sort(key=lambda e: priority.get(e.get("tag", ""), 1))
    while overlay and len(text) > max_chars:
        overlay.pop()
        payload["elements"] = overlay
        text = json.dumps(payload, ensure_ascii=False)
    return text[:max_chars]


def observe_json(page: Page, max_chars: int = 12000) -> str:
    """观测并裁剪为模型可消费的 JSON 字符串。"""
    state = observe_state(page)
    text = json.dumps(state, ensure_ascii=False)
    if len(text) <= max_chars:
        return text
    elements = state.get("elements", [])
    # 弹层内的元素往往是下拉/弹框选项，模型最需要看到，排在前面保留
    priority = {"input": 0, "textarea": 0, "button": 1, "select": 1, "a": 2, "li": 2}
    elements.sort(key=lambda e: (
        0 if e.get("in_overlay") else 1,
        priority.get(e.get("tag", ""), 3),
    ))
    while elements and len(text) > max_chars:
        elements.pop()
        state["elements"] = elements
        text = json.dumps(state, ensure_ascii=False)
    if len(text) > max_chars:
        state["visible_text"] = state.get("visible_text", "")[: max_chars // 2]
        text = json.dumps(state, ensure_ascii=False)[:max_chars]
    return text
