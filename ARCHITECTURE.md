# Moss Agent 架构说明

> 对应代码：`016f72e`（2026-11-15 快照）
>
> 本文是**活文档**，描述结构与控制流，随架构变更更新。
>
> 功能用法、环境变量、能力清单见 [README.md](./README.md) / [README.en.md](./README.en.md)；
> 完整 API 以运行时的 `/docs` 为准；历史设计决策保留在 `DESIGN.md` 与 `docs/`。

## 0. 阅读约定

- 本文只写「谁依赖谁、数据怎么流、边界在哪」，不重复功能清单与使用步骤。
- 文中数量为快照值，**附录 A 给出可复跑的统计命令**；新增端点/工具不要求逐条补进本文，避免再次退化成静态清单。
- 旧版本（2026-05-24 的 v1.0.0 快照）描述的是单文件 `main.py`、个位数量级的工具集与 JSON 会话文件，这三点均已失效。

---

## 1. 系统总览

```mermaid
flowchart TB
    subgraph U["用户层"]
        U1["桌面 UI（Electron 壳内浏览器）"]
        U2["HTTP / SSE 客户端"]
        U3["微信 iLink Bot"]
    end
    subgraph A["接入层 · agent_core/main.py"]
        A1["FastAPI + Uvicorn"]
        A2["CORS / 登录中间件 / 静态 no-cache"]
        A3["17 组 APIRouter · 129 端点"]
    end
    subgraph C["Agent 执行层"]
        C1["DesktopAgent（Mixin 组合壳）"]
        C2["LangGraph ReAct + MemorySaver"]
        C3["astream_events → SSE 事件流"]
        C4["后台 driver + _StreamHub + stream_log"]
    end
    subgraph T["工具与技能层"]
        T1["tools/ 静态 67 工具"]
        T2["插件 / MCP 动态工具"]
        T3["skills/ 两级 Prompt 注入"]
        T4["Playwright / Shell / Git / 视觉模型"]
    end
    subgraph D["数据层 · 按用户隔离"]
        D1["~/.desktop_agent/users/<uid>/"]
        D2["sessions.sqlite3 / usage.sqlite3 / memory / streams"]
        D3["~/agent_workspace/<uid>/ 工作区产物"]
    end
    subgraph E["外部服务"]
        E1["LLM Provider（主 / 审核 / 视觉）"]
        E2["Jev 判别式 / Tavily / 数据库 / CDP"]
    end
    U --> A1
    A1 --> A2 --> A3
    A3 --> C1 --> C2 --> C3 --> C4
    C4 -. "SSE / 回放" .-> U
    C2 --> T1 & T2 & T3
    T1 --> T4
    T4 --> D3
    C1 --> E1
    T4 --> E2
    A3 --> D1
    C1 --> D1
    D1 --> D2
```

| 层 | 主要模块 | 职责 |
|---|---|---|
| 用户层 | `desktop/`、`electron/`、`wechat_bot.py` | 无构建静态 UI、原生壳、微信长轮询入口 |
| 接入层 | `main.py`、`api/`、`api/deps.py` | 应用装配、鉴权、路由分发、静态资源 |
| 执行层 | `agent.py` + `agent_init/run/chat/helpers.py`、`app_state.py` | 图装配、流式执行、上下文与韧性、事件落盘 |
| 工具与技能层 | `tools/`、`subagents.py`、`plugin_loader.py`、`skills/` | 工具注册、动态扩展、按需注入指令 |
| 数据层 | `session_store.py`、`user_manager.py`、`memory/`、`monitoring/`、`stream_log.py` | 按用户分库的 SQLite、日志、事件流 |
| 外部服务 | `config.py` providers、`jev_tools.py`、`mcp_tools.py` | LLM 与外部判别/检索/数据库服务 |

---

## 2. 代码结构

只列到关键目录/文件；括号内为职责，不标文件大小（会随提交失效）。

```
desktop-agent/
├── agent_core/                      # Python 后端（运行时以 agent_core/ 为 sys.path 根）
│   ├── main.py                      # 唯一 composition root：装配、生命周期、路由注册、启动
│   ├── app_state.py                 # main → app_state ← routes 单向依赖的共享状态与回调
│   ├── agent.py                     # DesktopAgent = Init + Run + Chat 三个 Mixin（15 行）
│   ├── agent_init.py                # LLM/provider 解析、create_react_agent 装配、两个 hook
│   ├── agent_run.py                 # astream_events 消费、SSE 产出、压缩、反思、done 收尾
│   ├── agent_chat.py                # 同步/流式对话、审核模型反思、Case→Skill、用量记录
│   ├── agent_helpers.py             # 图片与上下文处理、todo 守卫 hook、RetryableLLM
│   ├── tool_result.py               # 工具结果状态分类（ok / empty / error / timeout）
│   ├── config.py                    # AgentConfig、config.json、env_map、provider 体系
│   ├── session_store.py             # SQLite 会话/项目/定时任务/消息
│   ├── user_manager.py              # 用户目录与命名空间（WORKSPACE_BASE / USERS_DIR）
│   ├── stream_log.py / inbox.py     # SSE 事件落盘、step/turn 干预双桶队列
│   ├── api/                         # auth.py + deps.py + routes/（17 组 router）
│   ├── tools/                       # 20 个模块：14 个导出静态 TOOLS，其余为共享 helper
│   ├── services/                    # workspace / git / agent_service（目录与用户上下文注入）
│   ├── skills/                      # SKILL.md 解析与注册代码（内容在仓库根 skills/）
│   ├── memory/ monitoring/          # KV 记忆 + FTS5、用量 SQLite、工具诊断
│   ├── plugins/ subagents.py        # 插件加载、并行子代理
│   ├── cron_service.py              # 中文自然语言 → 5 段 cron，30s 调度循环
│   ├── wechat_bot.py 等             # iLink Bot、命令、加解密
│   ├── context_manager.py           # 压缩阈值与 per-model 策略
│   ├── logger.py / guardian_daemon.py / evolution/
│   └── samples/                     # 内置 daily-report 技能
├── skills/                          # 技能内容（19 个 SKILL.md 子目录）
├── desktop/                         # 纯静态前端，无构建链
│   ├── index.html                   # DOM 骨架 + 33 个按序加载的全局脚本（28 业务 + 5 vendored 库）
│   ├── styles/                      # base / modals / workbench / responsive
│   ├── js/core/                     # state / chat-tabs / util / i18n / plugin-ui
│   ├── js/features/                 # 20 个业务模块（streaming / sessions / workbench* 等）
│   ├── js/main.js                   # 启动编排
│   └── libs/                        # vendored 第三方库（marked / katex / hljs / xterm）
├── electron/                        # electron-builder 壳，spawn Python 后端
├── packaging/                       # PyInstaller spec、Windows/macOS 构建、systemd 单元
├── deploy/ Dockerfile docker-compose.yml
├── start.sh start.cmd               # 源码启动
├── requirements*.txt / requirements.lock
└── tests/                           # pytest + 少量 JS 自检脚本
```

**入口约束**：后端在 `agent_core/` 目录下以 `main.py` 启动，因此代码内使用顶层模块名（如 `from tools.file_tools import ...`），不是 `agent_core.tools...`。测试也要用同样的导入路径，否则会拿到两份模块实例。

---

## 3. 后端装配

### 3.1 Composition root 与生命周期

`main.py` 是全仓唯一 `FastAPI()` 实例化处，也是唯一把各层拼起来的地方：

- `lifespan`（`main.py:130-207`）：日志初始化 → 默认用户 → guardian 启动自愈（检查 `.boot_ok`、隔离坏技能）→ 更新检查 → 后台加载 MCP 工具 → 清理 `running.json` → 启动 5 分钟 hub 回收循环与 30 秒 cron 调度器；关停时 cancel 后台任务。
- 路由注册（`main.py:576-582`）：17 个 router 放在一个保序 tuple 里循环 `include_router`，仅 `admin_evolution` 带 `prefix`。
- `app_state.py`：定义 `main → app_state ← routes` 的单向依赖，承载 `get_app_base_dir()`（源码模式 = 仓库根，冻结模式 = `sys._MEIPASS`）、`get_init_agent()` 等回调，避免 `from main import agent` 的循环引用。
- 静态资源：`app.mount("/static", StaticFiles(directory=<base>/desktop))`；`GET /` 每次从磁盘读 `index.html`，因此 HTML 改动可热更新；`/static/*` 统一返回 `Cache-Control: no-cache`。

### 3.2 中间件与鉴权

注册顺序为 CORS → 登录中间件 → 静态挂载 → 静态 no-cache 中间件；**Starlette 是后注册先执行**，实际请求链为 `no-cache → require_login → CORS → 路由`。没有全局异常处理器，异常由各路由的 `HTTPException` 与 lifespan 内的 `try/except` 消化。

| 项 | 实现 |
|---|---|
| 会话 | cookie `desktop_agent_session`，值 `username:expires_at:HMAC-SHA256`，有效期 7 天（`api/deps.py:98-120`） |
| 白名单 | `/login`、`/auth/login`、`/auth/logout`、`/auth/token-login`、`/health`、`/favicon*`、`/user-images/download`；`/docs` 未登录会 302 到登录页 |
| 用户来源 | `auth.json` + `AGENT_USERS` 环境变量（优先级最高），缺省 `admin/admin123` |
| 管理员 | `_require_admin` / `admin_required` 依赖，用于设置、用户管理、插件前端注入等 |

**user_id 传递有四种口径并存**（尚未统一成依赖注入）：`request.state.user_id`（files/projects/cron）、`_get_current_user(request)`（多数路由）、`_resolve_user(request)`（agent 路由，同时把工作区注入各工具）、WS 内自行解析 token。工具侧靠 `ContextVar` 隔离工作区与用户（`file_tools`、`shell_tools`、`git_tools`、`browser_tools`、`ocr_tools`、`memory`、`logger` 各自定义），但 `DesktopAgent` 是全局单例且其 `self._user_id` **不隔离**——`agent_service.py:291-293` 已记录该边界并用显式传 uid 规避。

### 3.3 路由分组（17 组 / 129 端点）

| Router | 端点数 | 主要职责 |
|---|---|---|
| `files.py` | 19 | 浏览/读写、变更与 diff、提交推送、stash、commit message 生成 |
| `system.py` | 17 | 首页、设置与热更新、插件、用户管理、重启 |
| `monitoring.py` | 16 | 用量、健康检查、工具进度 SSE/WS、授权、审计 |
| `db.py` | 11 | 数据库连接、查询、schema、权限 |
| `sessions.py` | 10 | 会话 CRUD、消息、工作区、轻量回放 |
| `agent.py` | 8 | `/run`、`/run/stream`、活跃流回放、inject、feedback、ask、cancel |
| `cron.py` / `projects.py` / `skills.py` / `wechat.py` | 7 / 7 / 7 / 7 | 定时任务、项目、技能审批、微信 |
| `admin_evolution.py` | 5 | 进化审计（prefix `/admin/evolution`） |
| `auth.py` | 5 | 登录/登出/改密/token 登录 |
| `artifacts.py` | 4 | 制品与截图下载/预览 |
| `browser.py` / `update.py` | 2 / 2 | 浏览器实时视图与接管、更新检查与安装 |
| `mcp.py` / `terminal.py` | 1 / 1 | MCP 状态、`WS /ws/terminal` |

按方法：67 GET / 44 POST / 8 PUT / 8 DELETE / 2 WebSocket（统计命令见附录 A）。

### 3.4 端口契约

| 场景 | Host | Port | 来源 |
|---|---|---|---|
| 源码默认 | `0.0.0.0` | 8899 | `main.py:592-593` |
| `start.sh` / `start.cmd` | `127.0.0.1`（`--public` 改 `0.0.0.0`） | 8899 | 启动脚本 |
| Docker | `0.0.0.0` | 8080 | `Dockerfile` / compose |
| Electron | `127.0.0.1` | `0`（随机端口） | `electron/main.js` 读 stdout 的 `AGENT_LISTEN_URL=` |

`main.py` 用自定义 `uvicorn.Server` 启动（非 `uvicorn.run`），`port=0` 时打印 `AGENT_LISTEN_URL=...` 供壳进程解析；关停时先 `close_all_connections(timeout=10)` 再 `shutdown()`。

---

## 4. Agent 执行链

### 4.1 Mixin 组合与图装配

`agent.py` 只有 15 行，把四个文件组合成 `DesktopAgent`：

| 文件 | 职责 |
|---|---|
| `agent_init.py` | `_build_llm` / `_build_review_llm`、`set_tools()`、`_create_graph()`、系统提示组装 |
| `agent_run.py` | `stream_run()` 主循环、上下文压缩、反思、SSE 事件、done 收尾 |
| `agent_chat.py` | 同步/流式对话、审核反思、经验蒸馏、用量记录 |
| `agent_helpers.py` | 图片与 checkpoint 处理、todo 守卫 hook、干预 hook、`RetryableLLM` |

`_create_graph()`（`agent_init.py:183-218`）装配：

```text
create_react_agent(
  RetryableLLM(ChatOpenAI / ChatAnthropic),   # 内层重试、超时、429、溢出压缩
  tools,                                     # 由 main.py 收集后 set_tools() 注入
  prompt = 系统提示 + 技能精简目录 + 经验 Case,
  checkpointer = MemorySaver(),              # 进程内 checkpoint，重启即失
  pre_model_hook  = _make_inbox_pre_hook,    # 实时干预：在 LLM 边界 claim step 桶
  post_model_hook = _make_todo_guard_post_hook  # 任务清单收尾守卫（可关）
)
```

provider 由 `active_provider` 指向 `providers[pid]`（`model/api_key/base_url/models/vision_models`）；审核模型由 `review_provider_id + review_model` 指定，未配置时反思回退主模型；视觉能力按 `vision_models` 与关键词判定。**内置厂商列表为空**（`DEFAULT_PROVIDERS = {}`），所有 provider 都是用户自定义。

### 4.2 流式执行与 SSE

```mermaid
sequenceDiagram
    participant FE as 前端 fetch 流
    participant API as POST /run/stream
    participant Hub as _StreamHub / stream_log
    participant Drv as 后台 driver task
    participant G as LangGraph 图
    FE->>API: 建立 SSE 连接
    API->>Hub: 创建 hub(message_id) + 落盘
    API->>Drv: asyncio.create_task(_drive_agent_stream)
    Drv->>G: astream_events(v2) + 2s 心跳
    G-->>Drv: on_chat_model_start/stream/end、on_tool_start/end
    Drv-->>Hub: publish 事件并写 jsonl
    Hub-->>FE: data: {JSON}\n\n
    Drv-->>Hub: done（唯一一次）+ [DONE]
    Note over FE,Drv: 断开连接不取消 driver，刷新后由 /stream/active 回放续看
```

- 只消费 5 类 LangGraph 事件，转换成 20+ 种 SSE `type`；`_stream_done_wrapper` 保证 `done` 与 `[DONE]` 各只发一次。
- 线程 key 为 `"{uid}:{session_id}"`，checkpoint 在内存中；异常/取消分支会合成 `tool_result` 与 `error`，避免前端悬挂。
- **SSE 与 HTTP 连接解耦**：driver 是独立 task，`/sessions/{id}/stream/active` 提供已落盘事件回放，`/cancel` 用 `task.cancel()` 真正终止，`/stream/active` 还用于断线接管。

### 4.3 韧性、上下文与控制面

| 机制 | 实现要点 |
|---|---|
| 三层超时 | `RetryableLLM` 内层空闲重试（默认 60s×3）、外层空闲看门狗、单次硬墙钟 600s；`OpBusy` 豁免长工具 |
| 限流/溢出 | 429 固定等待后重发；context overflow 先压缩再重发；**都不重跑已执行的工具** |
| 上下文压缩 | 三处触发：轮首、每次 LLM 调用前（`graph_steps>=2`）、工具执行前；阈值 + 50 条硬上限；`_split_inflight_tail` 保护在飞工具、补齐 tool_call↔ToolMessage 配对 |
| 图片 | 送模型前 >300KB 或超 1280px 才压缩；checkpoint **全量扫描**历史消息，按实际 provider/model 视觉能力决定保留或剥离；非视觉模型走统一视觉模型描述（OCR 已移除 tesseract） |
| 实时干预 | `/inject` 写 step/turn 双桶 → `pre_model_hook` 在 LLM 边界 claim；step 模式无活跃 run 直接返回 `no_active_run` |
| Todo 守卫 | `post_model_hook` 在模型准备收尾但仍有 pending/in_progress 时注入一次提醒并 `Command(goto="agent")`；紧邻 `__CONFIRM_NEEDED__` / `__PERMISSION_NEEDED__` 时放行；最终 `unfinished_notice()` 如实追加提示 |
| 反思与蒸馏 | 每 12 步用审核模型（5s 超时）快速纠偏；任务结束反思生成带工具证据的经验，可蒸馏成候选 Skill |
| 工具结果状态 | `tool_result.classify()` 只看开头 24 字符的显式前缀，四类 `ok/empty/error/timeout`；`⏱` 转后台归 `ok`，正文不参与判定 |
| 并行 | 同一批 tool_call 共享 parent `run_id`，压缩只做一次（`_compacted_batches`）；每个 `run_shell` 独立输出队列 |

> `enable_todo_guard` 是 `AgentConfig` 的 dataclass 默认值，**不在 `config.save()`、`env_map` 或设置页里**，只能改代码/实例属性。

---

## 5. 工具与技能

### 5.1 工具系统

`main.py:341-393` 收集 14 个模块的静态 `TOOLS`（AST 实测 65 个）+ `subagents.TOOLS`（2 个）= **67 个基准工具**，再叠加插件工具与 MCP 动态 `StructuredTool`（后台加载）。因此「67 + N 插件 + M MCP」是唯一可靠口径。

| 类别 | 模块 | 代表性工具 |
|---|---|---|
| 文件 / 代码 / Shell | `file_tools` `code_tools` `shell_tools` | `read_file` `write_file` `edit_file` `run_python` `run_shell` + 4 个异步任务工具 |
| 浏览器 | `browser_tools` | 22 个：导航、DOM 抽取、等待稳定、表单、验证码、截图、接管 |
| Git / 搜索 / 数据库 | `git_tools` `web_tools` `database_tool` | 白名单 git 子命令、`web_search` `web_fetch`、db schema/query |
| 会话 / 记忆 / 清单 | `session_tools` `memory_tools` `todo_tools` `context_tools` `ask_user_tools` | 历史检索、KV 记忆、`manage_todo`、`compress_context`、`ask_user` |
| 系统 / 视觉 | `system_tools` `ocr_tools` | `get_system_info`、`ocr_image`（统一走视觉模型） |

**共享 helper 不是工具**：`jev_tools.py`（外部判别式服务，含 4xx 熔断）、`resource_limits.py`（ulimit/prologue/preexec 三种模式）、`async_tasks.py`（进程组终止）、`vision_router.py`（图片压缩与视觉模型路由）、`mcp_tools.py` 的静态 `TOOLS` 为空。

### 5.2 执行边界

- **资源限制**：默认内存 4GB / CPU 600s / 文件 512MB / NOFILE 1024 / NPROC 2048；默认在 exec 之后注入（`ulimit` 前缀 + Python prologue），避开多线程 fork 的 `preexec_fn` 死锁；`from __future__` 导入受保护，ulimit 用 `;` 分隔避免短路命令。
- **进程组**：`start_new_session=True` + `killpg(SIGTERM → SIGKILL)`，取消后台任务按整组终止。
- **Shell**：硬黑名单（如 `rm -rf /`、`dd if=`、`sudo`）直接拒绝；高危名单（`rm -rf`、`git reset --hard`、force push 等）返回 `__CONFIRM_NEEDED__` 由前端确认，授权按用户隔离。
- **Git**：PATH 白名单 + 17 个允许子命令 + 逐子命令参数白名单；LLM 工具**不开放** pull / reset / restore / force push，桌面端 `POST /files/pull` 是独立 HTTP 端点，两套边界不要混淆。
- **浏览器**：DOM 抽取上限 `MAX_NODES=400 / MAX_VISITS=3000 / MAX_TEXT=60`，密码字段输出 `[redacted]`；`networkidle` 10s 超时后自动走 DOM 静默兜底。

### 5.3 技能系统

代码在 `agent_core/skills/`（`loader.py` 解析 frontmatter + `## 描述/## 触发词`，`registry.py` 注册与热加载），内容在仓库根 `skills/`（19 个）+ `agent_core/samples/`（1 个），共 20 个。同名技能按目录顺序覆盖，也扫描 `~/.config/opencode/skills`。

**两级注入**：system prompt 只放精简目录（完整 SKILL.md 约 109KB，不能每轮全塞）；命中触发词或名称时才把完整指令追加到当轮用户消息末尾。技能蒸馏的候选写到 `skills/.generated/` / `pending/`，需审批；guardian 在启动自愈时可隔离坏技能。

---

## 6. 数据与配置

### 6.1 两个根目录

| 路径 | 内容 |
|---|---|
| `~/agent_workspace/` | **用户可见产物**：`WORKSPACE_BASE/<uid>/` 工作区、克隆的项目、`.agent_zip/`、`.agent_uploads/`、`.browser_screenshots/`。文件/Shell/Git/浏览器工具的工作目录 |
| `~/.desktop_agent/` | **系统私有状态**：`config.json`、`auth.json`、`users.json`、`users/<uid>/{sessions,usage,memory}`、`logs/`、`todos/`、`user_images/`、`wechat_<uid>/` |

`_workspace_for_user(uid)` 返回 `<WORKSPACE_BASE>/<uid>`；微信用户 uid 为 `wechat_<uid>`，与 Web 用户同样按目录隔离（历史上曾共享根目录，造成跨用户泄露）。

### 6.2 SQLite 分库（**不是 JSON**）

`session_store.py` 使用 `~/.desktop_agent/users/<uid>/sessions/sessions.sqlite3`，连接开启 `WAL`、`foreign_keys=ON`、`busy_timeout=5000`，每次连接幂等建表：

| 表 | 主要字段 |
|---|---|
| `sessions` | id, title, created_at, updated_at, workspace, project_id |
| `projects` | id, name, directory_path, created_at, updated_at |
| `cron_tasks` | id, project_id, name, cron, content, enabled, last_run_at, last_status |
| `messages` | id, session_id, role, content, timestamp, model（外键级联删除） |

消息 `content` 可为 JSON（text / images / steps / todo_list / usage）。命名空间 `admin` / `default` / `wechat_<uid>` 靠目录隔离，运行时 key `"{uid}:{session_id}"` 靠 key 隔离。

其它持久化：用量 `usage.sqlite3`、长期记忆 `<key>.json + <key>.md + FTS5 索引`、SSE 事件 `sessions/streams/<sid>/<mid>.jsonl`（保留 7 天）、日志按天分文件、进化审计 `evolution_audit.sqlite3`（**不按用户隔离**）、todo 与 inbox 落 `todos/` 与临时目录。checkpoint 是 `MemorySaver` 内存态，重启即失——**持久真相源是 SQLite + config.json**。

### 6.3 配置

唯一配置文件是 `~/.desktop_agent/config.json`（**没有 config.yaml**）。优先级：`AgentConfig` 默认值 < 文件字段 < `env_map`（约 33 个环境变量，最高），随后做 provider 归一化、数值钳制与目录创建。

保存设置有三档热更新：

1. `POST /settings` → `config.save()` + 同步写 `os.environ` + `init_agent(force=True)` 全量重建；
2. `POST /settings/order` → 只替换 config 对象，不重启 bot；
3. `GET /` 与 `/static/*` → 每次读盘 + no-cache，HTML/JS/CSS 改动即生效（HTML 首次改动仍需重启一次后端以刷新内存中的字符串）。

`POST /system/restart` 通过 `os._exit(0)` 让外部监管（systemd / guardian / 启动脚本）拉起进程。

---

## 7. 前端架构

### 7.1 无构建链

`desktop/` 是纯静态层：无 webpack/vite、无 `type="module"`、无根 `package.json`、无 CDN。`index.html` 按依赖顺序加载 33 个全局脚本（28 个业务脚本 + 5 个 vendored 库），第三方库（marked / KaTeX / highlight.js / xterm + FitAddon）全部 vendored 在 `desktop/libs/`。模块间靠 `state.js` 全局变量与 `window.Workbench` / `window.ChatTabs` / `window.PluginUI` 等命名空间协作。评估过迁移 ES modules：28 个脚本靠全局作用域与 `index.html` 内联 `onclick` 协作、且无构建链，全量改造风险大于收益；由 `tests/test_architecture_guards.py` 校验脚本清单、去重与加载顺序。

| 层 | 文件 |
|---|---|
| core（5） | `state.js`（零依赖共享状态）、`chat-tabs.js`、`util.js`（转义 / Markdown / XSS 过滤）、`i18n.js`、`plugin-ui.js` |
| features（22） | `streaming.js`（2976 行，SSE 主循环）、`sessions.js`、`workspace.js`、`settings.js`、`messaging.js`、`permissions.js`、`file-preview.js`、`browser-live.js`、`workbench*.js` 等 |
| 启动 | `main.js`：`applyI18n()` → 注册事件 → `ChatTabs.restore()` → 加载会话 |

### 7.2 状态与多页签

- `state.js` 的 `sessionRuntimes` Map（`key = sessionId_source`）保存每个会话的 `status / controller / events / live / 计时`，`events` 用于切回时重建画面。
- `chat-tabs.js` 的核心技巧：**当前激活页签的容器始终携带 `id="messages"`**，切换时迁移 id + 显隐，因此其它模块里所有 `getElementById('messages')` 自动落到激活会话；后台会话只累积事件、不渲染。
- 前端持久化只有 4 个 localStorage 键：`desktop-agent-language`、`desktop_chat_tabs_v1`、`desktop_focus_mode`、`moss.workbench.v1`。会话数据本身全在服务端。

### 7.3 SSE 协议

`POST /run/stream` 用 **fetch + ReadableStream**（不是 `EventSource`），每行 `data: {JSON}\n\n`，结束标记 `data: [DONE]`。启用事件类型统一登记在 `agent_core/sse_schema.py` 的 `EVENT_TYPES`，所有后端帧经 `sse()` 校验并序列化（`tests/test_architecture_guards.py` 校验与前端 `case` 同步）。前端 `handleStreamEvent()` 处理 25 个 `case` + `plugin_event` default 分支：

| 类别 | type |
|---|---|
| 模型输出 | `token` `token_delta`（回放批量） `reasoning` `thought` `thought_delta` `llm_thinking` `llm_response` `narration` |
| 工具 | `tool_start` `tool_output` `tool_result` `progress` |
| 流程 | `todo` `context_compacted` `reflection` `llm_retry` `model_switch` `ping` |
| 控制 | `ask_user_modal` `inbox_next_turn` `user_message_injected` `error` `done` |
| 子代理 / 插件 | `subagent_start` `subagent_end` `plugin_event` |

`status` / `error_kind` / `error_msg` / `step` / `summary` / `duration_ms` / `usage` 是**事件字段**，不是事件类型。`tool_result` 的 `status` 来自 `tool_result.classify()`；步骤卡片文案由 `toolSummary(tool, args)` 生成「标签 + 目标」。

**断线不是重连，而是接管**：连接中断且未收到 `done`/`error` 时，前端调用 `recoverInterruptedStream()` → `GET /sessions/{id}/stream/active` 取已落盘事件 → `_replayEvents()` 重建 → 每 2s 轮询增量；配合 2s `ping` 心跳、15s 僵死判定与 `visibilitychange` / `online` 触发。子代理日志另走 `EventSource /subagent-progress/{id}`。

> `/ws/tool-progress` 是后端遗留端点，**前端零调用**；`run_python` 实时输出改由 `GET /tool-progress-json` 每 500ms HTTP 轮询（消除 WS 部署兼容问题）。

### 7.4 右侧工作台

`workbench.js` 在初始化时用 `appendChild` 把既有 `#file-preview-panel` 与 `#browser-float` 搬进 dock，**id 全部保留**，因此原有 diff、内联编辑、复制、3 秒浏览器轮询零改动。状态存 `moss.workbench.v1`（`open / width / tab / treeWidth / maximized`，默认 720 / 240）。

| Tab | 前端 | 后端 |
|---|---|---|
| 文件 | `workbench-files.js`：懒加载目录树、项目下拉、筛选、多文件标签（上限 12）、源码/预览、@引用 | `/projects`、`/files/browse`、`/files/read`、`/files/write` |
| 更改 | `WorkbenchChanges`：列表 + diff，复用 `renderDiffHtml()` | `/files/changes`、`/files/diff` |
| 终端 | `workbench-terminal.js`：xterm + FitAddon，唯一 `new WebSocket` | `WS /ws/terminal` |
| 浏览器 | `browser-live.js` 轮询 + 接管 | `/api/browser/live`、`/api/browser/takeover-url` |

终端协议：前端 `{"type":"input","data":...}` / `{"type":"resize","cols":N,"rows":N}`，后端 `ready`（含 cwd/shell）/ `output` / `exit` / `error`。Unix 用 `pty.fork()`（全屏 TUI 可用），Windows 降级为管道 shell（无 TTY）。cwd 与 `/files/*` 共用 `_workspace_for_user` / 项目 `directory_path` 解析；xterm 的 UMD 全局名是 `Terminal`，FitAddon 是命名空间对象（`FitAddon.FitAddon`）。

---

## 8. 部署与打包

| 形态 | 启动方式 | 端口 | 备注 |
|---|---|---|---|
| 源码 | `start.sh` / `start.cmd`：探测/创建 venv → 装依赖 → `cd agent_core && python main.py` | 8899 | `start.sh` 支持 `-d/--stop/--restart/--status`，含健康失败自动回滚 |
| Docker | `python agent_core/main.py`（`python:3.12-slim-bookworm`，内置 Node 22 供 Playwright） | 8080 | compose 挂 `agent_workspace` 与 `agent_data` 两个卷 |
| 服务器 | systemd：`desktop-agent.service` + `desktop-agent-guardian.service`（`deploy/obscura.service` 为独立 CDP 服务） | 自定义 | `EnvironmentFile=/etc/default/desktop-agent` |
| 桌面端 | Electron 壳 spawn PyInstaller 后端 | 随机（`AGENT_PORT=0`） | 壳读 `AGENT_LISTEN_URL=` 后加载 UI；退出时 SIGTERM 后端 |

**两级打包**：`packaging/windows/DesktopAgent.spec`（PyInstaller one-folder，Windows/macOS 共用）产出 `dist/windows/DesktopAgent-Windows/` 或 `dist/macos/DesktopAgent-macOS/`；`electron/package.json` 的 `extraResources` 把它塞进 `resources/agent`，再由 electron-builder 打成 NSIS 安装包（Win）或 arm64 dmg（mac），产物在 `dist/electron/`。spec 用 `collect_submodules` 收 14 个包，**必须含 `websockets`**（uvicorn 运行时用 importlib 动态加载 WS 后端，静态分析扫不到）。

依赖分层：`requirements.txt` 声明主版本区间（`langgraph<2.0` 是硬约束，因 `create_react_agent` 在 V2 移除）、`requirements.lock` 是 macOS/arm64 精确快照（Linux/Docker 用 txt）、`requirements-build.txt` 供 PyInstaller、`requirements-dev.txt` 仅测试。运行时 Python 3.10+（Docker 3.12）。

---

## 9. 安全边界

| 边界 | 实现 |
|---|---|
| 文件访问 | `/files/read`、`/files/write`、`/files/browse` 统一 `target.resolve().relative_to(base.resolve())` 包含检查，越界 403；替代旧的系统目录前缀黑名单（修复 macOS `/etc → /private/etc` 与符号链接逃逸）。叠加可浏览扩展名白名单、2MB 读 / 1MB 可编辑上限、tmp+rename 原子写 |
| 登录 | HMAC 签名 cookie + 白名单；管理员操作单独校验 |
| WebSocket | **HTTP 中间件不覆盖 WS**；`/ws/terminal` 显式 `_verify_session`（失败 `close(4401)`）、并发上限 8（超限 `1013`）、断开时 killpg + waitpid 回收进程组 |
| 预览 | HTML/SVG 走 Blob URL + `sandbox="allow-scripts"`，**不给 `allow-same-origin`**；Markdown 渲染过滤 `<script>` / `on*=` / `javascript:` |
| 子进程 | rlimit（exec 后注入）、进程组终止、Shell 两级命令名单、git PATH/参数白名单 |
| 扩展 | 插件按 `enabled_plugins` 白名单加载；MCP 工具按 schema 动态构造；技能审批后才进入 `skills/` |

---

## 10. 已知不对称与技术债

这些是**当前事实**，不要误读为设计意图；改动相关代码前先看一眼：

1. `/ws/tool-progress` 直接 `accept()`，无 cookie 校验、无并发限制，且前端已不调用；`/ws/terminal` 则显式鉴权。
2. `DesktopAgent` 全局单例的 `self._user_id` 会被并发 `set_user()` 覆盖，工具侧靠 `ContextVar` 隔离，跨层调用需显式传 uid。
3. `inbox.py` 的 `configure()` 全仓无调用，干预队列实际落在 `/tmp/agent_inbox_<key>.json`，重启即失。
4. 三套启动契约的 host/port 不一致（源码 8899 / Docker 8080 / Electron 随机端口）；`start.sh` 还硬编码了一个本机 Python 绝对路径候选。
5. `enable_todo_guard` 未接入设置页与环境变量，只能改代码；`config.json` 是唯一配置文件，历史文档里的 `config.yaml` 并不存在。
6. `evolution_audit.sqlite3` 是全局库，未按用户隔离；checkpoint 为内存态，重启丢失。
7. ~~`desktop/js/core/util.js:2` 注释仍写「CDN 注入」~~ 已修正为 vendored。
8. ~~用户 user_id 传递有四种口径~~ 已收敛：HTTP 路由统一走 `api/deps.get_user_id(request)`（优先读中间件写入的 `request.state.user_id`，否则回退 cookie）；WebSocket / token 登录统一走 `_user_from_token(token)`。`tests/test_architecture_guards.py` 禁止路由层自行解析。

---

## 附录 A：统计口径（可复跑）

```bash
# 端点总数（必须行首锚定，排除 skills.py 注释里的伪装饰器）
grep -rE '^[[:space:]]*@(router|app)\.(get|post|put|delete|patch|websocket)\(' . \
  --include='*.py' --exclude-dir='.venv' --exclude-dir='__pycache__' \
  --exclude-dir='.git' --exclude-dir='tests' | wc -l

# 静态工具数：AST 解析 tools/*.py 顶层 TOOLS 列表元素 + subagents.TOOLS
# 技能数
find skills -maxdepth 1 -type d | wc -l          # 含根目录本身
find skills -name SKILL.md | wc -l

# 关键模块行数
wc -l agent_core/agent.py agent_core/agent_init.py agent_core/agent_run.py \
      agent_core/agent_chat.py agent_core/agent_helpers.py

# 全量回归
.venv/bin/python -m pytest -q
```

| 指标 | 快照值（2026-11-15 / `016f72e`） |
|---|---|
| 生产端点 | 129（67 GET / 44 POST / 8 PUT / 8 DELETE / 2 WS），17 组 router |
| 基准工具 | 67（65 静态 + 2 子代理），另有插件与 MCP 动态工具 |
| 技能 | 仓库根 `skills/` 19 个 + `agent_core/samples/` 1 个 |
| SSE 事件 | 26 个类型（前端 25 个 case + `plugin_event`，见 `sse_schema.py`） |
| 前端脚本 | 33 个全局脚本（28 业务 + 5 vendored），4 个 localStorage 键 |
| 测试 | 720 passed, 4 deselected |

---

> 维护约定：新增端点/工具时**不必**逐条补进本文，请保持分层与边界描述准确；完整清单交给 `/docs` 与附录 A 的命令。
