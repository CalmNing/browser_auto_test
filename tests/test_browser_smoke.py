"""浏览器冒烟测试（在本地 Windows 上跑）。

启动真实 Chromium，加载本地 HTML 页面，验证：
- browser.open_browser + 域名守卫
- observe.observe_state 给元素打 data-agent-id
- tools.dispatch 的 click / input / scroll / get_text / screenshot / wait_for
- tracer 输出截图与 jsonl

无需 OPENAI_* 环境变量。运行：

    python tests/test_browser_smoke.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.browser import open_browser
from agent.config import AgentConfig
from agent.observe import observe_state
from agent.runner import _run_pre_steps
from agent.tools import dispatch
from agent.tracer import Tracer


SAMPLE_HTML = """<!doctype html>
<html><head><meta charset='utf-8'><title>smoke</title></head>
<body>
  <h1>Hello Smoke Test</h1>
  <input id='name' placeholder='your name'>
  <button id='go'>Submit</button>
  <select id='color'>
    <option value='r'>Red</option>
    <option value='g'>Green</option>
  </select>
  <select id='auto-color'>
    <option value='' disabled selected>请选择</option>
    <option value='b'>Blue</option>
    <option value='y'>Yellow</option>
  </select>
  <button id='city-trigger' aria-haspopup='listbox'>City</button>
  <div id='city-list' role='listbox' style='display:none; position:absolute; z-index:1000; background:#fff'>
    <div role='option' aria-disabled='true'>暂无数据</div>
    <div role='option' id='city-a'>Alpha</div>
    <div role='option' id='city-b'>Beta</div>
  </div>
  <button id='team-trigger' aria-haspopup='listbox'>Team</button>
  <div id='team-list' role='listbox' style='display:none; position:absolute; z-index:1001; background:#fff'>
    <div role='option'>No data</div>
    <div role='option' id='team-a'>Team A</div>
  </div>
  <div id='result' style='margin-top:8px'>idle</div>
  <div style='height:2000px'></div>
  <div id='bottom'>bottom-anchor</div>
  <script>
    document.getElementById('go').onclick = () => {
      const n = document.getElementById('name').value;
      const c = document.getElementById('color').value;
      document.getElementById('result').innerText = 'submitted:' + n + '/' + c;
    };
    document.getElementById('city-trigger').onclick = () => {
      document.getElementById('city-list').style.display = 'block';
    };
    document.getElementById('team-trigger').onclick = () => {
      document.getElementById('team-list').style.display = 'block';
    };
    for (const id of ['city-a', 'city-b', 'team-a']) {
      document.getElementById(id).onclick = () => {
        document.getElementById('result').innerText = 'picked:' + document.getElementById(id).innerText;
        document.getElementById('city-list').style.display = 'none';
        document.getElementById('team-list').style.display = 'none';
      };
    }
  </script>
</body></html>
"""


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="agent-smoke-"))
    html_path = tmp / "page.html"
    html_path.write_text(SAMPLE_HTML, encoding="utf-8")
    file_url = html_path.as_uri()

    cfg = AgentConfig(
        task="smoke",
        url=file_url,
        allow_domains=[],  # 本地 file:// 无 host，allow_domains=[] 表示不限制
        max_steps=1,
        headed=False,
        trace_dir=tmp / "trace",
        save_trace=True,
        llm_api_key="unused-in-smoke",
        llm_base_url="https://example.invalid/v1",
        llm_model="unused-smoke-model",
    )

    failures: list[str] = []
    tracer = Tracer(cfg.trace_dir, enabled=True)

    with open_browser(cfg) as (_b, _ctx, page):
        cfg.pre_steps = [
            {"tool": "input", "target": {"selector": "#name"}, "text": "pre-step"},
            {"tool": "wait_for", "text": "Hello Smoke Test", "timeout_ms": 1000},
        ]
        _run_pre_steps(page, cfg, tracer)
        if page.locator("#name").input_value() != "pre-step":
            failures.append("pre_steps 未正确执行 selector input")
        else:
            print("[ok] pre_steps -> selector input + wait_for")

        # 1) observe
        state = observe_state(page)
        ids = {e["element_id"]: e for e in state["elements"]}
        if state["title"] != "smoke":
            failures.append(f"title 不对: {state['title']}")
        if not any(e.get("placeholder") == "your name" for e in state["elements"]):
            failures.append("未发现 input[placeholder=your name]")
        print(f"[ok] observe -> {len(state['elements'])} 个可交互元素, url={state['url']}")
        tracer.snapshot(page, "after_observe")

        # 找到 input/button/select 的 element_id
        input_id = next(e["element_id"] for e in state["elements"] if e.get("placeholder") == "your name")
        button_id = next(e["element_id"] for e in state["elements"] if e.get("tag") == "button")
        select_id = next(e["element_id"] for e in state["elements"] if e.get("tag") == "select")
        auto_select_id = next(e["element_id"] for e in state["elements"] if e.get("tag") == "select" and e.get("value") == "")
        city_id = next(e["element_id"] for e in state["elements"] if e.get("text") == "City")
        team_id = next(e["element_id"] for e in state["elements"] if e.get("text") == "Team")

        # 2) input
        dispatch(page, "input", {"element_id": input_id, "text": "claude"}, cfg.allow_domains)
        val = page.locator(f'[data-agent-id="{input_id}"]').input_value()
        if val != "claude":
            failures.append(f"input 失败，实际值={val}")
        else:
            print("[ok] input -> 'claude'")

        # 3) select
        dispatch(page, "select", {"element_id": select_id, "value": "Green"}, cfg.allow_domains)
        sel = page.locator(f'[data-agent-id="{select_id}"]').input_value()
        if sel != "g":
            failures.append(f"select 失败，实际值={sel}")
        else:
            print("[ok] select -> 'g'")

        auto_select_out = dispatch(page, "select", {"element_id": auto_select_id}, cfg.allow_domains)
        auto_sel = page.locator("#auto-color").input_value()
        if auto_sel != "b" or '[picked: "Blue"]' not in auto_select_out:
            failures.append(f"auto select 失败，value={auto_sel}, out={auto_select_out[:80]}")
        else:
            print("[ok] auto select -> 'Blue'")

        city_out = dispatch(page, "click", {"element_id": city_id}, cfg.allow_domains)
        result_text = page.locator("#result").inner_text()
        if '[picked: "Alpha"]' not in city_out or result_text != "picked:Alpha":
            failures.append(f"click dropdown auto pick 失败，result={result_text}, out={city_out[:100]}")
        else:
            print("[ok] click dropdown -> 'Alpha'")

        team_out = dispatch(page, "dropdown_pick", {"trigger_element_id": team_id}, cfg.allow_domains)
        result_text = page.locator("#result").inner_text()
        if '[picked: "Team A"]' not in team_out or result_text != "picked:Team A":
            failures.append(f"dropdown_pick auto first 失败，result={result_text}, out={team_out[:100]}")
        else:
            print("[ok] dropdown_pick first valid -> 'Team A'")

        # 4) click → 触发 JS 更新 #result
        dispatch(page, "click", {"element_id": button_id}, cfg.allow_domains)
        result_text = page.locator("#result").inner_text()
        if "submitted:claude/g" not in result_text:
            failures.append(f"click 后 #result 未更新: {result_text}")
        else:
            print(f"[ok] click -> {result_text}")

        # 5) scroll 到底
        dispatch(page, "scroll", {"direction": "bottom"}, cfg.allow_domains)
        y = page.evaluate("window.scrollY")
        if y < 500:
            failures.append(f"scroll bottom 后 scrollY 太小: {y}")
        else:
            print(f"[ok] scroll bottom -> scrollY={y}")

        # 6) get_text on a re-observed element
        state2 = observe_state(page)
        # bottom 元素是 div，没有 [tabindex] 也不在选择器里，所以可能不会被打标。
        # 改用刷新后的 input 元素验证 get_text 不抛错。
        re_input = next((e for e in state2["elements"] if e.get("placeholder") == "your name"), None)
        if re_input:
            txt = dispatch(page, "get_text", {"element_id": re_input["element_id"]}, cfg.allow_domains)
            print(f"[ok] get_text -> '{txt[:40]}'")

        # 6.5) selector target + wait_for，供 YAML pre_steps 使用
        dispatch(
            page,
            "input",
            {"target": {"selector": "#name"}, "text": "selector-mode"},
            cfg.allow_domains,
        )
        val2 = page.locator("#name").input_value()
        if val2 != "selector-mode":
            failures.append(f"selector input 失败，实际值={val2}")
        else:
            print("[ok] selector input -> 'selector-mode'")
        waited = dispatch(page, "wait_for", {"text": "Hello Smoke Test", "timeout_ms": 1000}, cfg.allow_domains)
        if "matched" not in waited:
            failures.append(f"wait_for 返回值意外: {waited}")
        else:
            print(f"[ok] wait_for -> {waited}")

        # 7) screenshot via dispatch
        out = dispatch(
            page, "screenshot", {}, cfg.allow_domains,
            on_screenshot=lambda: tracer.snapshot(page, "tool_shot"),
        )
        if "screenshot" not in out:
            failures.append(f"screenshot 返回值意外: {out}")
        else:
            print(f"[ok] screenshot -> {out}")

        # 8) navigate (file://) — 改写 query 后 observe 仍能工作
        new_url = file_url + "?x=1"
        dispatch(page, "navigate", {"url": new_url}, cfg.allow_domains)
        if not page.url.endswith("?x=1"):
            failures.append(f"navigate 失败: {page.url}")
        else:
            print(f"[ok] navigate -> {page.url}")

        tracer.snapshot(page, "final")
        tracer.summary("smoke done")

    # 检查 tracer 输出
    trace_files = list((tmp / "trace").rglob("*.png"))
    jsonl = list((tmp / "trace").rglob("actions.jsonl"))
    if not trace_files:
        failures.append("tracer 没有截图输出")
    else:
        print(f"[ok] tracer -> {len(trace_files)} 张截图")
    if jsonl:
        lines = jsonl[0].read_text(encoding="utf-8").splitlines()
        print(f"[ok] tracer -> {len(lines)} 条 actions.jsonl 记录")

    if failures:
        print("\n=== 失败 ===")
        for f in failures:
            print(" -", f)
        return 1

    print(f"\nALL BROWSER SMOKE TESTS PASSED — trace: {tmp / 'trace'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
