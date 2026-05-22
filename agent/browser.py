"""Playwright 浏览器封装 + 登录态持久化 + 域名守卫。"""
from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from .config import AgentConfig


def assert_allowed_url(page: Page, allowed_domains: list[str]) -> None:
    """阻止 agent 离开白名单域名。"""
    if not allowed_domains:
        return
    hostname = (urlparse(page.url).hostname or "").lower().rstrip(".")
    if not hostname:
        # about:blank 等无 host 的 URL 直接放行
        return
    allowed_hosts = [d.lower().rstrip(".") for d in allowed_domains]
    if not any(hostname == h or hostname.endswith(f".{h}") for h in allowed_hosts):
        raise RuntimeError(f"Blocked navigation outside allowed domains: {page.url}")


@contextlib.contextmanager
def open_browser(config: AgentConfig) -> Iterator[tuple[Browser, BrowserContext, Page]]:
    """启动浏览器并附上 storage_state（如果存在）。退出时自动保存。"""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=not config.headed,
            chromium_sandbox=False,
            args=["--disable-extensions", "--disable-file-system"],
        )
        context_kwargs: dict = {
            "viewport": {"width": config.viewport_width, "height": config.viewport_height},
        }
        state_path = config.storage_state_path
        if state_path and state_path.exists():
            context_kwargs["storage_state"] = str(state_path)

        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        page.set_default_navigation_timeout(config.navigation_timeout_ms)
        page.set_default_timeout(15000)

        try:
            page.goto(config.url, wait_until="domcontentloaded")
            assert_allowed_url(page, config.allow_domains)
            yield browser, context, page
        finally:
            if state_path:
                try:
                    state_path.parent.mkdir(parents=True, exist_ok=True)
                    context.storage_state(path=str(state_path))
                except Exception as exc:  # pragma: no cover
                    print(f"[browser] 保存 storage_state 失败: {exc}")
            with contextlib.suppress(Exception):
                context.close()
            with contextlib.suppress(Exception):
                browser.close()
