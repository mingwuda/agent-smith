# Moss Agent

[中文](README.md) | [English](README.en.md) | [架构说明](ARCHITECTURE.md)


Moss Agent 是一个本地/私有部署的桌面 AI 工作台。它基于 FastAPI、LangGraph 和 OpenAI 兼容模型接口，提供聊天式任务执行、工具调用、文件制品下载、Skills 技能扩展、多用户隔离、长期记忆和可视化执行过程。

适合用作个人或团队内网的项目控制台：浏览工作区文件、运行 Python、搜索网页、管理 Git、生成文档、分析图片、委派子代理处理独立任务。代码编辑交给专业编辑器，这里只做决策与执行。

**它不只是内置 Agent，更是一个可挂接多种 Coding Agent Harness 的桌面壳**：同一套会话、工作区、文件/终端工作台和事件流，既可驱动内置 LangGraph Agent，也可在发送区组合框直接切到 **Claude 模式**（Claude Code CLI 原生流式）或 **Codex 模式**（Codex CLI `app-server` JSON-RPC + 本机 Responses 协议桥），并通过表驱动定义与插件/Skills 机制继续扩展 **Hermes 及其他 Agent Harness**。

| 模式 | 状态 | 运行方式 | 适用场景 |
| --- | --- | --- | --- |
| 🤖 Desktop Agent | 内置默认 | LangGraph ReAct + 全部内置工具/Skills/插件/记忆 | 通用桌面任务、文件/Git/浏览器/终端自动化 |
| 🟠 **Claude 模式** | **正式集成** | 发送区切到 Claude，CLI `stream-json` 驱动 | 用 Claude Code 原生能力做编码、重构、长链路排查 |
| 🔷 **Codex 模式** | **正式集成** | 发送区切到 Codex，CLI `app-server` 驱动 + WorkBuddy shim `/v1/responses` 桥 | 用 OpenAI Codex CLI 做编码与终端任务，统一走当前模型路由 |
| 👤 Hermes | 已注册，接入预留 | Agent 管理页表驱动检测 CLI 与版本 | 统一纳管本机 CLI harness，按同一入口扩展 |

已在远程部署机实际验证 Claude 与 Codex 两条 CLI 链路。详见 [多 Agent 模式](#多-agent-模式) 与 [Harness 扩展能力](#harness-扩展能力)。

## 目录

- [核心能力](#核心能力)
- [多 Agent 模式](#多-agent-模式)
- [Harness 扩展能力](#harness-扩展能力)
- [快速开始](#快速开始)
- [登录与多用户](#登录与多用户)
- [模型配置](#模型配置)
- [使用方式](#使用方式)
- [右侧工作台](#右侧工作台)
- [执行过程控制](#执行过程控制)
- [文件制品](#文件制品)
- [Python 实时输出流](#python-实时输出流)
- [附件上传与分析](#附件上传与分析)
- [文件读取与内容搜索](#文件读取与内容搜索)
- [长上下文处理](#长上下文处理)
- [Skills](#skills)
- [子代理](#子代理)
- [长期记忆](#长期记忆)
- [自进化记忆（Case→Skill 蒸馏）](#自进化记忆case-skill-蒸馏)
- [多页签与 SSE 持久化](#多页签与-sse-持久化)
- [定时任务](#定时任务)
- [征询用户](#征询用户)
- [插件系统](#插件系统)
- [Jev 决策库](#jev-决策库)
- [微信集成](#微信集成)
- [WorkBuddy 网关](#workbuddy-网关)
- [数据库交互](#数据库交互)
- [远程部署](#远程部署)
- [系统守护与自愈](#系统守护与自愈)
- [Windows 打包](#windows-打包)
- [项目结构](#项目结构)
- [技术栈](#技术栈)
- [安全边界](#安全边界)
- [API](#api)

---


<a href="#目录">⬆ 返回目录</a>

## 核心能力

| 能力 | 说明 |
| --- | --- |
| 聊天式 Agent | LangGraph ReAct Agent，支持流式输出、思考/工具步骤展示、长任务进度提示和终止任务 |
| 多行与图片输入 | 输入框支持多行文本、粘贴图片；图片只用于当轮分析，不把 base64 写入历史 |
| 文件与 ZIP 上传 | 支持上传图片（分析视觉内容）和 ZIP 压缩包（自动解压到工作区，生成文件清单供 AI 分析项目结构） |
| 多模态模型切换 | MiMo 系列发图时，如果当前模型不支持图片，会本轮临时切换到 `mimo-v2.5` |
| 文件工具 | `read_file` 支持文本分段和 PDF / DOCX / XLSX / iPython Notebook / JSON / CSV / 图片读取；`edit_ipynb` 可按 cell 修改 notebook；`search_files` 基于 ripgrep/grep 支持正则、文件名 glob、多模式输出、修改时间排序和分页 |
| 文件制品 | AI 生成工作区文件后自动追加下载链接；Markdown 文件支持弹窗预览 |
| 文件 Diff 可视化 | Agent 修改文件后，前端实时展示绿/红高亮的行级变更对比，支持折叠展开 |
| 文件浏览器 Git 状态 | 提交清单显示未推送标记与落后远端提交数，支持一键推送当前分支；普通 push 放行，仅拦截强推变体 |
| 文件预览体系 | Markdown 渲染、highlight.js 语法高亮、零依赖行号、Diff 双列行号可视化、新增文件合成 diff |
| Git 工作流闭环 | LLM 自动生成提交信息 → 一键 commit → 一键 push，高危命令需用户确认 |
| Agent 输出卡片 | 工作耗时 + 思考/工具过程 + 当前动作 + 进度指示，历史消息回放统一结构 |
| 项目工作区 | 引入「项目」概念，会话归属项目，文件浏览器直接浏览项目目录 |
| MCP 动态重载 | 支持 stdio / Streamable HTTP / SSE 传输；切换会话按 workspace 合并配置、后台线程重载、右上角实时展示连接状态 |
| Todo 清单 | Agent 自动将复杂任务拆解为 Todo 清单，逐项跟踪完成进度，支持批量完成和状态同步 |
| Python 执行 | 运行 Python 代码并返回输出；超大输出只返回摘要、开头和结尾；**支持实时流式输出**，避免用户空等 |
| 网页能力 | `web_search` 搜索网页（Bing → 搜狗 → DuckDuckGo 逐级 fallback），`web_fetch` 抓取正文 |
| Git 工具 | 查看状态、diff、日志、show、worktree；按明确指令 add/commit/push/revert/merge/checkout |
| Shell 命令 | `run_shell` 执行 shell 命令（bash/zsh/sh/powershell/cmd），自动跨平台适配，内置安全拦截 |
| 浏览器自动化 | 内置 Playwright 浏览器，支持导航、点击、填表、截图、JS 执行等操作；截图通过 token URL 访问，避免路径泄露 |
| 验证码识别 | 基于多模态大模型的验证码自动识别，支持扭曲文字/滑块/图标点选/汉字点选等类型；验证码元素自动定位、坐标自适应缩放、低置信度自动刷新重试 |
| 子代理 | `delegate_task` 串行 + `delegate_tasks_parallel` 并行委派 coder/reviewer/debugger/searcher；**支持实时日志流**展示执行过程 |
| Skills | 加载 `SKILL.md`，兼容 YAML frontmatter 和 oh-my-openagent / Superpowers 风格技能；内置 `database-interaction` 技能支持自然语言数据库交互 |
| 长期记忆 | 按用户隔离保存长期偏好、项目事实和常用环境信息 |
| 数据库交互 | 内置 `dbcli` 核心库 + CLI 工具 + Agent 技能，支持 SQLite / PostgreSQL / MySQL 自然语言查询，列级/行级权限控制 |
| 多用户 | 登录保护、管理员用户管理、每个用户独立工作区、会话、用量和记忆；支持 `AGENT_USERS` 环境变量批量配置 |
| 上下文管理 | 按模型上下文窗口估算长度，达到阈值时压缩历史；大日志/大文件不直接塞全文 |
| 用量统计 | 按用户、会话、Provider、模型和工具统计调用与 token |
| 会话消息管理 | 支持删除单条消息、历史消息图片点击放大、图片懒加载（lite 接口不传 base64）；复制消息只提取正文纯文本，剔除复制按钮、反馈条、元信息、附件徽章、展开面板和 KaTeX MathML 副本 |
| 系统守护与自愈 | Guardian 守护进程：boot 自愈、健康巡检、崩溃自动重启；主进程 + 守护进程双 systemd unit 管理 |
| 工具卡片 | 步骤卡片带绿色左边框、工具名 + 耗时 + 状态圆点、参数/结果分栏展示，支持折叠 |
| 多页签 | 单界面同时打开多个会话页签；页签状态持久化到 localStorage，刷新浏览器自动还原；正在请求的页签标题带扫光 loading 效果 |
| 主视图导航 | 左侧图标栏切换聊天、工作区、会话中心与 Agent 管理；新建会话可在会话中心或项目菜单触发 |
| 定时任务 | 侧边栏「定时任务」面板，按项目管理 cron 任务，支持表达式解析、创建/编辑/删除、手动立即执行、自动打开执行轨迹会话 |
| 征询用户 | `ask_user` 工具在决策边界主动弹出选项让用户拍板，阻塞等待用户答复后再继续；多页签不串台（弹窗绑定当前会话） |
| SSE 持久化 | 流式消息实时落盘，刷新浏览器/关闭重开后可从文件恢复已生成的轨迹，不丢失上下文 |
| 自进化记忆 | 借鉴 EverOS：Agent 完成任务 → reflect 提炼 technique → 累积 Case → 达阈值蒸馏候选 SKILL → 半自动审批生效 |
| 插件系统 | 插件加载器 + 事件钩子 + 设置页管理，支持自定义 SSE 事件推送和前端注入；参数变更自动热重载 |
| Jev 决策 | 通用 LLM 决策库：表单字段自动填充、shell 风险门控、验证码置信度交叉校验、判别式上下文压缩 |
| 右侧工作台 | 右上角一键展开的文件/更改/终端/浏览器四合一面板，宽度可拖拽、可最大化；文件树支持显隐切换和图片预览，查看 diff 自动收起，状态存 localStorage |
| 交互式终端 | 基于真 PTY 的 `/ws/terminal`，xterm.js 前端，vim/top 可用，cwd 跟随当前项目，并发上限 8 |
| 实时干预队列 | 执行中输入进入队列，可 ↑ 立即干预或 × 移除；授权后重试被拦步骤，无 active run 时明确返回而非静默入桶 |
| 同会话并发护栏 | 同一会话已有 run 时，新消息转入 turn 队列，当前任务结束后自动续跑，避免并发请求交错历史与工具状态 |
| Todo 收尾守卫 | `enable_todo_guard` 默认开启，模型准备结束但 todo 未完成时注入提醒再走一轮，最终如实追加未完成项 |
| 工具状态分类 | `tool_result.py` 的 `classify()` 按开头显式前缀分 ok/empty/error/timeout 四类，SSE 与历史回放都带 status/error |
| 图片压缩与视觉识别 | 大图压缩后送模型，checkpoint 按模型视觉能力剥离图片，纯文本模型 400 自动重试，OCR 统一走视觉模型 |
| 文档附件 | 支持 PDF / Word / Excel（20MB）与图片（8MB）附件，落盘到工作区，由文件工具/视觉模型处理 |
| 异步任务跟进 | `run_shell` 长任务自动转后台，配合 `get_async_task` / `wait_async_task` / `cancel_async_task` / `list_async_tasks` 跟进（自适应轮询，进程级内存态） |
| WorkBuddy 网关 | 内置 OpenAI 兼容 shim，把 Agent 接到 WorkBuddy CN 网关，并提供 Codex Responses 协议桥；设置页一键同步 Token 并做端到端健康检查，macOS 下优先由 launchd 托管，同时提供 Anthropic 兼容入口供 Claude Code 接入 |
| CLI Agents | Agent 管理页检测 Claude / Codex / Hermes 版本，Claude 与 Codex 支持 npm 一键安装或更新；聊天区可为当前会话绑定 Claude 或 Codex（仅流式 `/run/stream`），思考、命令执行、图片附件与工具轨迹实时透出并随回复落库，刷新后可回放 |
| 交付保障 | 设置页支持单轮输出上限（LangChain / Claude 共用）及 Claude 思考预算；主模型 / Claude / Codex 的思考档位在发送区组合框按请求选择；内置 Agent 另有空闲超时重试、硬超时与早停续跑守卫。启动时后台检查应用更新，Agent 管理页提示 CLI 更新 |
| **Agent 壳（Harness 扩展）** | 同一工作台壳挂接多套 Agent 后端：表驱动定义 + 会话级 Agent 绑定 + 多 harness Skills 目录兼容 + 插件/MCP；详见下方专章 |

---


<a href="#目录">⬆ 返回目录</a>

## 多 Agent 模式

Moss Agent 把「界面壳」和「执行引擎」分开：会话、项目工作区、右侧工作台（文件/更改/终端/浏览器）、多页签与 SSE 回放对所有模式通用；每个会话可独立选择由哪个 Agent 执行。发送区组合框里用树形面板同时选择 Agent、模型与思考档位（切换 Agent 会同步 `currentSessionAgent`，按请求写回会话绑定），切换会话自动恢复。

### Claude 模式（正式集成）

在发送区组合框把 Agent 切到 `🟠 Claude`，本会话后续消息即由本机 **Claude Code CLI** 执行，不再走 LangGraph 工具循环。

- **驱动方式**：`agent_core/claude_agent.py` 以 `claude -p --output-format stream-json --verbose` 启动 CLI，逐事件解析成 `narration / thought / tool_start / tool_result / done` 推送到前端 SSE；每轮默认全新 CLI 会话，只注入最近若干条桌面历史摘要以控制 token 成本。
- **模型接入**：默认注入 `ANTHROPIC_BASE_URL=http://127.0.0.1:15721` 走内置 WorkBuddy shim（Anthropic 协议转 WorkBuddy CN 上游），无需单独登录 Claude 即可使用；也可指定 `base_url` / `api_key` 直连任意 Anthropic 兼容端点（直连模式只设 `ANTHROPIC_AUTH_TOKEN`，避免双认证头 401）。
- **实时体验**：思考内容逐 token 流式渲染并自动滚动，工具调用卡片与结果实时透出；图片/文档附件以本地绝对路径注入，由 Claude 原生视觉与 Read 工具处理。
- **轨迹与回放**：事件实时落盘到 `~/.desktop_agent/users/<uid>/sessions/streams/<sid>/<message_id>.jsonl`，工具轨迹随回复存取；刷新页面或切走再切回都能从 `/sessions/{sid}/stream/active` 增量回放，不会丢进度。
- **安装与更新**：左侧「Agent 管理」页可一键安装/更新 Claude Code（npm 全局 `@anthropic-ai/claude-code@latest`），并自动比对 npm 最新版显示「更新到 x.y.z」角标。
- **边界**：Claude 会话只走流式 `POST /run/stream`（非流式 `/run` 仅服务内置 Desktop Agent）；模型由 CLI 自身配置决定，不受顶部主模型选择器影响；单行 stdout 连续 `IDLE_TIMEOUT=300s` 无输出会自动终止，防止上游挂死。

### Codex 模式（正式集成）

在发送区组合框把 Agent 切到 `🔷 Codex`，本会话后续消息由本机 **OpenAI Codex CLI** 执行。`codex-cli 0.180` 已在远程部署机实际验证跑通。

- **驱动方式**：`agent_core/codex_agent.py` 以 `codex app-server`（stdio JSON-RPC）启动，按 `thread/start` 传模型/思考档位/工作目录，默认 `on-request + reviewer=user + workspace-write` 沙箱——越权/破坏性命令挂起等前端确认卡片放行或拒绝（与 claude `can_use_tool` 同语义）；`thread/start` 返回的 `thread_id` 落在会话的 `agent_session_id` 列，多轮用 `thread/resume` 续接，同样只注入最近 N 条桌面历史摘要。二进制优先取 `PATH` 上的 `codex`，打包/特殊环境可用 `CODEX_AGENT_BIN` 指定。
- **模型接入**：内置 shim 新增 `POST /v1/responses` 桥（`agent_core/codex_responses.py`），把 Codex 的 OpenAI Responses 协议翻译为 chat.completions，复用 shim 既有的 provider 路由、模型兜底与图片内联；每次调用前重写独立目录 `~/.desktop_agent/codex-home/config.toml`（`wire_api = "responses"`、`requires_openai_auth = false`），子进程只注入 `CODEX_HOME` 与 `CODEX_API_KEY`，并清除用户环境的 `OPENAI_API_KEY` / `OPENAI_BASE_URL`，**无需 ChatGPT 登录**即可走当前 provider / model。非 WorkBuddy provider 通过 shim `/p/<provider>` 前缀转发。
- **实时体验**：app-server 通知映射为同一套 SSE 协议——`reasoning` 摘要增量 → 思考、`commandExecution` / `mcpToolCall` / `fileChange` → 工具卡片与结果、`agentMessage`（commentary）→ 过程叙述、最终 `agentMessage` → 回答；每 2 秒发心跳刷新前端活跃时间，避免长命令期间被误判为僵死流。发送区选中的思考档位经 `turn/start` 的 `effort` 透传（未选时可用 `AGENT_REASONING_EFFORT` 兜底）。
- **轨迹与回放**：与 Claude 分支共用 `agent_core/api/routes/agent.py` 的 `_cli_stream`——后台 driver 消费 CLI、事件落盘、HTTP 仅订阅 hub，刷新页面或切走再切回均可增量回放。
- **安装与更新**：「Agent 管理」页一键安装/更新 `@openai/codex@latest`，同样支持 npm 最新版角标。
- **边界**：仅走 `/run/stream`；单事件空闲 `CODEX_AGENT_IDLE_TIMEOUT=300s` 超时终止；无人值守使用官方全自动开关并关闭沙箱，工作区目录即实际安全边界，依赖上游模型行为自律。

### Hermes（已注册，接入预留）

`👤 Hermes`（Nous Research）已注册在 `AGENT_DEFINITIONS`，与 Claude / Codex 共用 `which` + `--version` 检测和版本角标；尚未接入安装源与会话运行 driver，可按下方扩展路径补齐。

| 维度 | Desktop Agent | Claude 模式 | Codex 模式 | Hermes |
| --- | --- | --- | --- | --- |
| 运行引擎 | LangGraph ReAct + 内置工具集 | Claude Code CLI `stream-json` | Codex CLI `app-server` | 待接入对应 CLI driver |
| 会话切换 | 默认 | 发送区组合框 / 会话绑定 | 发送区组合框 / 会话绑定 | Agent 管理页可见、不可切会话 |
| CLI 检测与版本角标 | 内置 | ✅ npm 安装/更新 + 版本检测 | ✅ npm 安装/更新 + 版本检测 | ✅ 版本检测；安装待接入 |
| 工具与 Skills | 全部内置工具 + 插件 + MCP | CLI 原生工具 + 项目 Skills | CLI 原生工具 + 项目 Skills | 由各自 CLI 决定 |
| 模型路由 | 顶部模型选择器 | shim Anthropic 入口或直连端点 | shim `/v1/responses` 桥，无需登录 | — |
| 流式与回放 | `/run` + `/run/stream` | 仅 `/run/stream`，逐 token 思考 + 事件落盘回放 | 仅 `/run/stream`，2s 心跳 + 事件落盘回放 | 待接入 |

---


<a href="#目录">⬆ 返回目录</a>

## Harness 扩展能力

设计目标是让 Moss Agent 成为**统一的 Agent 桌面壳**，而不是只绑定某一种 Agent 实现。Claude 与 Codex 两套正式 driver 就是按这套扩展面落地的。扩展面分布在五个位置：

| 扩展点 | 代码位置 | 作用 | 扩展方式 |
| --- | --- | --- | --- |
| Agent 定义表 | `agent_core/api/routes/agents.py` `AGENT_DEFINITIONS` | 驱动 Agent 管理页卡片与 `GET /agents/status`、`which` + `--version` 检测 | 新增一条 `{id, name, provider, icon, command, tags}` 即出现在管理页 |
| 安装/更新源 | `agent_core/api/routes/agents.py` `_NPM_PACKAGES` / `agent_install_or_update` | 白名单 + 固定命令安装/升级 CLI，不开放任意命令执行 | 按 `req.agent` 分发各自包管理器命令（claude / codex 已接 npm） |
| 会话执行驱动 | `agent_core/api/routes/agent.py` `CLI_AGENTS` / `_cli_stream` / `/run/stream` | 按会话绑定把请求分发给对应引擎，统一 hub、落盘与回放 | 新增 `*_agent.py` stream driver 并在 `CLI_AGENTS` 登记 |
| Skills 目录兼容 | `agent_core/main.py`、`agent_core/skills/loader.py` | 复用已有 `SKILL.md`，兼容 YAML frontmatter | 已支持 `.opencode/skills/`、`.claude/skills/`、`.agents/skills/`、项目 `skills/`、`AGENT_SKILLS_DIR` |
| 能力插件与网关 | `agent_core/plugin_loader.py`、`agent_core/mcp_tools.py`、`agent_core/workbuddy_gateway.py` | 自定义工具、事件钩子、SSE 事件、前端注入与 MCP 工具；另提供 OpenAI / Anthropic 兼容入口 | 在 `plugin_dirs` 叠加插件目录；或让 Claude Code / Codex 等外部 harness 反向接入本网关 |

**接入一个新的 Coding Agent Harness（如 Hermes）的最小路径**：

1. 在 `AGENT_DEFINITIONS` 增加定义，`GET /agents/status` 自动获得检测与卡片展示；
2. 在 `_NPM_PACKAGES` 或 `agent_install_or_update` 补该 CLI 的安装/更新命令（固定命令数组，沿用 agent 白名单）；
3. 新增一个 `*_agent.py` stream driver，把 CLI 的流式输出映射为现有 SSE 事件（`token / thought / narration / tool_start / tool_result / done`），加入 `CLI_AGENTS` 并在 `_cli_stream` 分发，最后在前端 `desktop/js/features/settings.js` 的 `COMPOSER_AGENTS` 与 `agent-center.js` 加入该 id。

因为会话存储、事件落盘、三段式输出卡片、工作台与回放机制都是模式无关的，新 harness 只需实现"CLI → SSE 事件"这一段，即可复用整套桌面壳；`claude_agent.py` 与 `codex_agent.py` 可直接作为参照模板。

---


<a href="#目录">⬆ 返回目录</a>

## 快速开始

### 环境要求

- Python 3.10+（推荐 3.12，与 Docker 镜像一致）
- 一个 OpenAI 兼容模型 API Key
- 可选：Git、curl、Windows 打包环境

### 启动

```bash
git clone https://gitee.com/mingwuda/desktop-agent.git
cd desktop-agent
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip setuptools wheel
.venv/bin/python -m pip install -r requirements.txt
./start.sh
```

或使用 Docker 一键部署（见下方 [远程部署 → Docker](#docker推荐)）。

启动后打开：

```text
http://127.0.0.1:8899/
```

也可以直接启动后端：

```bash
cd agent_core
../.venv/bin/python main.py
```

Windows 可执行：

```cmd
.venv\Scripts\python.exe -m pip install -r requirements.txt
start.cmd
```

首次启动会创建配置、认证和用户数据目录。默认如果没有配置用户，会创建 `admin / admin123`，正式部署请立即修改。

---


<a href="#目录">⬆ 返回目录</a>

## 登录与多用户

服务默认启用登录保护。认证文件位于：

```text
~/.desktop_agent/auth.json
```

可通过环境变量初始化登录配置：

```bash
# 多用户（推荐，Docker / systemd 环境）
export AGENT_USERS='admin:your-password;guest:guest123'

# 或单用户（DEPRECATED）
export DESKTOP_AGENT_AUTH_USER=admin
export DESKTOP_AGENT_AUTH_PASSWORD='your-strong-password'
export DESKTOP_AGENT_AUTH_SECRET='replace-with-a-random-secret'
```

支持短期免密登录链接：

```bash
python generate_login_url.py --host 127.0.0.1 --port 8899 --expires 300 --user admin
```

可选参数：

- `--qr`：在终端显示二维码
- `--copy`：复制到剪贴板

多用户数据按用户隔离：

```text
~/.desktop_agent/users/{user_id}/sessions/sessions.sqlite3
~/.desktop_agent/users/{user_id}/usage/usage.sqlite3
~/.desktop_agent/users/{user_id}/memory/
~/agent_workspace/{user_id}/
```

只有 `admin` 用户能看到设置和用户管理相关入口。

---


<a href="#目录">⬆ 返回目录</a>

## 模型配置

在页面右上角点击“设置”，可以配置：

| 字段 | 说明 |
| --- | --- |
| 模型厂商 | 全部为自定义 Provider（无内置厂商列表）：可任意命名并填写 OpenAI 兼容地址，用于 OpenAI / Claude / DeepSeek / 通义 / MiMo 等 |
| API Key | 模型服务密钥 |
| 模型名称 | 例如 `gpt-4o`、`deepseek-chat`、`qwen-plus`、`mimo-v2.5-pro`、`claude-sonnet-4-20250514` |
| API 地址 | OpenAI 兼容地址，留空则使用厂商默认地址 |
| 最大推理步数 | LangGraph 单次任务最大循环步数，默认 `60` |
| 请求重试次数 | 模型连接错误重试次数，默认 `3` |
| 请求超时 | 模型读取超时，默认 `120` 秒（下限 60 秒） |
| 上下文窗口 | 当前模型最大上下文长度；留空时按模型名内置估算 |
| 压缩触发阈值 | 全局上下文压缩触发比例（占窗口），`0` = 自动；合法区间 `(0, 0.95]`，per-model 策略优先 |
| 单轮输出上限 | 每次 LLM 回复的 token 硬上限，默认 `8192`；`0` 不下发，LangChain 与 Claude 通道共用 |
| 模型空闲超时 | 单轮 LLM 连续无有效进展多少秒后触发重试，默认 `60` |
| 模型空闲重试次数 | 空闲超时后最多重试次数，默认 `3`；`0` 不重试 |
| 单轮硬超时 | 单次 LLM 调用累计超过该秒数强制终止（即使仍有进展或重试），默认 `600` |
| Claude 思考预算 | 仅 Claude CLI 会话：限制思考 token 预算；`0` 不注入（跟随 CLI 自适应思考） |

主模型 / Claude / Codex 的思考档位统一在发送区模型组合框中选择（`none/minimal/low/medium/high/xhigh/max`），按当前请求生效，无需重启 Agent；不再在设置页提供全局档位。

配置保存到：

```text
~/.desktop_agent/config.json
```

常用环境变量：

| 环境变量 | 说明 | 默认 | 必需? |
| --- | --- | --- | --- |
| `LLM_API_KEY` / `OPENAI_API_KEY` | API Key | 空 | **✅ 必需** — 无默认值，服务无法连接模型 |
| `LLM_MODEL` | 模型名称 | `gpt-4o` | **✅ 必需** — 需改为你实际可用的模型名 |
| `LLM_PROVIDER` | 当前 Provider | `openai` | 可选 — 使用其他厂商时修改 |
| `LLM_BASE_URL` / `OPENAI_BASE_URL` | API 地址 | 空 | 可选 — 非 OpenAI 官方时填写 |
| `ANTHROPIC_API_KEY` | Anthropic API Key | 空 | 可选 — 使用 Claude 模型时填写 |
| `ANTHROPIC_BASE_URL` | Anthropic API 地址 | 空 | 可选 — 非官方地址时填写 |
| `AGENT_HOST` | 监听地址 | `127.0.0.1` | 可选 — 公网部署需改为 `0.0.0.0` |
| `AGENT_PORT` / `DESKTOP_AGENT_PORT` | 监听端口 | `8899` | 可选 |
| `AGENT_USERS` | 多用户列表 `user1:pass1;user2:pass2` | 空 | 可选 — 不设置则默认创建 `admin/admin123` |
| `AGENT_WORKSPACE` | 工作区根目录 | `~/agent_workspace` | 可选 |
| `AGENT_SKILLS_DIR` | 额外 Skills 目录 | 内置 samples | 可选 |
| `AGENT_RECURSION_LIMIT` | 最大推理步数 | `60` | 可选 |
| `AGENT_API_MAX_RETRIES` | 模型连接错误重试次数 | `3` | 可选 |
| `AGENT_API_TIMEOUT_SECONDS` | 模型请求超时秒数 | `120` | 可选 |
| `AGENT_LLM_IDLE_TIMEOUT_SECONDS` | 单轮 LLM 无有效进展超时秒数 | `60` | 可选 |
| `AGENT_LLM_IDLE_MAX_RETRIES` | 空闲超时后最大重试次数 | `3` | 可选 |
| `AGENT_LLM_HARD_TIMEOUT_SECONDS` | 单次 LLM 调用硬超时秒数 | `600` | 可选 |
| `AGENT_CONTEXT_WINDOW_TOKENS` | 手动指定模型上下文窗口 | 自动识别 | 可选 |
| `AGENT_LLM_MAX_OUTPUT_TOKENS` | 单轮模型输出 token 上限，`0` 不下发 | `8192` | 可选 |
| `AGENT_REASONING_EFFORT` | 主模型思考档位默认值（发送区未显式选择时生效），非法值回落为空 | 空 | 可选 |
| `AGENT_API_HOST_IPS` | 自定义模型网关 DNS 兜底 IP 列表 | 空 | 可选 — 仅网络排障时使用 |
| `DESKTOP_AGENT_AUTH_COOKIE_SECURE` | Cookie 是否仅 HTTPS 发送 | `0` | 可选 — 公网 HTTPS 部署建议设为 `1` |
| `AGENT_IMAGE_COMPRESS` | 图片压缩开关（0 关闭） | `1` | 可选 |
| `AGENT_IMAGE_MAX_EDGE` | 图片压缩最大边长 | `1280` | 可选 |
| `AGENT_IMAGE_QUALITY` | 压缩 JPEG 质量 | `82` | 可选 |
| `JEV_DOWN_SECONDS` | Jev 熔断静默降级秒数 | `300` | 可选 |
| `AGENT_COMPACTION_RATIO` | 全局上下文压缩触发阈值比例（`0` = 自动，合法区间 `(0, 0.95]`；per-model 策略优先） | `0` | 可选 |

`AGENT_API_HOST_IPS` 只用于 DNS/网络排障，服务不会内置任何厂商 IP。多个 IP 用英文逗号分隔。

服务启动时会自动补全 `NO_PROXY` / `no_proxy`（`127.0.0.1`、`localhost`、`::1`、`.cn`、`deepseek.com`、`volces.com`、`opencode.ai`）并保留已有配置，避免关代理后本机与国内模型端点连接失败。

`MOSS_RLIMIT*`、`MOSS_PERSISTABLE_BROWSER`、`MOSS_BROWSER_PROFILE_DIR`、`OBSCURA_CDP_URL` 见对应能力章节；唯一配置文件是 `~/.desktop_agent/config.json`（项目没有 `config.yaml`），`enable_todo_guard` 未接入配置文件与环境变量，只能在代码中调整。

### 图片输入与视觉模型

前端支持直接粘贴图片到输入区。后端会把图片转换为 OpenAI 兼容的 `image_url` 消息格式。

图片不会写入 SQLite 历史。`_strip_checkpoint_images` 会**全量扫描 checkpoint 历史消息**（不再只看最近 20 条），并按**实际解析出的 provider/model 是否支持视觉**决定保留或剥离图片，避免后续纯文本消息重复携带图片。`is_image_input_error()` 还增加对 `only support text` / `support text input` 的识别，遇到纯文本模型报 400 时自动剥离图片重试。

MiMo 系列模型有特殊处理：当本轮包含图片，且当前模型名包含 `mimo` 但不是 `mimo-v2.5` / `mimo-v2-omni` 时，系统会临时使用 `mimo-v2.5` 执行本轮请求，并在前端显示提示。默认模型设置不会被修改。

**图片压缩**：送模型前仅当原始体积 > 300KB 或最大边长超过 `max_edge` 才压缩（小图不损失质量），默认 `max_edge=1280`、JPEG quality=82，含透明通道保留 PNG。可用 `AGENT_IMAGE_COMPRESS`（默认 `1`，`0` 关闭）、`AGENT_IMAGE_MAX_EDGE`（`1280`）、`AGENT_IMAGE_QUALITY`（`82`）调整。

**OCR 统一走视觉模型**：已移除系统 tesseract 依赖与全部相关代码。`ocr_image(image)` 工具只保留 image 参数（去掉 `lang`），统一经 `image_to_text(data_url)` 调视觉模型描述图片；未配置视觉模型时返回明确提示文案。

---


<a href="#目录">⬆ 返回目录</a>

## 使用方式

输入框支持：

- `Enter` 换行
- `Cmd/Ctrl + Enter` 发送
- 直接粘贴图片
- 上传文档附件（PDF / Word / Excel）与图片
- 执行中输入的文字进入干预队列，可点 ↑ 立即干预或 × 移除
- 同一会话已有任务执行时，新消息自动进入 turn 队列，当前任务结束后继续处理
- 设置入口在右上角用户菜单（不再是顶部 ⚙️ 按钮）
- 右上角开关可展开/收起右侧工作台
- 执行中点击“停止”终止当前任务
- 底部发送区可为当前会话选择 Desktop Agent / Claude / Codex；模型与思考档位使用同一个可展开的浮动树形面板（不再使用原生下拉框），分别选择后随当前请求生效。左侧 Agent 管理页可检测并安装 / 更新 Claude、Codex；Claude 另可在设置页配置“Claude 思考预算”，Codex 将选择的思考档位透传为 `turn/start` 的 `effort` 并依赖本机 WorkBuddy shim

示例问题：

```text
帮我列出工作区文件
写一段 Python 代码计算斐波那契数列并运行
搜索今天的 AI 新闻并总结
打开这个链接并总结正文：https://example.com/article
看一下这个仓库当前有哪些改动
把当前改动提交一下，提交信息是：完善 Skills 支持
帮我 push 当前分支
回退上一个提交
记住：我希望回复默认使用中文
帮我规划一个博客系统，列出 Todo 清单并逐步完成
帮我分析这个项目的代码结构，生成一个改进建议报告
在终端里看一下当前目录
本会话切到 Claude 模式，帮我重构这个模块并跑测试
```

### Git 工具边界

Git 工具包括：

```text
git_status       git_diff       git_log        git_show
git_add          git_commit     git_commit_all git_push
git_revert       git_command
```

`git_command` 安全白名单：

| 子命令 | 允许操作 |
|--------|---------|
| `status` / `diff` / `log` / `show` | 查看 |
| `add` | 暂存文件 |
| `commit -m` / `commit --amend -m` | 提交 / 改写最近提交信息 |
| `push` / `push -u origin branch` | 推送 |
| `revert <revision>` | 回退提交 |
| `branch` / `branch -a` / `branch -d/-D <name>` | 查看/删除分支 |
| `checkout <branch>` / `checkout -b <branch>` | 切换/创建分支 |
| `merge <branch>` | 合并分支 |
| `worktree list / add / remove / prune` | 工作树管理 |
| `remote -v` | 查看远程仓库 |
| `fetch` | 抓取远程（严格白名单：仅 `fetch_safe_flags`，带值标志 `--depth` / `--filter`，禁止 refspec 与 `-f` / `--mirror` / `--stdin`） |

安全策略：

- 只有用户明确要求提交时才使用 `git_add` / `git_commit` / `git_commit_all`
- 只有用户明确要求推送时才使用 `git_push`
- 只有用户明确要求回退版本时才使用 `git_revert`
- `git commit --amend -m` 仅允许改写最近提交信息（amend 会改写历史，仅限用户明确要求时使用）
- `git_push` 只允许普通 push、指定 remote/branch、首次设置 upstream
- `git_revert` 只允许单个 revision，支持 `--no-commit`
- **LLM 的 `git_command` 白名单不开放** `pull` / `reset` / `restore` / force push（以及 range revert、merge revert 等高风险操作）
- 注意两套边界不要混淆：桌面端 HTTP `POST /files/pull` 是**独立端点**，不在 LLM 白名单内，无 upstream 时会自动执行 `git pull -u origin <branch>`
- 桌面端还提供 `POST /files/commit-and-push`、`GET /files/commits`、`GET /files/unpushed-count` 等文件/Git 相关端点（完整路由以 `/docs` 为准）

### Shell 工具边界

`run_shell` 工具支持跨平台 shell 命令执行，签名为 `run_shell(command, timeout, description="")`。新增的 `description` 参数用于生成步骤卡片的标签（见「执行过程控制」）。

| 平台 | 使用的 Shell |
|------|-------------|
| Linux/macOS | bash → zsh → sh（自动检测） |
| Windows | powershell → cmd（自动检测） |

安全策略：

- 禁止提权操作（`sudo`、`su`）
- 禁止格式化磁盘（`mkfs`、`mkswap`、`dd if=`）
- 禁止 fork bomb 和管道关机
- 默认 120 秒超时（最大 600 秒）；前台等待窗口按 `timeout` 预判，长任务直接后台化，省掉多轮轮询；`description` 用于生成步骤卡片标签
- 长任务转后台后，Agent 用 `get_async_task` / `wait_async_task` / `cancel_async_task` / `list_async_tasks` 跟进；`wait_async_task` 采用自适应轮询（前 2 秒 50ms，逐级放宽到 5s，任务结束立即返回）。任务表为进程级内存态，完成 10 分钟后清理，重启即清空
- 输出超过 20000 字符时自动截断（保留头 8000 + 尾 8000）
- 自动对比执行前后工作区文件变更并汇总
- 资源限制注入会跳过 `from __future__` 导入再插入 prologue；ulimit 前缀用 `;` 而非 `&&`，避免限制失败时短路掉命令本体

### 子进程资源限制

`run_shell` 与 `run_python` 会执行任意命令/代码，因此默认给子进程加 POSIX rlimit
上限。超限时进程被操作系统终止（表现为 `MemoryError` / 非零退出码 / `⌛ 超时`），
而不是拖垮整台机器。

| 环境变量 | 说明 | 默认 |
|------|------|------|
| `MOSS_RLIMIT` | `0` 关闭全部限制（排障用） | `1` |
| `MOSS_RLIMIT_MEMORY_MB` | 内存上限（Linux 生效；macOS 内核忽略） | `4096` |
| `MOSS_RLIMIT_CPU_SECONDS` | CPU 时间上限 | `600` |
| `MOSS_RLIMIT_FILESIZE_MB` | 单文件写入上限 | `512` |
| `MOSS_RLIMIT_NOFILE` | 打开文件数 | `1024` |
| `MOSS_RLIMIT_NPROC` | 进程数（**按 UID 统计全部进程**，非仅本进程树） | `2048` |
| `MOSS_RLIMIT_MODE` | `ulimit`（默认）/ `preexec` / `off` | `ulimit` |

**关于注入方式**：默认用 `ulimit` 前缀（shell）与脚本首部 `setrlimit`（Python）施加，
而**不用** `preexec_fn`。CPython 文档明确警告 `preexec_fn` 在多线程进程中
fork 后、exec 前可能因锁状态死锁；本项目有常驻后台线程，故默认规避。

- `MOSS_RLIMIT=0` 与 `MOSS_RLIMIT_MODE=off` 都会关闭全部限制。
- Python prologue 注入在脚本首部插入 `setrlimit`，且会**先跳过 `from __future__` 导入行再插入**（future 语句必须位于文件开头，否则语法错误）。
- 该能力只依赖标准库 `resource` 与 shell `ulimit`，**在 `requirements` 之外、无新增依赖**。

**平台差异**：macOS 内核对 `RLIMIT_AS` / `RLIMIT_DATA` 的 `setrlimit` 静默忽略，
内存上限在 macOS 上**不生效**，只能靠 CPU 时间到顶兜底。需要严格内存隔离请用
Docker / Linux 部署（见下方部署章节）。

> 注意：rlimit 是「防误伤」不是「沙箱」。它限制单进程资源用量，
> 不做文件系统隔离；恶意代码仍能读写工作区外你有权限的文件。

### 浏览器自动化

Moss Agent 内置浏览器自动化，默认采用 **Obscura** 轻量无头浏览器，失败时自动回退到本地 Chromium。双后端引擎通过运行时探测自动选择，agent 调用前即可感知当前后端能力差异。

**双后端引擎：**

1. **Obscura**：轻量无头浏览器（内存约 30MB，远小于 Chromium）。优先使用；若连接失败自动回退 Chromium。对 CJK 中文字形渲染需要显式配置字体目录（见下）。
2. **Chromium**：完整渲染能力，作为默认回退引擎（无需额外配置）。

**引擎选择环境变量：**

```bash
# 可选：连到独立的 Obscura CDP 服务（未设置时走默认 Chromium 回退）
OBSCURA_CDP_URL=http://127.0.0.1:9222
```

**启动 Obscura（systemd 推荐）：** `deploy/obscura.service` 提供一键接入，注意**必须带 `--font-dir` 指到系统 CJK 字体目录**，否则中文会渲染成豆腐块：

```bash
obscura serve -p 9222 --host 127.0.0.1 --allow-private-network \
  --font-dir /usr/share/fonts/google-noto-cjk
```

> ⚠️ **已知能力差异**：Obscura 为压内存精简了 V8 的字形渲染与部分 DOM 能力，因此中文字形、文件上传（`file`）、富文本 `contenteditable` 的 fill 可能受限或需要额外配置。接入后系统会对每类后端做**运行时能力探测**，并把这些差异（如「不支持文件上传 / 中文渲染为豆腐块」）写进工具描述，让 agent 在调用前就知情。若你的页面强依赖这些能力（尤其中文内容密集页面），务必为 Obscura 配好 `--font-dir`，或用回退 Chromium。

**🔒 CDP 端口安全提醒（P1-①）**：Obscura 的 CDP 服务**原生不提供 token 鉴权**（连接时带不带 header 服务端都不校验）。因此必须保持 `--host 127.0.0.1`（仅本机后端进程可连），**切勿把 9222 端口暴露到局域网/公网**。项目前端也**无直连 CDP 的入口**，浏览器操作一律经由后端进程代理，这是已固化的安全边界。若确需跨机访问，请在外部加一层带鉴权的反向代理（如 nginx `auth_basic` / Tailscale）。

**💾 登录态持久化（P1-②）**：默认会话间 cookie/localStorage 是内存态，后端重启即登出各站点。如需登录态跨重启保留，给主进程加：

```bash
MOSS_PERSISTABLE_BROWSER=1                      # 开启登录态持久化
MOSS_BROWSER_PROFILE_DIR=/path/to/profile       # 可选用指定 profile 目录（默认 ~/.moss/browser-profile）
```

- 开启后，浏览器走 **Chromium 的 `launch_persistent_context`**（可靠落盘 Cookies/LocalStorage，实测验证），**多会话共用一个持久化上下文** → 登录态全局唯一且重启后保留。
- 这是**有意权衡**：持久化模式走 Chromium（牺牲 Obscura 低内存优势），以换取**可靠的登录态落盘**。经实测 **Obscura 的 `--storage-dir` 在 CDP 客户端写入场景不落盘**，故不做默认依赖。
- 部署侧 `deploy/obscura.service` 也配了 `--storage-dir` 作**尽力而为**（可能不落盘，不保证）。**可靠登录态持久化请用按上面的 `MOSS_PERSISTABLE_BROWSER=1`**。

**验证当前真正走哪个后端：**

- 看后端启动日志：含 `Obscura 后端已连接，能力={'file': False, 'iframe': ...}` 即走 Obscura；`后端=chromium` 为回退。
- 对比进程内存：Obscura 单进程约 40MB；Chromium 是 6+ 进程合计 300MB+。
- 运行时 `browser_get_dom` / `browser_fill` 工具描述中若出现「⚠️ 当前浏览器后端能力限制」提示，即当前是 Obscura（Chromium 全能力时提示为空，完全不打扰）。

**🖥 浏览器实时视图 + 接管（P1-③方案 A/B）**：项目 ⋯ 菜单新增「浏览器」入口，打开侧边栏面板：
- **实时视图（方案 A）**：轮询 `GET /api/browser/live` 展示 agent 当前正在操作的浏览器页面——实时截图（data-url）+ 标题/URL + 结构化 DOM 摘要，每 3s 自动刷新（面板隐藏即停）。你终于能「看见」agent 在浏览器里干什么。
- **接管（方案 B）**：面板提供「在真实浏览器打开」按钮（`window.open` 当前页 URL），你可在自己的浏览器里直接打开继续操作（表单、登录态、页面状态即 agent 留下的现场）。当后端为 Obscura（CDP）时，接管端点的 `cdp_url` 字段给出 DevTools 入口供 `chrome://inspect` 连接。
- 后端端点有鉴权（`/api/browser/live`、`/api/browser/takeover-url` 均校验登录），不改变现有安全边界。

**导航静默兜底**：`browser_navigate` 等待 `networkidle` 超过 10s 未完成时，自动改走 DOM 静默兜底（`_NAV_DOM_STABLE`：timeout 5000 / quiet_ms 500 / quiet_intervals 3）；若仍不稳定会在结果里追加 ⚠️ 提示，而不是直接失败。

**DOM 抽取上限与脱敏**：结构化 DOM 抽取设 `MAX_NODES=400`、`MAX_VISITS=3000`、`MAX_TEXT=60` 上限，密码字段输出统一为 `[redacted]`。

**DOM 相关工具参数**：`browser_get_dom(max_depth=5)`（上限 8）、`browser_wait_for_dom_stable(timeout=10000, quiet_ms=500, quiet_intervals=3)`；参数会钳制到 `timeout≤60000`、`quiet_ms` 100–5000、`quiet_intervals` 2–10。

**支持的工具（全部经由同一全局浏览器实例，当前后端下均生效）：**
| 工具 | 用途 |
|------|------|
| `browser_navigate` | 导航到指定 URL |
| `browser_click` | 点击 CSS 选择器匹配的元素 |
| `browser_fill` | 在输入框中填入文本 |
| `browser_select` | 选择下拉框选项 |
| `browser_get_text` | 获取元素文本内容 |
| `browser_get_dom` | 抽取结构化 DOM 树（紧凑 selector/rect/text，密码脱敏） |
| `browser_screenshot` | 截图（全页或视口） |
| `browser_evaluate` | 执行 JavaScript |
| `browser_wait` | 等待指定时长 |
| `browser_scroll_to` | 滚动页面到元素或坐标 |
| `browser_wait_for_element` | 等待元素出现/可见 |
| `browser_wait_for_dom_stable` | 等待 DOM 停止变化（SPA/长轮询页替代 networkidle） |
| `browser_drag` | 拖拽元素到目标位置 |
| `browser_slide` | 滑块操作（含人类化轨迹模拟） |
| `browser_takeover` | 获取接管当前页面的入口 |
| `browser_form_inspect` | 检查表单字段结构 |
| `browser_form_fill` | 配合 Jev 逐字段自动填写表单 |

### 验证码识别

基于多模态大模型（如 step-3.7-flash、gpt-4o）的验证码自动识别与交互：

| 验证码类型 | 识别方式 |
|------------|----------|
| 扭曲字母/数字 | 直接返回字符，调用 `browser_fill` 填入 |
| 文字点选（汉字） | 识别汉字位置和顺序点击 |
| 图标点选 | 识别图标名称和位置，按顺序点击 |
| 滑块验证码 | 标记类型，引导 `browser_slide` 拖动 |

**工具链：**

1. `browser_captcha_recognize(source="page")` — 全页截图检测验证码
2. `browser_captcha_recognize(source="selector:#captcha")` — 验证码元素特写截图，精确坐标
3. `browser_captcha_scan_grid(rows=9, cols=16)` — 叠加 SVG 网格辅助定位
4. `browser_click_captcha(clicks=...)` — 视口坐标点击
5. `browser_captcha_click_sequence(selector, clicks, ...)` — 元素内坐标点击
6. `browser_captcha_refresh(selector)` — 低置信度时自动刷新验证码重试

**低置信度处理：** 识别置信度低于 0.5 时自动建议刷新验证码重试。

**日志上下文：** 每条日志携带 `[s:sessionId] [m:messageId]` 前缀，支持按会话和消息维度检索。

### 文件工具边界

`write_file` / `edit_file` 等写操作默认只能修改工作区内的文件。
如需编辑工作区外的文件，前端工具卡片会显示 **「授权写入」** 按钮：

1. 点击后授权该文件路径（同时自动授权其父目录）
2. 授权按用户持久化到 `~/.desktop_agent/users/{user_id}/permissions.json`，重启后仍生效；高危命令的确认执行授权也写入同一文件
3. 也可通过设置会话工作目录来扩大允许范围

### 会话工作目录

每个会话可以设置独立的工作目录，切换会话时自动恢复。工作目录内的文件操作不受"路径超出工作区"限制。

在顶部栏点击 📁 路径显示区域，输入绝对路径或相对于默认工作区的路径即可设置。设置后的目录会自动创建（如不存在），并立即生效。

支持 API：

- `PUT /sessions/{session_id}/workspace` — 设置工作目录
- `GET /sessions/{session_id}/workspace` — 获取工作目录

---


<a href="#目录">⬆ 返回目录</a>

## 右侧工作台

右上角 `#workbench-toggle` 按钮可一键展开/收起右侧工作台。面板宽度可拖拽、可最大化，展开时聊天区自动让位。面板状态（开关、宽度、当前 tab 等）持久化在 `localStorage` 的 `moss.workbench.v1`，结构为 `{open, width, tab, treeWidth, maximized, treeVisible}`，默认 `width=720` / `treeWidth=300` / `treeVisible=true`。旧状态缺失 `treeVisible` 时自动按可见处理，旧默认 `treeWidth=240` 会迁移到 `300`。

文件树支持显隐切换，默认可见；查看 diff 时自动收起，用户可随时展开。文件 tab 的图片预览复用同一套多文件标签体系。

工作台内置 4 个 tab：

- **文件**：懒加载目录树、项目下拉切换、文件名筛选；可同时打开多文件标签（上限 12），每个标签支持源码/预览切换，Markdown 走渲染、HTML/SVG 走 Blob URL 并套 `sandbox="allow-scripts"`（不给 `allow-same-origin`）；`@ 引用` 只把文件路径插入输入框，不自动发送。
- **更改**：复用 `GET /files/changes` 与 `GET /files/diff` 展示改动与 diff；非 Git 目录显示「当前目录不是 Git 仓库」。
- **终端**：见下方「交互式终端与 /ws/terminal」子节。
- **浏览器**：复用 `browser-live.js` 每 3s 轮询实时视图，Agent 执行 `browser_*` 工具时自动展开。

其它上限：多文件标签最多 12 个；「更改」徽标数量超过 99 时显示 `99+`。

复用技巧：`#file-preview-panel` 与 `#browser-float` 在初始化时用 `appendChild` 搬进 dock，id 保持不变，因此原有的 diff / 编辑 / 复制逻辑零改动即可复用。

### 交互式终端与 /ws/terminal

终端 tab 通过 `WS /ws/terminal` 提供一个真 PTY shell：Unix 下用 `pty.fork()`，`vim` / `top` 等全屏程序可用；Windows 降级为管道 shell，**无 TTY、不支持全屏 TUI**。前端采用 xterm.js + FitAddon 的 UMD 构建，已 vendored 到 `desktop/libs/`，无需任何前端构建链。终端 cwd 跟随当前项目（复用 `_workspace_for_user` / 项目 `directory_path`）。

通信协议为 JSON 文本帧：

- 前端 → 后端：`{"type":"input","data":...}`（输入）、`{"type":"resize","cols":80,"rows":24}`（窗口尺寸）
- 后端 → 前端：`{"type":"ready","cwd":...,"shell":...}`（就绪）、`output`（输出）、`exit`（退出）、`error`（错误）

安全与资源约束：

- **HTTP 认证中间件不覆盖 WebSocket**，因此在路由里显式做登录 cookie 校验，失败时 `close(4401)`。
- 并发上限 `_MAX_SESSIONS = 8`，超限时 `close(1013)`。
- 连接断开时用 `killpg` + `waitpid` 回收整个进程组，避免遗留 shell 进程。
- 依赖 `websockets>=12,<15`：uvicorn 通过动态加载选择 WS 后端，原先 `requirements` 未声明该依赖，会导致 `/ws/terminal` 与 `/ws/tool-progress` 握手失败，现已补上。

---


<a href="#目录">⬆ 返回目录</a>

## 执行过程控制

### 实时干预队列

任务执行中输入的内容不会立即打断当前步骤，而是进入干预队列：可点 ↑ 立即干预（`injectStepNow` / `promoteQueuedItem`）把排队项提前执行，或点 × 移除。写入授权获批后会立即重试被拦下的步骤（`retryAfterGrant`）。`POST /sessions/{id}/inject` 的 `mode=step` 在没有 active run 时返回 `{"ok":false,"active":false,"reason":"no_active_run"}`，不再静默入桶。

### 任务清单收尾守卫

`config.py` 中 `enable_todo_guard: bool = True` 默认开启，**它是 `AgentConfig` 的 dataclass 默认值，未进入 `config.save()` / `env_map` / 设置页，只能在代码中调整**（项目没有 `config.yaml`，唯一配置文件是 `~/.desktop_agent/config.json`）。当模型准备结束、但 todo 仍有 `pending` / `in_progress` 项时，`post_model_hook` 会注入提醒并再走一轮（每轮最多一次，标记 `【任务清单收尾检查】`）；若紧邻的 ToolMessage 含 `__CONFIRM_NEEDED__` / `__PERMISSION_NEEDED__`（模型正在等用户确认/授权）则放行。最终结束前用 `unfinished_notice()` 如实追加「还有 N 项未完成」，不篡改 todo 状态。

### 步骤展示与工具状态

步骤卡片改为「标签 + 目标」两段式展示（`toolSummary`）；SSE 的 `tool_result` 事件带 `status` / `error_kind` / `error_msg` 字段。`agent_core/tool_result.py` 的 `classify()` 只检查开头 24 字符内的显式前缀，把结果分为 `ok` / `empty` / `error` / `timeout` 四类，`⏱` 转后台归入 `ok`（不新增第五种 status），正文内容不参与判定。历史消息回放同样带 status/error。

### 并行工具调用与批次压缩

同一批 parent run 只压缩一次（`_compacted_batches` 去重）；`run_shell` 每次调用使用独立输出队列，避免并行时串流；`run_shell` 新增 `description` 参数，用于生成步骤卡片的标签。

---


<a href="#目录">⬆ 返回目录</a>

## 文件制品

如果 Agent 使用 `write_file` / `edit_file` 在工作区生成文件，最终回复会自动追加“可下载文件”区域。

Markdown 文件会同时提供：

- `预览`：在页面弹窗中渲染 Markdown
- `下载`：直接下载原文件

普通文件只提供下载链接。

---


<a href="#目录">⬆ 返回目录</a>

## Python 实时输出流

当 Agent 执行 `run_python` 时，输出会**实时流式推送**到前端的终端风格黑底代码块中，无需等待脚本执行完毕即可看到中间输出。

适用于长时间运行的脚本（如数据爬取、模型训练、批量处理）。

---


<a href="#目录">⬆ 返回目录</a>

## 附件上传与分析

支持上传 `.zip` 压缩包（最大 50MB），后端自动解压到工作区并生成文件清单：

```
[DIR]  src/
[FILE] src/main.py  (2.3KB)
[FILE] src/utils.py (1.1KB)
...
```

LLM 会直接看到项目结构，可以据此分析代码、给出建议或执行后续操作。解压后的文件保留在工作区 `~/.agent_zip/{name}_{hash}/` 目录下，Agent 可直接读写。

除 ZIP 外，输入框还支持 PDF / Word / Excel 文档附件（`.pdf` / `.doc` / `.docx` / `.xls` / `.xlsx`，上限 20MB）与图片附件（8MB），上传后落盘到 `~/agent_workspace/.agent_uploads/`。后端只保存文件、不解析内容，交由文件工具或视觉模型按需处理（见 `agent_core/services/workspace.py`）。

## 文件读取与内容搜索

`read_file` 按扩展名自动分派：文本按 `start_line` / `max_lines` 分段（上限 5000 行），超长内容保留头尾并把完整原文转存 `.agent_overflow/`；PDF / DOCX 按页抽取文本，XLSX 读取各 sheet，iPython Notebook 转纯文本并支持分段，JSON 自动美化，图片在视觉模型可用时直接附带给模型。DOC 与 XLS 旧版二进制格式需要先转换。

`search_files` 内容搜索优先使用 ripgrep，回退 GNU/BSD grep；支持 `content` / `files` / `count` 输出、上下文行、正则、跨行匹配、glob 过滤、分页，以及按文件名 glob 搜索和修改时间排序。

---


<a href="#目录">⬆ 返回目录</a>

## 长上下文处理

系统会估算 LangGraph checkpoint 中的消息长度，并按模型最大上下文窗口的配置比例触发压缩：默认 `40%`（设置页或 `AGENT_COMPACTION_RATIO` 可调），`qwen-long`、`mimo-v2.5-pro`、`gpt-4.1`、`agnes` 等大窗口模型优先使用 `85%` 策略；消息数超过 50 条时也会强制压缩。

内置识别示例：

| 模型 | 上下文窗口 |
| --- | --- |
| `gpt-4o` / `gpt-4o-mini` | 128K |
| `gpt-4.1` / `gpt-4.1-mini` | 1M |
| `qwen-long` | 1M |
| `mimo-v2.5-pro` / `mimo-*` | 1M |
| `deepseek-chat` / `deepseek-reasoner` | 64K |

达到阈值后会压缩旧消息，保留最近上下文。完整历史仍在 SQLite 中，可通过会话记录查看。

大文件、大日志和 Python 超大输出不会完整塞入模型上下文，只返回摘要、路径、开头和结尾。

---


<a href="#目录">⬆ 返回目录</a>

## Skills

Moss Agent 会加载以下目录中的 `SKILL.md`：

```text
agent_core/samples/
AGENT_SKILLS_DIR 指定目录
项目内 .opencode/skills/
项目内 skills/
项目内 .claude/skills/
项目内 .agents/skills/
```

支持两种格式：

1. 简单 Markdown 章节：`Description`、`Trigger`、`Instructions`
2. YAML frontmatter：兼容 oh-my-openagent / Superpowers 风格

示例：

```markdown
---
name: systematic-debugging
description: 系统化定位根因
triggers: [debug, 排查, 根因]
---

当用户需要排查问题时：
1. 先复现现象
2. 列出假设
3. 逐步验证
4. 给出根因和修复建议
```

侧边栏会显示已加载技能，区域固定高度并支持滚动；鼠标悬停会展示描述和触发词。用户问“你有哪些技能”时，后端会直接返回真实 SkillRegistry 内容，避免模型误报。

仓库当前共 19 个技能（`skills/` 目录，以下为完整列表），另有 `agent_core/samples/` 内置示例 `daily-report`：

| 技能 | 用途 |
|------|------|
| `agnes-image-generator` | Agnes Image 2.1 Flash 文生图 / 图生图 |
| `alibabacloud-workbench-cli` | 阿里云 Workbench CLI 操作 |
| `brainstorming` | 需求澄清、方案设计 |
| `coding-cycle` | 修改代码后自动跑测试，失败自动修复重试 |
| `database-interaction` | 自然语言数据库交互 |
| `dispatching-parallel-agents` | 并行派发独立子代理 |
| `executing-plans` | 按书面计划执行 |
| `finishing-a-development-branch` | 开发分支收尾、验证与清理 |
| `frontend-ui-ux` | 前端 UI/UX 设计 |
| `pptx-generator` | 基于 PptxGenJS 生成 PowerPoint |
| `receiving-code-review` | 接收代码审查反馈 |
| `requesting-code-review` | 主动发起代码审查，严重等级评估 |
| `subagent-driven-development` | 子代理派发 + 两阶段审查 |
| `systematic-debugging` | 系统化调试与根因定位 |
| `test-driven-development` | TDD 红绿重构 |
| `using-git-worktrees` | Git Worktree 隔离开发环境 |
| `verification-before-completion` | 完成前验证 |
| `web-video-presentation` | 文章/口播稿转点击驱动 16:9 网页演示，可选合成音频 |
| `writing-plans` | 生成实施计划 |

---


<a href="#目录">⬆ 返回目录</a>

## 子代理

`delegate_task` 可以把独立任务委派给子代理同步执行，`delegate_tasks_parallel` 可以并行派发多个独立任务。

| 子代理 | 用途 |
| --- | --- |
| `coder` | 编码实现、局部修改 |
| `reviewer` | 代码审查、风险和缺失测试检查 |
| `debugger` | 系统化排障、根因定位 |
| `searcher` | 专精互联网搜索，调用 web_search + web_fetch 整理结果 |

所有子代理都支持**实时日志流**，点击胶囊可查看执行过程（工具调用、AI 思考、结果）。

### 串行执行

```python
delegate_task(task="...", agent_type="coder", context="...")
```
主 Agent 等待子代理完成后继续。适用于有依赖关系的任务。

### 并行执行

```python
delegate_tasks_parallel('''[
  {"task": "任务1", "agent_type": "coder", "context": "..."},
  {"task": "任务2", "agent_type": "coder", "context": "..."}
]''')
```
基于 `ThreadPoolExecutor` 真正并行，同一时间最多 4 个子代理。适用于无文件/数据依赖的任务。

### 安全策略

- 子代理默认不能再调用 `delegate_task` 和 `delegate_tasks_parallel`，避免递归委派
- 每个子代理的 prompt 必须完全自包含
- 并行任务的同一文件同一时间只能被一个子代理修改

---


<a href="#目录">⬆ 返回目录</a>

## 长期记忆

长期记忆按用户隔离，适合保存：

- 用户偏好：默认语言、回答风格
- 项目事实：部署目录、端口、常用服务器
- 长期约定：公网部署必须开启登录保护

工具：

```text
remember
recall_memory
forget_memory
list_memories
```

当前采用显式记忆策略：只有用户明确要求“记住/以后记得/保存偏好”时才写入。不要保存 API Key、密码、Cookie、Token 等敏感信息。

页面顶部“记忆”按钮可打开管理面板，支持新增、搜索和删除。

---


<a href="#目录">⬆ 返回目录</a>

## 自进化记忆（Case→Skill 蒸馏）

Moss Agent 内置借鉴 EverOS 的自进化机制：Agent 完成带工具调用的任务后，`reflect_on_task` 会提炼出一条 technique 反思，`case_forge` 把同类反思累积成结构化 Case，达到阈值后自动起草候选 SKILL.md 进入「待审批目录」，由用户确认后生效。

### 闭环

```text
Agent 完成任务
   └─ reflect_on_task → 一条 technique（{t, v}）
        └─ case_forge.accumulate_case → 结构化 Case（背景/动作序列/结果/出现次数）
             └─ 同一 Case occurrences ≥ 3（_CASE_PROMOTE_THRESHOLD）
                  └─ 起草候选 SKILL.md → skills_dir/pending/
                       ├─ 用户 approve → 移入技能目录 + registry.reload() → 下次命中触发词时生效
                       └─ 用户 reject  → 丢弃候选
```

### 特性

- **半自动**：生成后待用户确认再生效，避免单次偶发方法污染技能库
- **动作序列**：记录工具调用轨迹（去重、封顶 12 步），蒸馏出的 SKILL.md 含可复用步骤
- **幂等**：同 topic 同方法用全文 hash 指纹防碰撞（不同方法各自成 Case）
- **Markdown 可读镜像**：记忆库同时输出可读 Markdown，便于人工审查
- **双轨正交检索**：case（可执行技能轨迹）与 preference/avoid（偏好/踩坑）分轨检索，互不污染；检索支持同义词扩展与相关性阈值过滤
- **审批接口**：`/skills/pending` 列表、`/skills/pending/approve`、`/skills/pending/reject`（body 含 `name`）；桌面端设置页提供待审批技能面板

---


<a href="#目录">⬆ 返回目录</a>

## 多页签与 SSE 持久化

### 多页签

桌面端支持在同一界面打开多个会话页签，无需切换侧边栏即可并行查看多个对话。

- **状态持久化**：打开/关闭/激活页签实时写入 `localStorage`（`desktop_chat_tabs_v1`），刷新浏览器自动还原所有页签并加载各自的历史消息
- **工作台状态**：右侧工作台的开关/宽度/当前 tab 等状态额外持久化在 `localStorage`（`moss.workbench.v1`）
- **loading 效果**：正在请求中的页签标题带浅蓝扫光动画（参考 deepseek-harness 风格），请求结束自动停止
- **会话隔离**：每个页签的 SSE 流、运行状态、停止逻辑互相独立，不会串台

### SSE 持久化

流式消息（工具调用、思考、输出）实时落盘到文件。刷新浏览器或关闭重开后，可从文件恢复已生成的完整轨迹，不会因断连丢失上下文。

---


<a href="#目录">⬆ 返回目录</a>

## 定时任务

侧边栏「定时任务」面板支持按项目管理 cron 定时任务。

| 功能 | 说明 |
| --- | --- |
| 创建/编辑 | 指定 cron 表达式 + 项目工作区 + 提示词，后端按 schedule 自动触发 |
| 表达式解析 | `/cron/parse` 支持标准 5 段 cron，返回人类可读描述（如「每天 09:00」） |
| 手动立即执行 | 「立即执行」按钮，执行过程写入固定会话 `cron_sess_{taskId}`，自动打开该会话展示轨迹 |
| 管理 | 按项目列表、按 taskId 编辑/删除；全局列表支持跨项目 |

API：

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/cron` | GET/POST | 列出所有定时任务 / 创建 |
| `/cron/{task_id}` | PUT/DELETE | 更新 / 删除 |
| `/cron/parse` | POST | 解析 cron 表达式 |
| `/cron/{task_id}/run` | POST | 手动立即执行 |
| `/projects/{project_id}/cron` | GET | 列出某项目的定时任务 |

---


<a href="#目录">⬆ 返回目录</a>

## 征询用户

`ask_user` 工具允许 Agent 在执行中主动向用户征询意见，弹出选项（+可选自定义输入）等待用户拍板后再继续。

- **适用场景**：多个互斥方案需选择、涉及用户资源/账户操作需确认、需用户补充关键参数
- **阻塞式**：调用后当前任务暂停，前端弹出问卷弹窗，用户提交后 Agent 继续
- **多页签不串台**：弹窗绑定当前会话的 `thread_key`，多页签环境下不会因切换会话导致提交失败

---


<a href="#目录">⬆ 返回目录</a>

## 插件系统

支持第三方插件扩展 Agent 能力，包括自定义工具、事件钩子、SSE 事件推送和前端 UI 注入。

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/plugins` | GET | 列出已加载插件 |
| `/plugin-frontend` | GET | 获取插件注入的前端资源 |
| `/plugin-state/{plugin_id}` | GET/POST | 读取 / 保存插件的持久化设置 |

插件参数变更时自动热重载，无需重启服务。

---


<a href="#目录">⬆ 返回目录</a>

## Jev 决策库

通用 LLM 决策层，将复杂判断封装为可复用决策，接入多个工具场景：

| 场景 | 说明 |
| --- | --- |
| 表单自动填充 | `browser_form_fill` 用 Jev 逐字段决策（单选/复选/提交），文本字段由 values 提供 |
| Shell 风险门控 | `run_shell` 高危命令前 Jev 判断语义风险，命中则拦截 |
| 验证码置信度 | 识别结果交叉校验，低置信度建议刷新重试 |
| 上下文压缩 | 判别式压缩（保留/丢弃决策），替代简单截断 |

Jev 调用遇到 4xx 确定性失败会触发熔断，默认 `JEV_DOWN_SECONDS=300`，熔断期间静默降级（不再反复请求）；可用 `reset_jev_breaker()` 手动复位。

---


<a href="#目录">⬆ 返回目录</a>

## 微信集成

Moss Agent 通过**腾讯官方 iLink Bot API** 接入微信个人号，让你可以直接在微信里与 Agent 对话。

### 特性

- **官方合法**：基于腾讯 iLink 协议，有法律条款背书，无封号风险
- **无需公网 IP**：客户端主动长轮询微信服务器，不需要 ngrok / frp / 公网域名
- **扫码一次，永久使用**：Token 持久化到本地文件，服务重启后自动恢复轮询
- **多用户隔离**：每个平台用户可绑定独立的微信 Bot，token、会话、轮询完全隔离
- **信息零存储**：腾讯仅做消息管道中转，不存储你的消息内容和 AI 输出
- **图文消息**：支持接收用户发送的图片+文字提问，也支持 Agent 生成图片后主动向用户发送图文消息（CDN 上传 + AES 加密）
- **会话同步**：微信中的对话自动保存到 Web 端会话列表，带 💬 图标标识；同名 ID 的 Web 和微信会话各自独立展示

### 使用步骤

#### 1. 安装依赖

```bash
pip install qrcode[pil]
```

#### 2. 重启服务

确保后端已加载最新代码（`agent_core/wechat_bot.py`）。

#### 3. 扫码登录

浏览器访问：

```
http://localhost:8899/wechat/qrcode
```

页面会显示微信登录二维码，用手机微信扫码并确认。扫码成功后 Bot 自动开始轮询消息。

如果是多用户环境，每个用户访问 `/wechat/qrcode` 都会生成**属于该用户的二维码**，token 按用户隔离存储。

#### 4. 开始使用

在微信里给 Bot 发送消息，Agent 会自动回复。回复内容会同步显示在 Web 端的会话列表中（带 💬 图标标记）。

支持在微信内通过指令管理会话：

| 指令 | 说明 |
|------|------|
| `/new` | 创建新会话 |
| `/list` | 列出所有会话（带序号），显示 sessionId 和最后一条用户消息，当前会话用 `→` 标记 |
| `/switch <序号\|sessionId>` | 切换到指定会话（支持 `/list` 显示的序号或原始 ID） |
| `/delete <序号\|sessionId> [...]` | 删除一个或多个历史会话（空格分隔多个，支持序号或原始 ID；删除后自动回显删除后的最新会话清单并刷新序号映射；删除当前会话后，下一轮消息会自动重建默认会话） |

### 管理端点

| 端点 | 方法 | 说明 |
|------|------|------|
| `/wechat/qrcode` | GET | 微信扫码登录页面（返回 HTML，按当前登录用户生成二维码） |
| `/wechat/qrcode-status?qrcode=xxx` | GET | 轮询扫码状态 |
| `/wechat/status` | GET | 查看当前用户的登录/运行状态 |
| `/wechat/start` | POST | 手动启动当前用户的消息轮询 |
| `/wechat/stop` | POST | 停止当前用户的消息轮询 |
| `/wechat/sessions` | GET | 列出当前用户的微信 Bot 会话列表 |
| `/wechat/sessions/{id}` | GET | 获取当前用户的微信会话消息详情 |

每个用户的 token 存储在独立目录 `~/.desktop_agent/wechat_{user_id}/` 下，互不干扰。服务重启后，所有已登录用户的 Bot 自动恢复轮询。

### 注意事项

- 首次使用必须先扫码登录（一次即可，Token 持久化）
- Agent 处理消息需要一定时间（通常 30-60 秒），处理期间微信会显示"对方正在输入..."
- 目前只支持 1 对 1 私聊，不支持群消息
- 腾讯保留控制权，可能会限速或调整策略

---


<a href="#目录">⬆ 返回目录</a>

## WorkBuddy 网关

内置一个**无第三方依赖（仅标准库）**的 WorkBuddy OpenAI 兼容 shim 网关（`agent_core/workbuddy_gateway.py`），把 Moss Agent 接到 WorkBuddy CN 网关，并通过 `/v1/responses` 协议桥支持 Codex CLI：

- 凭据优先读取 dsh 插件持续刷新的 `~/.dsh/workbuddy-vault/cn/*.json`，回退 `~/workbuddy-tokens/workbuddy-cn-tokens.json` / `~/.workbuddy-tokens/workbuddy-cn-tokens.json`；候选文件按 JWT `exp` 取最大值，`WB_TOKEN_FILE` 可显式覆盖
- 设备指纹来自 `~/.dsh/.workbuddy-device.json` 的 salt，与 WorkBuddy 桌面端共享同一台机器标识
- 上游强制 `stream=true`，shim 逐块原样透传标准 OpenAI SSE（`chat.completion.chunk`），保证打字机体验
- 同时提供 **Anthropic 兼容**入口（`agent_core/anthropic_compat.py`），可供 Claude Code 等客户端接入

### 启动与管理

```bash
# 默认端口 15721（可用 WB_SHIM_PORT 覆盖）
nohup .venv/bin/python agent_core/workbuddy_gateway.py 15721 \
  >> ~/.desktop_agent/logs/workbuddy-shim.log 2>&1 &

# 或用项目根的 start-shim.sh（systemd 环境下会自动走 systemctl 重启 workbuddy-gateway.service；macOS 由 launchd 托管时优先走 launchctl）
./start-shim.sh
```

环境变量：

| 变量 | 说明 | 默认 |
|------|------|------|
| `WB_SHIM_PORT` | shim 监听端口 | `15721` |
| `WB_TOKEN_FILE` | 显式指定凭据文件；不设时从 vault / 快照中按 JWT `exp` 择优 | 自动选择 |
| `WB_DEFAULT_MODEL` | 不在上游白名单内的模型名统一映射到此模型 | `hy4flash-free` |

### 设置页「同步 WorkBuddy Token」

`POST /settings/workbuddy/sync-token`（管理员）一键完成：

1. 解析 token JWT 的 `exp`，判断是否缺失/过期/即将过期，返回剩余天数
2. 确保 shim 存活——未运行则拉起；本机由 systemd 托管时走 `systemctl restart workbuddy-gateway.service`，macOS 由 launchd 托管时走 `launchctl kickstart -k`。两类托管方式都避免与 KeepAlive 抢端口
3. 重启后轮询 `/health`（最多 8s）等待真正就绪，避免「刚重启就查」误报未启动
4. 打一次真实 `/v1/chat/completions` 请求做端到端健康检查，返回结构化结果

> **注意**：「同步」只做 **校验 + 拉起 shim + 健康检查**，不逆向解密 WorkBuddy 桌面端的加密 auth 文件。token 过期时的正确恢复路径是：**先在 WorkBuddy 桌面端重新登录（会重新生成明文副本），再点同步**。

Codex CLI 通过 shim 的 `/v1/responses` 桥使用当前 provider / model（非 WorkBuddy Provider 走 `/p/<provider>` 前缀转发到其配置的上游）；发送区选择的思考档位会经 `turn/start` 的 `effort` 透传给 Codex（未选择时可用 `AGENT_REASONING_EFFORT` 提供默认值）。使用 Codex 前需确保 shim 已启动。

---


<a href="#目录">⬆ 返回目录</a>

## 数据库交互

Moss Agent 内置 `dbcli` 数据库交互系统，让 Agent 可以直接用自然语言与数据库对话。

### 架构

```
用户 ═▶ Agent ═▶ database_tool（Agent 工具）
                         │
                    dbcli 核心库
                  ┌─ auth.py   —— 列级/行级权限控制
                  ├─ connection.py —— SQLAlchemy 连接池
                  ├─ query.py  —— SQL 执行与结果格式化
                  └─ schema.py —— 表结构自省
                         │
              ┌──────────┼──────────┐
           SQLite    PostgreSQL    MySQL
```

### 使用方法

在设置弹窗的「数据库」面板中添加/测试/保存连接，然后 Agent 就能直接查询：

```
用户：帮我查一下 orders 表里上周的订单
Agent：先调用 db_schema 查看 orders 表结构，再生成 SQL 查询并返回结果
```

### 命令行

```bash
cd agent_core
python -m dbcli.cli query "SELECT count(*) FROM users" --conn prod_db
python -m dbcli.cli schema --conn prod_db --table orders
python -m dbcli.cli connect list
python -m dbcli.cli connect test my_db
```

### 权限控制

数据库面板默认开启只读模式，更细粒度的权限在 `~/.desktop_agent/dbcli/permissions.yaml` 中配置：

```yaml
roles:
  analyst:
    databases:
      prod_db:
        - table: orders
          columns_allow: [id, amount, status, created_at]  # 列级白名单
          row_filter: "dept_id = {{user.dept_id}}"          # 行级过滤
          allow_write: false
          max_rows: 200
```

### 配置文件

- 数据库连接：`~/.desktop_agent/dbcli/connections.yaml`
- 权限规则：`~/.desktop_agent/dbcli/permissions.yaml`

---


<a href="#目录">⬆ 返回目录</a>

## 远程部署

### Docker（推荐）

```bash
git clone https://gitee.com/mingwuda/desktop-agent.git
cd desktop-agent

# 配置环境变量
cp .env.example .env
# 编辑 .env 填入 API Key 和用户密码
vim .env
```

`.env` 示例：

```bash
# 模型配置
LLM_API_KEY=sk-your-api-key-here
LLM_MODEL=gpt-4o
LLM_BASE_URL=
LLM_PROVIDER=openai

# 用户管理（多个用户用 ; 分隔，格式 user:password;user2:password2）
AGENT_USERS=admin:your-strong-password;guest:guest123

# 可选
# AGENT_CONTEXT_WINDOW_TOKENS=128000
# AGENT_RECURSION_LIMIT=60
```

启动：

```bash
docker compose up -d --build
```

访问 `http://<服务器IP>:8080`，首次启动自动创建默认用户。配置、会话数据和工作区文件保存在 Docker volumes 中，重启不丢失。

```bash
# 查看日志
docker compose logs -f agent

# 停止
docker compose down

# 数据备份
docker run --rm -v desktop-agent_agent_data:/data -v $(pwd):/backup alpine cp -r /data /backup/agent_data_backup
```

### systemd 部署

示例部署到 `/opt/desktop-agent`，监听 `8080`：

```bash
git clone https://gitee.com/mingwuda/desktop-agent.git /opt/desktop-agent
cd /opt/desktop-agent
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip setuptools wheel
.venv/bin/python -m pip install -r requirements.txt
```

systemd 示例：

```ini
[Unit]
Description=Moss Agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
# 安装路径从环境变量读取，未配置时使用下方默认值（${VAR:-默认值}）。
# 两种覆盖方式任选其一：
#   方式 A（推荐）：把变量写进 /etc/default/desktop-agent，本 unit 自动加载
#       echo 'DA_HOME=/srv/desktop-agent' > /etc/default/desktop-agent
#       echo 'DA_PYTHON=/srv/desktop-agent/.venv/bin/python' >> /etc/default/desktop-agent
#   方式 B：直接在下方用 Environment= 改默认值
EnvironmentFile=-/etc/default/desktop-agent
WorkingDirectory=${DA_HOME:-/opt/desktop-agent}
ExecStart=${DA_PYTHON:-/opt/desktop-agent/.venv/bin/python} agent_core/main.py
# 崩溃自动拉起，比 nohup 更稳；守护进程（guardian）也依赖此 unit 名做 Restart
Restart=always
RestartSec=5
# 配置开关在此注入（按需取消注释；不配置则按 config.json / 默认值）
# Environment=AGENT_SELF_EVOLUTION=1
# Environment=AGENT_SELF_HEALING=1
# Environment=AGENT_SELF_HEALING_INTERVAL=600
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

Guardian 守护进程 unit（可选，用于 boot 自愈 + 健康巡检）：

```ini
[Unit]
Description=Desktop Agent 守护进程（控制面：巡检与自愈编排）
# 依赖主服务先起来；主服务挂了由它自己的 unit 拉起，本单元只管守护进程自身
After=network.target desktop-agent.service
Wants=desktop-agent.service

[Service]
Type=simple
# 运行时参数（含健康探针 URL、重启命令）从 /etc/default/desktop-agent-guardian 读取
EnvironmentFile=-/etc/default/desktop-agent-guardian
# WorkingDirectory 必须是仓库根：python -m agent_core.xxx 靠 cwd 加入 sys.path 才能找到 agent_core 包
WorkingDirectory=/opt/desktop-agent
ExecStart=/opt/desktop-agent/.venv/bin/python -m agent_core.guardian_daemon
# 恢复时执行的重启命令（值含空格必须加引号）；主服务用 systemd 管理
Environment="SELF_HEAL_RESTART_CMD=systemctl restart desktop-agent"
# 健康探针默认 http://127.0.0.1:8899/health，可在 /etc/default/desktop-agent-guardian 覆盖
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

启动：

```bash
systemctl daemon-reload
systemctl enable desktop-agent
systemctl enable desktop-agent-guardian
systemctl restart desktop-agent desktop-agent-guardian
systemctl status desktop-agent desktop-agent-guardian
```

查看日志：

```bash
journalctl -u desktop-agent -f
journalctl -u desktop-agent-guardian -f
```

公网部署建议放在 HTTPS 反向代理后，并设置强密码和固定 `DESKTOP_AGENT_AUTH_SECRET`。

---


<a href="#目录">⬆ 返回目录</a>

## 系统守护与自愈

Moss Agent 提供 Guardian 守护进程，实现 boot 自愈、健康巡检和崩溃自动重启。采用**双进程双 unit** 架构：

- `desktop-agent.service`：主服务 unit，负责运行 FastAPI 后端
- `desktop-agent-guardian.service`：守护进程 unit，负责健康巡检与自愈编排

### 架构

```text
systemd
 ├─ desktop-agent.service (主服务)
 │    └─ agent_core/main.py
 └─ desktop-agent-guardian.service (守护进程)
      └─ agent_core/guardian_daemon.py
           ├─ 定期探活 /health
           ├─ 检测到异常时执行 SELF_HEAL_RESTART_CMD
           └─ 启动时自检常见问题并修复
```

### 核心特性

- **Boot 自愈**：服务启动时自动检测并修复常见问题
- **健康巡检**：定期访问主服务 `/health` 接口，确认服务存活
- **崩溃自动重启**：主服务异常退出后，由 systemd 自动拉起；守护进程可执行额外重启命令
- **配置外置**：健康探针 URL、重启命令等通过 `/etc/default/desktop-agent-guardian` 覆盖，无需修改 unit 文件
- **双 unit 协作**：主服务 unit 负责自身 `Restart=always`，守护进程 unit 负责更高层级的巡检与编排

### 配置覆盖

在 `/etc/default/desktop-agent-guardian` 中可覆盖：

```bash
# 健康探针 URL（默认 http://127.0.0.1:8899/health）
SELF_HEAL_HEALTH_URL=http://127.0.0.1:8080/health

# 自愈重启命令（默认 systemctl restart desktop-agent）
SELF_HEAL_RESTART_CMD="systemctl restart desktop-agent"
```

主服务路径配置写在 `/etc/default/desktop-agent`：

```bash
DA_HOME=/srv/desktop-agent
DA_PYTHON=/srv/desktop-agent/.venv/bin/python
```

### 管理命令

```bash
# 查看主服务状态
systemctl status desktop-agent

# 查看守护进程状态
systemctl status desktop-agent-guardian

# 重启主服务
systemctl restart desktop-agent

# 重启守护进程
systemctl restart desktop-agent-guardian

# 查看主服务日志
journalctl -u desktop-agent -f

# 查看守护进程日志
journalctl -u desktop-agent-guardian -f
```

---


<a href="#目录">⬆ 返回目录</a>

## Windows 打包

Windows 桌面版**统一以 Electron 安装包形式分发**（双击安装、无浏览器、不暴露端口）。PyInstaller 构建出的后端目录只作为 Electron 打包的内部输入，不再单独对外分发。

底层后端构建（供 Electron 打包消费，不直接分发）：

```cmd
packaging\windows\build.cmd
```

或：

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\windows\build.ps1
```

输出：

```text
dist\windows\DesktopAgent-Windows\   # 自包含后端目录（被 electron-builder 收进安装包）
```

> 注意：`packaging/windows/DesktopAgent.spec` 的 `hiddenimports` 必须包含 `websockets`（uvicorn 通过 importlib 动态加载 WS 后端，PyInstaller 静态扫描不到），否则打包版 `/ws/terminal` 与 `/ws/tool-progress` 会握手失败。

### Electron 桌面应用（唯一桌面交付形态）

如果你希望用户像使用原生桌面软件一样——**双击安装、无浏览器、不暴露本地端口**，可用 Electron 把同一套后端与前端包装成原生窗口：

```cmd
packaging\windows\build-electron.cmd
```

后端构建默认**自动探测**：若 `dist\windows\DesktopAgent-Windows\DesktopAgent.exe` 已存在则跳过后端重建、直接重新打包；产物缺失时自动先构建后端。

可选参数：

- `--rebuild-backend`：即使后端产物已存在，也强制重新构建后端后再打包。

输出：

```text
dist\electron\MossAgent-Setup-0.1.1.exe   # NSIS 安装包
```

安装包内置 Electron 运行时、Python 后端（含 Playwright Chromium）。用户双击安装后从桌面/开始菜单快捷方式启动，首次启动自动拉起后端并加载窗口，**全程不出现浏览器、不显示端口、无需联网下载任何东西**。

> 说明：Electron 窗口壳通过 `main.py` 的随机端口能力（`AGENT_PORT=0`，监听地址打印为 `AGENT_LISTEN_URL=` 一行供解析）加载后端，前端代码零改动。浏览器开发形态（`python main.py` / `start.sh`）仍保留用于本地调试，但**非用户交付**；Windows 桌面端唯一对外交付形态为上面的 Electron 安装包，早期的解压版 `Start Moss Agent.bat` 已停止分发。

#### macOS 打包（Electron 桌面应用）

同样用 Electron 把同一套后端与前端包装成 macOS 原生窗口应用。**打包必须在 macOS 机器上完成**——electron-builder 需要系统的 `codesign` / `ditto`，且 PyInstaller 不支持交叉编译（无法在 Windows 上打出 macOS 二进制）。

后端构建（PyInstaller，产出 `dist/macos/DesktopAgent-macOS/`）：

```bash
bash packaging/macos/build.sh
```

一键打包成 dmg（默认 Apple Silicon / arm64，适配 M 系列 Mac）：

```bash
bash packaging/macos/build-electron-mac.sh
```

后端构建默认**自动探测**：若 `dist/macos/DesktopAgent-macOS/DesktopAgent` 已存在则跳过后端重建、直接重新打包；产物缺失时自动先构建后端。

可选参数：

- `--rebuild-backend`：即使后端产物已存在，也强制重新构建后端后再打包。
- `--x64`：打包 Intel 版（x86_64）。
- `--universal`：打包通用二进制（同时含 arm64 与 x86_64）。

输出（取决于架构参数）：

```text
dist/electron/Moss Agent-0.1.1-arm64.dmg      # Apple Silicon 安装镜像（默认）
dist/electron/Moss Agent-0.1.1-x64.dmg        # Intel 安装镜像
dist/electron/Moss Agent-0.1.1.dmg            # 通用安装镜像（--universal）
```

> 代码签名：未签名的 dmg 在其它 Mac 上会被 Gatekeeper 拦截（"无法验证开发者"）。如需对外分发，请在 `electron/package.json` 的 `mac.identity` 填入 Apple 开发者证书、并配置 `afterSign` / `notarize` 后重跑脚本。开发自用可在「系统设置 → 隐私与安全性」中手动允许。

> 说明：macOS 与 Windows 共用同一套 `electron/` 桌面壳——`main.js` 已跨平台识别后端产物（Windows 的 `DesktopAgent.exe` 与 macOS 的 `DesktopAgent`），前端 / 后端代码均无需改动。

依赖排查：

```cmd
packaging\windows\verify-venv.cmd
packaging\windows\verify-venv.cmd run
```

内网 PyPI：

```cmd
set DESKTOP_AGENT_PIP_INDEX_URL=http://your-internal-pypi/simple/
set DESKTOP_AGENT_PIP_TRUSTED_HOST=your-internal-pypi-host
```

---


<a href="#目录">⬆ 返回目录</a>

## 项目结构

```text
desktop-agent/
├── agent_core/
│   ├── main.py                 # FastAPI 入口、middleware、Agent 生命周期
│   ├── agent.py                # Mixin 组合壳（仅导入）
│   ├── agent_init.py           # 初始化/模型装配
│   ├── agent_run.py            # LangGraph 流式执行/SSE
│   ├── agent_chat.py           # 模型调用/反思
│   ├── agent_helpers.py        # 上下文压缩/todo 守卫
│   ├── claude_agent.py         # Claude Code CLI stream-json 驱动
│   ├── tool_result.py          # 工具结果状态分类
│   ├── claude_agent.py         # Claude CLI stream-json 通道
│   ├── codex_agent.py          # Codex CLI app-server 通道
│   ├── codex_responses.py      # Responses → chat.completions 协议桥
│   ├── anthropic_compat.py     # Anthropic ↔ OpenAI 协议兼容
│   ├── workbuddy_gateway.py    # WorkBuddy OpenAI / Anthropic / Responses shim
│   ├── workbuddy_cred.py       # WorkBuddy 凭据候选与按 exp 择优
│   ├── updater.py              # 应用更新检查与安装
│   ├── config.py               # Provider、模型、环境变量和配置持久化
│   ├── context_manager.py      # 上下文估算、阈值和压缩
│   ├── subagents.py            # coder/reviewer/debugger/searcher 子代理 + 并行支持
│   ├── case_forge.py           # Case→Skill 离线蒸馏（自进化闭环）
│   ├── plugin_loader.py        # 插件加载器（参数变更热重载）
│   ├── session_store.py        # SQLite 会话存储（按用户隔离）
│   ├── user_manager.py         # 多用户数据目录管理
│   ├── cron_service.py         # 定时任务调度服务
│   ├── api/                    # API 路由模块
│   │   ├── deps.py             # 认证依赖（get_current_user、require_admin）
│   │   ├── auth.py             # 登录/登出/修改密码路由
│   │   └── routes/
│   │       ├── agent.py        # /run、/run/stream 路由（按会话分发执行引擎）
│   │       ├── agents.py       # Agent 定义表、CLI 检测与安装/更新
│   │       ├── sessions.py     # 会话 CRUD（Web + 微信独立命名空间）
│   │       ├── skills.py       # Skills 列表与热加载
│   │       ├── artifacts.py    # 文件制品下载与预览
│   │       ├── files.py        # 文件浏览、读取、Diff、提交、推送
│   │       ├── db.py           # 数据库连接管理
│   │       ├── system.py       # 设置与用户管理
│   │       ├── wechat.py       # 微信 Bot 管理端点
│   │       ├── admin_evolution.py # 自进化审批相关路由
│   │       ├── browser.py      # 浏览器相关路由
│   │       ├── cron.py         # 定时任务路由
│   │       ├── mcp.py          # MCP 相关路由
│   │       ├── projects.py     # 项目相关路由
│   │       ├── terminal.py     # 终端 WebSocket 路由
│   │       ├── update.py       # 更新相关路由
│   │       ├── agents.py       # Agent 状态检测与 CLI 安装 / 更新
│   │       ├── workbuddy_sync.py # WorkBuddy Token 校验与健康检查
│   │       └── monitoring.py   # 用量统计与健康检查
│   ├── services/
│   │   ├── workspace.py        # 工作区与 ZIP 解压工具
│   │   ├── git.py              # Git 操作服务
│   │   └── agent_service.py    # Agent 调用封装
│   ├── network_resolver.py     # DNS 兜底解析
│   ├── dbcli/                   # 数据库交互核心库
│   │   ├── auth.py              # 列级/行级权限引擎
│   │   ├── connection.py        # SQLAlchemy 连接池
│   │   ├── query.py             # SQL 执行与结果格式化
│   │   ├── schema.py            # 表结构自省
│   │   ├── config.py            # 连接与权限配置管理
│   │   ├── cli.py               # Click 命令行工具
│   │   └── permissions.yaml     # 权限规则模板
│   ├── memory/
│   │   ├── local_memory.py     # 长期记忆
│   │   └── fts_index.py        # 全文检索索引
│   ├── monitoring/
│   │   ├── usage_tracker.py    # 用量统计
│   │   └── tool_diagnostics.py # 工具调用诊断
│   ├── skills/
│   │   ├── loader.py           # SKILL.md 解析（支持 YAML frontmatter）
│   │   └── registry.py         # SkillRegistry 技能注册表
│   ├── samples/                # 示例技能
│   └── tools/
│       ├── file_tools.py       # 文件工具（含工作区外授权机制）
│       ├── code_tools.py       # Python 执行
│       ├── shell_tools.py      # Shell 命令执行（跨平台，安全拦截）
│       ├── git_tools.py        # Git 工具（含白名单安全验证）
│       ├── web_tools.py        # 搜索和网页抓取
│       ├── browser_tools.py    # 浏览器自动化 + 验证码识别（Playwright，截图 token URL）
│       ├── memory_tools.py     # 记忆工具
│       ├── system_tools.py     # 系统信息和 Skills 列表
│       ├── database_tool.py    # 数据库交互工具（db_schema, db_query, db_connections）
│       ├── ask_user_tools.py   # ask_user 征询工具
│       ├── mcp_tools.py        # MCP 工具集成
│       ├── ocr_tools.py        # OCR 图片识别工具
│       ├── session_tools.py    # 会话相关工具
│       ├── context_tools.py    # 上下文相关工具
│       ├── jev_tools.py        # Jev 决策工具
│       ├── resource_limits.py  # 子进程资源限制
│       ├── vision_router.py    # 视觉模型路由
│       ├── async_tasks.py      # 异步任务
│       └── todo_tools.py       # Todo 清单任务分解与进度跟踪
├── desktop/
│   ├── index.html              # 单页前端（已拆分为 js/styles/libs 子目录）
│   ├── js/features/agent-center.js # Agent 管理页（表驱动卡片与安装/更新）
│   ├── js/features/workbench*.js  # 右侧工作台前端逻辑
│   ├── styles/workbench.css    # 工作台样式
│   └── libs/xterm*             # vendored xterm.js UMD 构建
├── skills/                     # 项目内 Skills（19 个）
├── electron/                   # Electron 桌面壳（跨平台：main.js / package.json / loading.html）
├── packaging/windows/          # Windows 打包脚本（build.cmd / build-electron.cmd）
├── packaging/macos/            # macOS 打包脚本（build.sh / build-electron-mac.sh）
├── start.sh
├── start.cmd
├── generate_login_url.py
└── requirements.txt
```

---


<a href="#目录">⬆ 返回目录</a>

## 技术栈

| 层面 | 技术 |
| --- | --- |
| Agent | LangGraph ReAct Agent |
| LLM 接口 | LangChain OpenAI / Anthropic，兼容 OpenAI 风格接口 |
| 后端 | FastAPI + Uvicorn |
| 前端 | 原生 HTML/CSS/JS + marked.js + highlight.js |
| 状态 | LangGraph MemorySaver + SQLite |
| 认证 | HttpOnly Cookie + HMAC 签名 |
| 运行时 | Python 3.10+（Docker 为 3.12） |

---


<a href="#目录">⬆ 返回目录</a>

## 安全边界

- 工具默认限制在当前用户工作区内；编辑工作区外文件需显式授权，授权按用户持久化到 `permissions.json`（重启后仍生效），也可通过设置会话工作目录扩大允许范围。
- Claude CLI 会话使用结构化权限（`dontAsk` + allow/deny），不再全局跳过权限检查；删除、磁盘/关机、权限变更、强推、重置等破坏性操作默认拒绝。
- 文件下载和预览只能访问当前用户工作区内的文件。
- Git 高风险命令默认不开放。
- Shell 命令禁止提权、格式化磁盘、fork bomb 等危险操作。
- 图片不会持久化保存到历史数据库。
- 长期记忆需要用户明确要求才写入，超过 10 天自动清理。
- 多用户微信 Bot token 按用户隔离存储，互不干扰。
- 公网部署必须配置强密码、固定密钥和 HTTPS。
- `/files/read` 与 `/files/write` 统一用 `target.resolve().relative_to(base.resolve())` 做包含检查（替代原先的系统目录前缀黑名单，修复 macOS `/etc/passwd → /private/etc/passwd` 绕过与符号链接逃逸），越界返回 403。
- WebSocket 端点需显式校验登录 cookie（HTTP 认证 middleware 不覆盖 WS 握手）。
- 交互式终端会话并发上限 8，超限拒绝新连接。
## API

启动后访问：

```text
http://127.0.0.1:8899/docs
```

主要接口：

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/` | GET | 桌面 UI |
| `/login` | GET | 登录页 |
| `/auth/login` | POST | 登录 |
| `/auth/logout` | POST | 退出 |
| `/auth/token-login` | GET | 短期 Token 登录 |
| `/run` | POST | 非流式执行（仅内置 desktop-agent；Claude / Codex 会话只走 `/run/stream`） |
| `/run/stream` | POST | SSE 流式执行（desktop-agent 与 Claude / Codex CLI 会话统一入口） |
| `/sessions` | GET/POST | 列出或创建会话 |
| `/sessions/{id}` | GET/DELETE | 获取或删除会话 |
| `/sessions/{id}/rename` | PUT | 重命名会话 |
| `/sessions/{id}/workspace` | GET/PUT | 获取或设置会话工作目录 |
| `/permissions/grant-path` | POST | 授权工作区外路径写入 |
| `/permissions/granted-paths` | GET | 查看已授权的路径列表 |
| `/permissions/grant-command` | POST | 授权当前用户执行已确认的高危命令 |
| `/skills` | GET | 列出 Skills |
| `/skills/reload` | POST | 热加载 Skills |
| `/subagents` | GET | 列出子代理类型 |
| `/subagents/tasks/{id}` | GET | 查询子代理任务 |
| `/memories` | GET/POST | 查询或保存长期记忆 |
| `/memories/{key}` | DELETE | 删除长期记忆 |
| `/artifacts/download` | GET | 下载工作区文件制品 |
| `/artifacts/preview` | GET | 预览 Markdown 制品 |
| `/settings` | GET/POST | 读取或保存配置 |
| `/usage` | GET | 今日用量 |
| `/usage/session` | GET | 会话用量 |
| `/usage/history` | GET | 历史用量 |
| `/users` | GET/POST | 管理用户 |
| `/users/{user_id}` | DELETE | 删除用户 |
| `/users/me` | GET | 当前登录用户 |
| `/db/connections` | GET/POST | 列出或添加数据库连接 |
| `/db/connections/{name}` | DELETE | 删除数据库连接 |
| `/db/connections/{name}/test` | POST | 测试已保存连接 |
| `/db/test-connection` | POST | 测试未保存连接（表单预测试） |
| `/db/permissions` | GET/PUT | 读写权限配置 |
| `/db/query` | POST | 执行 SQL 查询（含权限检查） |
| `/db/schema/{connection_name}` | GET | 获取数据库表结构 |
| `/wechat/qrcode` | GET | 微信扫码登录页 |
| `/wechat/status` | GET | 微信 Bot 状态 |
| `/wechat/start` | POST | 启动微信轮询 |
| `/wechat/stop` | POST | 停止微信轮询 |
| `/wechat/sessions` | GET | 微信会话列表 |
| `/wechat/sessions/{id}` | GET | 微信会话消息 |
| `/settings/workbuddy/sync-token` | POST | 校验并同步 WorkBuddy Token，拉起/重启 shim 并做端到端健康检查（管理员） |
| `/agents/status` | GET | 检测内置 Agent 与 Claude / Codex / Hermes CLI 版本 |
| `/agents/install` | POST | 通过 npm 安装 Claude / Codex CLI |
| `/agents/update` | POST | 通过 npm 更新 Claude / Codex CLI |
| `/agents/install/progress` | GET | 轮询 Claude / Codex CLI 安装/更新进度（`?agent=codex`） |
| `/update/check` / `/update/status` | GET | 检查或读取应用更新状态 |
| `/update/install` | POST | 下载并安装应用更新 |
| `/plugins` | GET | 列出已加载插件 |
| `/plugin-state/{plugin_id}` | GET | 读取插件的持久化设置 |
| `/plugin-state/{plugin_id}` | POST | 保存插件的持久化设置 |
| `/cron` | GET/POST | 列出所有定时任务 / 创建 |
| `/cron/{task_id}` | PUT/DELETE | 更新 / 删除定时任务 |
| `/cron/parse` | POST | 解析 cron 表达式 |
| `/cron/{task_id}/run` | POST | 手动立即执行定时任务 |
| `/projects/{project_id}/cron` | GET | 列出某项目的定时任务 |
| `/skills/pending` | GET | 列出待审批技能候选 |
| `/skills/pending/approve` | POST | 批准候选技能生效（body 含 `name`） |
| `/skills/pending/reject` | POST | 拒绝候选技能（body 含 `name`） |
| `/health` | GET | 健康检查 |

除登录、退出、Token 登录和健康检查外，其它 API 都需要登录。

**文件工作台与 WebSocket**（完整路由以 `/docs` 为准）

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/files/browse` | GET | 浏览工作区目录 |
| `/files/read` | GET | 读取工作区文件 |
| `/files/write` | POST | 写入工作区文件 |
| `/files/changes` | GET | 列出当前改动 |
| `/files/diff` | GET | 查看文件 diff |
| `/files/stash` | POST | 暂存当前改动 |
| `/files/stash-list` | GET | 列出 stash |
| `/files/stash-pop` | POST | 恢复 stash |
| `/files/unpushed-count` | GET | 未推送提交数量 |
| `/files/commits` | GET | 提交历史，含 `unpushed_count` 与落后远端的 `behind_count` |
| `/files/commit-diff` | GET | 某次提交的 diff |
| `/files/commit-files` | GET | 某次提交涉及的文件 |
| `/files/track` | POST | 跟踪文件 |
| `/files/untrack` | POST | 取消跟踪文件 |
| `/files/generate-commit-message` | POST | 生成提交信息（使用当前用户选择的模型与思考档位，失败降级规则文案） |
| `/files/commit` | POST | 提交改动 |
| `/files/commit-and-push` | POST | 提交并推送 |
| `/files/push` | POST | 推送到远程 |
| `/files/pull` | POST | 拉取远程 |
| `/ws/terminal` | WS | 交互式终端 |
| `/ws/tool-progress` | WS | 工具进度推送（遗留端点，前端现用 `/tool-progress-json` 轮询） |
| `/api/browser/live` | GET | 浏览器实时视图 |
| `/api/browser/takeover-url` | GET | 浏览器接管地址 |
| `/sessions/{id}/inject` | POST | 注入干预内容 |

---


<a href="#目录">⬆ 返回目录</a>

