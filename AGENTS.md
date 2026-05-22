# 仓库指南

## 项目结构与模块组织

本仓库是一个基于 Playwright 和 OpenAI 兼容 function calling 的 Python 浏览器自动化 agent。

- `main.py` 是单次 agent 运行的命令行入口。
- `agent/` 存放核心模块：配置加载、浏览器启动、页面观察、工具分发、断言、运行循环和 trace 写入。
- `tasks/` 存放手动运行用的 YAML 任务定义。
- `test_cases/` 存放带断言的 YAML 用例，由 pytest 端到端测试扫描执行。
- `tests/` 包含逻辑测试、浏览器冒烟测试和 YAML 用例参数化测试。
- `traces/` 与 `state/` 是运行时产物，用于保存截图、动作日志、HTML 快照和浏览器登录态，已被 git 忽略。

## 构建、测试与开发命令

安装依赖：

```bash
pip install -r requirements.txt
python -m playwright install chromium
```

运行单次任务：

```bash
python main.py "open the homepage and report the title"
python main.py --task-file tasks/luban_login.yaml --headed
```

运行测试：

```bash
python -m pytest tests/test_logic.py -v
python tests/test_browser_smoke.py
python -m pytest tests/test_e2e_cases.py -v
```

`test_logic.py` 不依赖真实浏览器或 API。`test_browser_smoke.py` 会启动 Chromium 并加载本地 HTML。`test_e2e_cases.py` 扫描 `test_cases/` 下的 YAML/YML，需要设置 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `OPENAI_MODEL`。

## 编码风格与命名约定

使用 Python 3 风格，缩进为 4 个空格。必要时添加类型标注，并保持模块职责小而明确。模块和函数使用 `snake_case`，类名使用 `PascalCase`。面向用户的 YAML 字段使用小写加下划线，例如 `allow_domains`、`max_steps` 和 `storage_state`。

处理 YAML 和环境变量时优先使用结构化解析，不要依赖脆弱的字符串拼接。注释保持简短，只解释不直观的控制流或浏览器行为。

## 测试指南

修改配置、schema 或纯辅助函数时，在 `tests/test_logic.py` 添加快速逻辑测试。修改 Playwright 交互行为时，在 `tests/test_browser_smoke.py` 增加浏览器覆盖。新增端到端流程时，在 `test_cases/` 添加或更新 YAML 用例；可执行用例应包含 `assertions`。

默认优先写自然语言 `task`：说明目标页面、要点击的页签/按钮和禁止事项。登录、企业选择、保留 token、常见下拉选择由框架自动辅助；`pre_steps` 只作为疑难页面的兜底能力。

下拉框优先使用 `dropdown_pick`；未指定 `query` 或 `index` 时会选择第一个有效项。原生 `select` 可省略 `value` 自动选择首个有效 option。

测试命名遵循 `test_<behavior>`。保留有用的失败输出，尤其是 trace 路径和失败断言。

## 提交与 Pull Request 指南

当前工作区没有本地 `.git` 历史，无法推断项目既有提交规范。提交信息建议使用简洁的祈使句，例如 `Add YAML case assertions` 或 `Fix click fallback handling`。

PR 应说明变更的工作流，列出已运行的命令，注明所需环境变量。涉及浏览器行为变化时，附上 trace 路径或截图。

## 安全与配置提示

敏感信息放在 `.env` 中；不要提交 API key、账号密码、`state/` 或 `traces/`。常用环境变量包括 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`、`LUBAN_USERNAME` 和 `LUBAN_PASSWORD`。
