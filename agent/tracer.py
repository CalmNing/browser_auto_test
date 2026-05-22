"""调试追踪：每步截图 + 动作 jsonl + HTML 快照。"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Page


class Tracer:
    """把每次工具调用的截图、参数、返回值落盘到 trace_dir。"""

    def __init__(self, trace_dir: Path | None, enabled: bool = True) -> None:
        self.enabled = enabled and trace_dir is not None
        if self.enabled:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            assert trace_dir is not None
            self.dir = trace_dir / stamp if trace_dir.name != stamp else trace_dir
            self.dir.mkdir(parents=True, exist_ok=True)
            self.log_path = self.dir / "actions.jsonl"
            self.step = 0
        else:
            self.dir = None  # type: ignore[assignment]
            self.log_path = None  # type: ignore[assignment]
            self.step = 0

    def snapshot(self, page: Page, label: str) -> str | None:
        """保存当前页面截图，返回路径或 None。"""
        if not self.enabled:
            return None
        self.step += 1
        png = self.dir / f"{self.step:03d}_{label}.png"
        try:
            page.screenshot(path=str(png), full_page=False)
        except Exception as exc:  # pragma: no cover
            print(f"[tracer] screenshot failed: {exc}")
            return None
        return str(png)

    def save_html(self, page: Page, label: str = "page") -> None:
        if not self.enabled:
            return
        try:
            html = page.content()
            (self.dir / f"{self.step:03d}_{label}.html").write_text(html, encoding="utf-8")
        except Exception:  # pragma: no cover
            pass

    def log(self, record: dict[str, Any]) -> None:
        if not self.enabled:
            return
        record = {"ts": time.time(), "step": self.step, **record}
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def summary(self, text: str) -> None:
        if not self.enabled:
            return
        (self.dir / "summary.txt").write_text(text or "", encoding="utf-8")
