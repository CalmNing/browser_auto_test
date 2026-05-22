"""Page discovery and natural-language task generation."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from playwright.sync_api import Page

from .browser import assert_allowed_url, open_browser
from .config import AgentConfig
from .runner import _auto_login_if_needed, _auto_pick_enterprise_if_needed


DANGEROUS_LABELS = (
    "新增", "删除", "移除", "保存", "提交", "确定", "确认", "取消", "导入", "导出",
    "编辑", "修改", "启用", "停用", "作废", "审核", "审批", "重置", "清空",
)


@dataclass
class DiscoveredPage:
    label: str
    url: str
    title: str = ""
    buttons: list[str] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)


def _clean_text(text: str, limit: int = 80) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:limit]


def _public_task_url(url: str) -> str:
    """Remove transient auth query strings while preserving SPA hash routes."""
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return url
    path = parsed.path or "/"
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", parsed.fragment))


def _url_key(url: str) -> str:
    parsed = urlparse(_public_task_url(url))
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path or "/", "", "", parsed.fragment)).lower()


def _is_interesting_url(url: str) -> bool:
    lowered = url.lower()
    if not lowered.startswith(("http://", "https://")):
        return False
    if "/sso" in lowered or "/login" in lowered:
        return False
    if lowered.endswith("#/home/401") or "#/home/401" in lowered:
        return False
    return True


def slugify_label(label: str, fallback: str = "page") -> str:
    """Create a stable ASCII-ish filename slug, keeping Chinese labels readable."""
    label = _clean_text(label, 40).lower()
    label = re.sub(r"[\\/:*?\"<>|#%&{}$!@`'+=]+", "-", label)
    label = re.sub(r"\s+", "-", label)
    label = re.sub(r"-+", "-", label).strip("-. ")
    return label or fallback


def make_task_yaml(page: DiscoveredPage) -> str:
    button_hint = "、".join(page.buttons[:6]) if page.buttons else "主要操作按钮"
    filter_hint = "、".join(page.filters[:6]) if page.filters else "筛选项"
    return (
        "task: |\n"
        f"  进入{page.label}页面，地址是 {page.url}。\n"
        f"  确认页面加载完成，并观察页面上的{button_hint}、{filter_hint}和列表/表格内容。\n"
        "  如果页面出现下拉框，选择一个有效选项完成验证。\n"
        "  不要新增、修改、删除、提交、保存或导入导出业务数据。\n"
    )


def write_discovered_tasks(
    pages: list[DiscoveredPage],
    output_dir: Path,
    config: AgentConfig,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    defaults_path = output_dir / "_defaults.yaml"
    defaults_path.write_text(
        _defaults_yaml(config),
        encoding="utf-8",
    )

    used_names: dict[str, int] = {}
    written: list[Path] = [defaults_path]
    manifest: list[dict[str, Any]] = []

    for index, page in enumerate(pages, start=1):
        base = slugify_label(page.label, f"page-{index:03d}")
        count = used_names.get(base, 0) + 1
        used_names[base] = count
        name = base if count == 1 else f"{base}-{count}"
        path = output_dir / f"{index:03d}_{name}.yaml"
        path.write_text(make_task_yaml(page), encoding="utf-8")
        written.append(path)
        manifest.append({
            "file": path.name,
            "label": page.label,
            "url": page.url,
            "title": page.title,
            "buttons": page.buttons[:10],
            "filters": page.filters[:10],
        })

    index_path = output_dir / "index.json"
    index_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    written.append(index_path)
    return written


def _defaults_yaml(config: AgentConfig) -> str:
    lines = [
        f"url: {_public_task_url(config.url)}",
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
        f"  base_url: {_public_task_url(config.url)}",
        "  username: ${LUBAN_USERNAME}",
        "  password: ${LUBAN_PASSWORD}",
        "",
    ])
    return "\n".join(lines)


def discover_pages(config: AgentConfig, max_pages: int = 50, max_clicks: int = 300) -> list[DiscoveredPage]:
    pages: list[DiscoveredPage] = []
    seen_urls: set[str] = set()
    seen_clicks: set[str] = set()

    with open_browser(config) as (_browser, _context, page):
        _auto_login_if_needed(page, config)
        _auto_pick_enterprise_if_needed(page)
        _wait_page(page)
        _record_current_page(page, "首页", pages, seen_urls)

        idle_rounds = 0
        for _ in range(max_clicks):
            if len(pages) >= max_pages:
                break

            candidates = _menu_candidates(page)
            candidate = next((item for item in candidates if _candidate_key(item) not in seen_clicks), None)
            if candidate is None:
                if idle_rounds >= 1:
                    break
                idle_rounds += 1
                _scroll_navigation(page)
                continue

            idle_rounds = 0
            seen_clicks.add(_candidate_key(candidate))
            before_url = page.url
            label = _clean_text(candidate.get("text") or candidate.get("href") or "页面")
            try:
                _click_candidate(page, candidate)
                _wait_page(page)
                assert_allowed_url(page, config.allow_domains)
            except Exception as exc:
                print(f"[discover] 跳过 {label}: {exc}")
                continue

            if _url_key(page.url) != _url_key(before_url):
                _record_current_page(page, label, pages, seen_urls)

        return pages


def _wait_page(page: Page) -> None:
    for state in ("domcontentloaded", "networkidle"):
        try:
            page.wait_for_load_state(state, timeout=5000)
        except Exception:
            pass
    time.sleep(0.4)


def _candidate_key(candidate: dict[str, Any]) -> str:
    return "|".join([
        _clean_text(str(candidate.get("text") or "")).lower(),
        str(candidate.get("href") or ""),
        str(candidate.get("path") or ""),
    ])


def _click_candidate(page: Page, candidate: dict[str, Any]) -> None:
    href = str(candidate.get("href") or "")
    if href and href.startswith(("http://", "https://", "/", "#")):
        target = urljoin(page.url, href)
        if "#" in target:
            page.goto(_public_task_url(target), wait_until="domcontentloaded")
            return

    locator = page.locator(f'[data-discovery-id="{candidate["id"]}"]').first
    try:
        locator.scroll_into_view_if_needed(timeout=3000)
        locator.click(timeout=5000)
    except Exception:
        page.evaluate(
            """id => {
              const el = document.querySelector(`[data-discovery-id="${id}"]`);
              if (!el) throw new Error(`missing discovery element ${id}`);
              el.click();
            }""",
            candidate["id"],
        )


def _record_current_page(page: Page, label: str, pages: list[DiscoveredPage], seen_urls: set[str]) -> None:
    if not _is_interesting_url(page.url):
        return
    key = _url_key(page.url)
    if key in seen_urls:
        return
    seen_urls.add(key)
    summary = _page_summary(page)
    clicked_label = _clean_text(label or "", 40)
    top_level_labels = {"工作台", "项目管理", "企业管理", "系统管理", "指挥中心", "配置管理"}
    if clicked_label and clicked_label not in top_level_labels:
        page_label = clicked_label
    else:
        page_label = _clean_text(summary.get("heading") or clicked_label or "页面", 40)
    pages.append(DiscoveredPage(
        label=page_label,
        url=_public_task_url(page.url),
        title=_clean_text(summary.get("title") or page.title(), 80),
        buttons=list(summary.get("buttons") or []),
        filters=list(summary.get("filters") or []),
    ))
    print(f"[discover] 发现页面: {page_label} -> {_public_task_url(page.url)}")


def _page_summary(page: Page) -> dict[str, Any]:
    return page.evaluate(
        r"""
() => {
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
  };
  const clean = (text) => String(text || '').replace(/\s+/g, ' ').trim();
  const texts = (selector, limit) => Array.from(document.querySelectorAll(selector))
    .filter(visible)
    .map(el => clean(el.innerText || el.textContent || el.getAttribute('placeholder') || el.getAttribute('aria-label')))
    .filter(Boolean)
    .filter((v, i, arr) => arr.indexOf(v) === i)
    .slice(0, limit);
  const heading = texts('[class*="breadcrumb"], h1, h2, [class*="title"], [role="heading"]', 8)
    .find(t => t.length <= 60) || '';
  return {
    title: document.title || '',
    heading,
    buttons: texts('button, [role="button"], a[class*="button"]', 12)
      .filter(t => !/删除|保存|提交|确定|取消/.test(t)),
    filters: texts('input[placeholder], textarea[placeholder], select', 12),
  };
}
"""
    )


def _menu_candidates(page: Page) -> list[dict[str, Any]]:
    raw = page.evaluate(
        r"""
() => {
  let seq = 1;
  const dangerous = ['新增','删除','移除','保存','提交','确定','确认','取消','导入','导出','编辑','修改','启用','停用','作废','审核','审批','重置','清空'];
  const clean = (text) => String(text || '').replace(/\s+/g, ' ').trim();
  const rendered = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    const cls = String(el.className || '');
    const collapsedMenuItem = /single-menu-item|menu-item|MenuItem/.test(cls);
    return style.visibility !== 'hidden' && style.display !== 'none'
      && ((rect.width > 0 && rect.height > 0) || collapsedMenuItem);
  };
  const inFloatingLayer = (el) => {
    for (let cur = el; cur && cur !== document.body; cur = cur.parentElement) {
      const style = window.getComputedStyle(cur);
      const z = parseInt(style.zIndex || '0', 10);
      if ((style.position === 'fixed' || style.position === 'absolute') && !Number.isNaN(z) && z >= 100) return true;
    }
    return false;
  };
  const menuRoot = (el) => el.closest([
    'aside', 'nav', '[role="menu"]', '[role="navigation"]', '[class*="menu"]',
    '[class*="Menu"]', '[class*="sidebar"]', '[class*="Sidebar"]',
    '[class*="nav"]', '[class*="Nav"]', '[data-lbui-comp*="menu"]'
  ].join(','));
  const nodes = Array.from(document.querySelectorAll([
    'a[href]', '[role="menuitem"]', '[role="treeitem"]', '[class*="menu-item"]',
    '[class*="MenuItem"]', 'li', '[data-lbui-comp*="menu"]'
  ].join(',')));
  const out = [];
  for (const el of nodes) {
    const cls = String(el.className || '');
    const collapsedMenuItem = /single-menu-item|menu-item|MenuItem/.test(cls);
    if (!rendered(el) || (!collapsedMenuItem && inFloatingLayer(el))) continue;
    if (/single-menu-item-title|menu-item-title|MenuItemTitle/.test(cls)) continue;
    const href = el.getAttribute('href') || '';
    const isRouteLink = href.includes('#/') || href.startsWith('/');
    if (!menuRoot(el) && !isRouteLink) continue;
    if (el.tagName === 'LI' && el.querySelector('a[href], [role="menuitem"], [class*="menu-item"]')) continue;
    const text = clean(el.innerText || el.textContent || el.getAttribute('title') || el.getAttribute('aria-label') || href);
    if (!text || text.length > 80) continue;
    if (dangerous.some(word => text.includes(word))) continue;
    const id = `d${seq++}`;
    el.setAttribute('data-discovery-id', id);
    out.push({
      id,
      text,
      href,
      tag: el.tagName.toLowerCase(),
      role: el.getAttribute('role') || '',
      path: Array.from(el.parentElement ? el.parentElement.children : []).indexOf(el),
    });
  }
  return out;
}
"""
    )
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        text = _clean_text(item.get("text") or "")
        if any(word in text for word in DANGEROUS_LABELS):
            continue
        key = _candidate_key(item)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _scroll_navigation(page: Page) -> None:
    page.evaluate(
        r"""
() => {
  const roots = Array.from(document.querySelectorAll('aside, nav, [role="navigation"], [class*="menu"], [class*="sidebar"]'));
  for (const el of roots) {
    try { el.scrollTop = el.scrollTop + Math.max(300, el.clientHeight || 300); } catch (_) {}
  }
}
"""
    )
