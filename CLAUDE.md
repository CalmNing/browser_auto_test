# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概述

基于 OpenAI 兼容 function-calling + Playwright 的 AI 浏览器自动化 agent。可单跑任务，也可作为基于 pytest 的 E2E 测试套件，用例用 YAML 定义并带断言。

## 常用命令

```bash
# 单次运行任务
python main.py "打开首页，截图，告诉我标题"

# 从 YAML 任务文件运行（自由探索，无断言）
python main.py --task-file tasks/luban_login.yaml --headed

# 跑所有 E2E 用例
python -m pytest tests/test_e2e_cases.py -v

# 跑单个用例（用 YAML 文件名做 id）
python -m pytest tests/test_e2e_cases.py::test_e2e_case[luban_login.yaml] -v -s

# 限量或筛选 E2E 用例
python -m pytest tests/test_e2e_cases.py --case-limit 1 -v
python -m pytest tests/test_e2e_cases.py --case-dir test_cases/api_discovered --case-start-from 055_ --case-limit 5 -v

# 批量运行 API 发现用例（复用一个浏览器）；--list 只列用例不启动浏览器
python run_api_cases.py --list --limit 10
python run_api_cases.py --start-from 055_ --limit 5 --stop-on-fail

# 逻辑层单元测试（不需要浏览器和 API key）
python -m pytest tests/test_logic.py -v

# 浏览器冒烟测试（真实 Chromium + 本地 HTML，不需要 API key）
python tests/test_browser_smoke.py

# 首次安装
pip install -r requirements.txt
python -m playwright install chromium
```

真正调用 LLM 执行 agent 时必须配置 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`。用例相关环境变量如 `LUBAN_USERNAME`/`LUBAN_PASSWORD` 也放在 `.env`。

## 架构

agent 主循环（`agent/runner.py`）是无状态的 function-calling 循环：观测页面 → 调用 OpenAI 兼容 LLM → 分发工具调用 → 重复，直到模型调用 `done` 或达到 max_steps。循环结束后对最终页面状态执行断言。

**核心设计决策：**

- **元素识别**：`agent/observe.py` 注入 JS，给每个可见的可交互元素打上 `data-agent-id` 属性（`e1`, `e2`, ...）。后续所有工具（click、input、hover 等）都通过这个 ID 引用元素。每次动作后模型都会看到一份新的 JSON 快照。

- **点击降级链**（`tools.py:_click_with_fallback`）：normal click → scroll-into-view + click → force click → bounding-box 坐标点击。用于处理自定义 UI 组件隐藏原生元素的情况。

- **下拉框处理**：对原生 `select`、Element UI / AntD / NaiveUI / Luban 等下拉，优先用 `dropdown_pick`（一键完成：点击触发器 → 等待 → 定位弹层 → 选中选项）。未传 `query/index` 时会自动选择第一个有效项，并跳过禁用项、空项、`暂无数据` / `No data`。普通 `click` 若打开下拉弹层，也会自动选择第一个有效项。

- **配置加载**（`agent/config.py`）：CLI 参数覆盖 YAML 字段。YAML 文件自动合并同目录下的 `_defaults.yaml`（如果存在）。`${ENV}` 从环境变量展开。`{variable}` 占位符从 `variables` 块渲染，变量之间支持交叉引用。

- **调试追踪**（`agent/tracer.py`）：每次运行在 `traces/` 下创建按时间戳命名的子目录，包含每步截图（编号）、`actions.jsonl`（每次模型调用及结果）、`summary.txt`，失败时额外保存 `error.png`/`error.html`。

- **断言**（`agent/assertions.py`）：支持四种类型 — `url_contains`、`title_contains`、`page_text_contains`、`element_visible`。同时支持中文自然语言断言（如"页面包含 花名册"）。文本断言带重试轮询以应对异步渲染，`page_text_contains` 会收集 shadow DOM 和 iframe 中的内容。

- **自然语言优先**：默认用例只写 `task`，描述目标页面、页签、按钮和禁止事项。登录、企业选择、token 保留、常见下拉选择由框架自动辅助。`pre_steps` 保留为疑难页面兜底能力，不作为默认写法。

## 测试结构

- `tests/test_logic.py` — 纯逻辑单测：配置加载、变量展开、工具 schema、按键标准化。不需要浏览器或 API。
- `tests/test_browser_smoke.py` — 独立脚本，启动 Chromium 加载本地 HTML，验证 observe/click/input/select/scroll/navigate/screenshot/tracer。
- `tests/test_e2e_cases.py` — pytest 参数化递归扫 `test_cases/` 下的 YAML/YML，支持 `--case-dir`、`--case-pattern`、`--case-start-from`、`--case-limit`。缺少 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 或 `OPENAI_MODEL` 时所选用例 skip；没有 `assertions` 的用例只依赖 agent 运行状态。
- `test_cases/_defaults.yaml` — 同目录下所有 YAML 的公共基准配置（URL、域名、storage_state 路径、变量）。

## YAML 用例格式

```yaml
url: https://example.com
allow_domains: [example.com]
max_steps: 30
storage_state: state/app.json   # 可选，复用登录态
variables:
  user: ${ENV_USER}
task: |
  用 {user} 登录，进入工作台。
assertions:
  - type: url_contains
    value: /dashboard
  - type: page_text_contains
    value: 欢迎
  # 也支持自然语言断言：
  - 页面包含 欢迎
```

### 最小自然语言用例

```yaml
task: |
  进入人员信息页面，地址是 https://lubantest.sg.luban.cn/#/home/builder/basic-data-web/configuration/personaInfo。
  点击作业人员tab页签。
  确认页面上能看到新增、导入、导出全部相关按钮。
  不要进入新增人员表单，不要填写或保存人员信息。
```
