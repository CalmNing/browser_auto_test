# AI 浏览器自动化

Playwright + OpenAI 兼容 function-calling 浏览器 agent。可以单跑任务，也可作为可维护的端到端测试套件。

## 特性

- **15 个工具**：observe / list_overlay / pick_overlay / click / input / press / scroll / hover / pick_by_text / select / navigate / get_text / screenshot / wait / done
- **原生点击降级**：normal → scroll_into_view → force → bbox 坐标，对自定义下拉/popper 友好
- **登录态持久化**：`storage_state` 复用 cookie
- **YAML/JSON 任务配置 + 断言**：每个用例自带 assertions，跑完自动判 PASS/FAIL
- **pytest 集成**：递归扫描 `test_cases/`，每个 YAML 一个测试用例，支持按目录/文件名/数量筛选
- **调试追踪**：每步截图 + actions.jsonl + 失败时 HTML 快照
- **健壮性**：API 退避重试、工具错误回传、循环检测/熔断、上下文裁剪

## 目录

```
agent/
  config.py       # CLI + YAML 加载（assertions 字段）
  browser.py      # Playwright + storage_state
  observe.py      # 注入 JS 观测；overlay_json 只返回弹层
  tools.py        # 工具定义 + dispatch（原生定位点击）
  assertions.py   # url_contains / page_text_contains / element_visible / title_contains
  runner.py       # 主循环 + 返回 AgentResult
  tracer.py       # 截图/动作/HTML 落盘
tasks/            # 自由探索任务（无断言）
test_cases/       # 自动化测试用例（带 assertions）
tests/
  test_logic.py        # 不依赖浏览器的逻辑测试
  test_browser_smoke.py # 启动 Chromium 的冒烟
  test_e2e_cases.py    # pytest 参数化跑 test_cases/
main.py           # 单次运行入口
```

## 安装

```bash
pip install -r requirements.txt
python -m playwright install chromium
```

`.env`：

```
OPENAI_API_KEY=sk-...
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_MODEL=deepseek-v4-flash
LUBAN_USERNAME=...
LUBAN_PASSWORD=...
```

## 单次运行

```bash
python main.py "打开首页，截图，告诉我标题"
python main.py --task-file tasks/luban_login.yaml --headed
```

输出形如：

```
=== AGENT OUTPUT ===
status: passed
summary: 已进入花名册管理页面，可见菜单：项目管理、劳务管理...
trace: traces/20260521-180000
```

退出码：0 = passed，1 = failed/error。

## 测试用例维护

### 一个用例 = 一个 YAML

放在 `test_cases/`，每个 YAML 描述：

- **`task`**：自然语言任务（可用 `{var}` 模板和 `${ENV}` 环境变量）
- **`assertions`**：跑完后逐条求值的后置条件

```yaml
url: https://your-app.com
allow_domains:
  - your-app.com
max_steps: 60
storage_state: state/app.json   # 可选，复用登录

variables:
  user: ${APP_USER}

task: |
  登录 {user}，进入"花名册管理"页面。

assertions:
  - type: url_contains
    value: /workbench
  - type: title_contains
    value: 鲁班
  - type: page_text_contains
    value: 花名册
  - type: element_visible
    text: 花名册管理        # 或 selector: ".roster-table"
```

### 支持的断言

| type                  | 字段              | 说明                            |
|-----------------------|-------------------|---------------------------------|
| `url_contains`        | `value`           | 最终 URL 包含子串               |
| `title_contains`      | `value`           | `<title>` 包含子串              |
| `page_text_contains`  | `value`           | `<body>.innerText` 包含子串     |
| `element_visible`     | `selector` 或 `text` | 对应元素当前可见               |

### 批量运行（pytest）

```bash
# 跑所有用例
python -m pytest tests/test_e2e_cases.py -v

# 跑单个用例（用 YAML 文件名做 id）
python -m pytest tests/test_e2e_cases.py::test_e2e_case[luban_login.yaml] -v

# 只跑前 1 个用例，适合冒烟
python -m pytest tests/test_e2e_cases.py --case-limit 1 -v

# 按目录、文件名和起始文件筛选
python -m pytest tests/test_e2e_cases.py --case-dir test_cases/api_discovered --case-pattern "055_*.yaml" -v
python -m pytest tests/test_e2e_cases.py --case-dir test_cases/api_discovered --case-start-from 055_ --case-limit 5 -v

# 看实时日志
python -m pytest tests/test_e2e_cases.py -v -s
```

### 批量运行生成用例（复用一个浏览器）

`run_api_cases.py` 适合跑 `test_cases/api_discovered/` 下的大批量用例，会复用同一个浏览器 session：

```bash
# 只列出将要执行的用例，不启动浏览器
python run_api_cases.py --list --limit 10

# 从某个文件名开始跑 5 个，失败即停
python run_api_cases.py --start-from 055_ --limit 5 --stop-on-fail
```

pytest 自动：

- 递归扫描 `test_cases/` 下的 YAML/YML
- 每个 YAML 一个测试，缺 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 或 `OPENAI_MODEL` 整体 skip
- 没有 `assertions` 的用例只依赖 agent 运行状态，不做后置断言
- 失败时把 status / summary / trace 路径 / 每条 failed_assertion 全部打出来

### 排错路径

失败时 pytest 输出会直接给：

```
FAILED tests/test_e2e_cases.py::test_e2e_case[luban_login]
status: failed
summary: ...
trace: traces/20260521-180000
failed_assertions:
  - #2 page_text_contains '花名册' 未满足
  - #3 element_visible 未通过 (text='花名册管理')
```

照 trace 路径打开：

- `001_initial.png` … `NNN_<tool>.png`：每步截图
- `actions.jsonl`：模型每次调用的参数与返回（含 tool_error）
- `error.png` / `error.html`：异常时刻的现场
- `summary.txt`：本次最终状态

## CI 集成

CI 中跑：

```bash
pip install -r requirements.txt && python -m playwright install --with-deps chromium
OPENAI_API_KEY=$OPENAI_API_KEY \
OPENAI_BASE_URL=$OPENAI_BASE_URL \
OPENAI_MODEL=$OPENAI_MODEL \
LUBAN_USERNAME=$LUBAN_USERNAME LUBAN_PASSWORD=$LUBAN_PASSWORD \
python -m pytest tests/test_e2e_cases.py --junitxml=report.xml -v
```

失败时把 `traces/` 当 artifact 上传，按用例名查截图就行。
