"""桌面 AI 智能体 —— FastAPI 服务器入口

Slim entry point: app 创建、middleware、startup/shutdown、agent 全局实例。
所有路由已拆分到 api/routes/ 各模块，使用 app.include_router() 注册。
全局状态（agent / wechat_bots / UI 路径 / 配置）统一收进 app_state 注册表，
路由与 services 只消费 app_state，不再反向 import 本模块（见 app_state.py）。
"""
import sys

# ── 双实例防御：入口处对齐 sys.modules["main"] ─────────────────────────
# 历史代码/测试仍可能 `import main`（如 tests/test_stream_save_no_drop.py），
# 若 sys.modules["main"] 不存在，Python 会把 main.py 作为独立 "main" 模块重新
# 执行一遍，产生第二个 app（日志可见 "✅ Agent 初始化完成" 打印两次）。
# 路由层已改为消费 app_state 不再 `from main import`，此 hack 仅作防御保留。
if __name__ == "__main__":
    sys.modules["main"] = sys.modules["__main__"]
elif "main" not in sys.modules:
    # 被以 agent_core.main 方式导入（测试 `from agent_core.main import app` 等）时，
    # 同样注册 "main" 别名指向自身，保证 `import main` 与 agent_core.main 一致。
    sys.modules["main"] = sys.modules[__name__]

import asyncio
import functools
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

# 确保能找到 agent_core 内的模块（扁平风格 import session_store / from services...
# 需要 agent_core 在 sys.path；包风格 from agent_core... 需要项目根在 sys.path）。
# 项目历史上两种风格混用，且存在 python main.py 与 python agent_core/main.py 两种
# 启动方式（sys.path[0] 分别是项目根 / agent_core）——只加一个目录会在另一种启动
# 方式下静默失败。曾因 python agent_core/main.py 启动时 from agent_core... 全部
# ModuleNotFoundError 被 try/except 吞掉，微信 Bot 工作区同步失效：agent 在全局
# 共享工作区 /root/agent_workspace 里找"今天的改动"，答非所问且误读其他用户目录。
_HERE_DIR = Path(__file__).resolve().parent       # .../agent_core
_PROJ_ROOT = _HERE_DIR.parent                     # 项目根（如 /opt/desktop-agent）
for _p in (str(_HERE_DIR), str(_PROJ_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_state  # 全局状态注册表（agent / wechat_bots / 路径），见模块 docstring

from logger import setup_logging, get_logger, set_log_context, clear_log_context

logger = get_logger(__name__)


def _apply_pending_update_at_boot():
    """若上次安装因文件被占用未能切换，在进程导入子模块之前完成目录切换。

    install_update 会把新文件构建到 ``agent_core/.pending``，并尽量原子切换。
    若切换时目录被占用（如 Windows 运行中的 exe），会保留 .pending 并由本次启动
    在加载模块前完成 ``live -> .old``、``.pending -> live`` 的切换，使新版本生效。
    """
    try:
        here = Path(__file__).resolve().parent
        pending = Path(str(here) + ".pending")
        if not pending.exists():
            return
        backup = Path(str(here) + ".old")
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        os.rename(here, backup)
        os.rename(pending, here)
        shutil.rmtree(backup, ignore_errors=True)
        logger.info("[更新] 启动时完成待生效更新切换，本次运行将使用新版本")
    except Exception:
        logger.exception("[更新] 启动切换待生效更新失败")


_apply_pending_update_at_boot()


# 系统守护层（纯标准库，不依赖业务模块）：启动自愈 + 进化产物隔离
import guardian


from config import AgentConfig
from agent import DesktopAgent
from tools import (
    file_tools, code_tools, system_tools, web_tools, memory_tools, session_tools,
    git_tools, database_tool, shell_tools, browser_tools, todo_tools,
    ocr_tools, context_tools, ask_user_tools,
)
import subagents
from monitoring.usage_tracker import get_tracker
from skills.registry import get_registry
from memory.local_memory import get_memory
import session_store
import user_manager
# 在导入 wechat_bot（会加载 httpx）之前静默其日志
import logging
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


# 打包环境下让 Playwright 使用包内的 Chromium 二进制
# （build 时已通过 DesktopAgent.spec 把 .playwright-browsers 打进包内 ms-playwright）
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    _meipass = Path(sys._MEIPASS)
    # ponytail: one-folder 模式下 datas 实际落在 _internal/ 子目录，
    # 这里同时尝试两种布局，避免 _MEIPASS 指向差异导致找不到浏览器。
    _browsers_candidates = [_meipass / "ms-playwright", _meipass / "_internal" / "ms-playwright"]
    _browsers_path = next((c for c in _browsers_candidates if c.is_dir()), _browsers_candidates[0])
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_browsers_path))


# ---------- 全局变量（agent / wechat_bots 等状态已收进 app_state，见 app_state.py） ----------


# ---------- 工具函数 ----------

def _app_base_dir() -> Path:
    """项目根（源码模式）或 PyInstaller 资源根（打包模式），委托 app_state 单源实现。"""
    return app_state.get_app_base_dir()


# ---------- FastAPI ----------

@asynccontextmanager
async def lifespan(app):
    setup_logging()
    _init_default_users()
    # 保存主事件循环引用，供 sync 线程调度 async 任务
    app_state.set_main_loop(asyncio.get_running_loop())
    # 启动时直接初始化 Agent，由系统守护层包住（启动自愈：
    # 失败则按 LIFO 回退最近进化产物到隔离区并重试，最终失败服务仍存活）
    try:
        guardian.self_heal_on_boot(
            functools.partial(init_agent, caller="boot"),
            generated_dir=_app_base_dir() / "skills" / ".generated",
            manifest_path=_app_base_dir() / "skills" / ".generated" / "manifest.json",
            quarantine_dir=_app_base_dir() / "skills" / ".quarantine",
            boot_ok_marker=_app_base_dir() / ".boot_ok",
        )
    except Exception:
        # 双保险：守护层自身若出意外，仍依赖请求期兜底（routes/agent.py 中的 init_agent 重试）
        logger.exception("Agent 启动自愈异常，将依赖首次请求重试兜底")

    # 后台检查更新（不阻塞启动）
    try:
        _check_update_on_startup()
    except Exception:
        logger.exception("启动时更新检查失败")

    # 后台确保 shim 网关存活（后端重启按 cgroup 杀掉 nohup 的 shim，见 workbuddy_sync）
    asyncio.create_task(ensure_shim_on_boot())
    # 后台加载 MCP 工具（不阻塞启动）
    try:
        config = app_state.get_agent_config()
        if config and config.mcp_servers:
            asyncio.create_task(_load_mcp_tools_background(config.mcp_servers))
            logger.info("[MCP] 已启动后台加载任务")
    except Exception:
        logger.exception("启动 MCP 后台加载任务失败")

    # 启动清理：上个进程遗留的 running.json 登记（跨进程的 run 必然已死）。
    # 不清的话会被 last_active_run 误判"还在跑"，前端无限轮询并卡在运行中。
    try:
        import stream_log as _stream_log
        _removed = _stream_log.clear_all_running_on_startup()
        if _removed:
            logger.info("[stream_log] 启动清理遗留 running.json: %d 个会话", _removed)
    except Exception:
        logger.exception("启动清理 running.json 失败")

    # 定期回收：已结束且无订阅者的 SSE hub（api.routes.agent 的 _live_hubs），防长跑内存增长。
    # ponytail: 每 5 分钟扫一次；_cleanup_finished_hubs 内部已做 300s 宽限判断，失败不影响服务。
    async def _hub_cleanup_loop():
        from api.routes.agent import _cleanup_finished_hubs
        while True:
            try:
                await asyncio.sleep(300)
                _cleanup_finished_hubs()
            except asyncio.CancelledError:
                break
            except Exception:
                pass
    _hub_cleanup_task = asyncio.create_task(_hub_cleanup_loop())

    # 定时常驻任务调度器（后台循环）
    scheduler_task = None
    try:
        from cron_service import run_scheduler_loop
        scheduler_task = asyncio.create_task(run_scheduler_loop(interval=30.0))
    except Exception:
        scheduler_task = None

    yield
    # 关闭前取消清理任务，避免关停时报 "Task was destroyed" 告警
    try:
        _hub_cleanup_task.cancel()
    except Exception:
        pass
    if scheduler_task:
        try:
            scheduler_task.cancel()
        except Exception:
            pass

app = FastAPI(
    title="Moss Agent",
    description="桌面 AI 智能体 API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- 认证 middleware ----------

from api.deps import AUTH_COOKIE_NAME, _auth_exempt_path, _get_current_user, _is_authenticated, _wants_html

@app.middleware("http")
async def require_login(request: Request, call_next):
    if _auth_exempt_path(request.url.path) or _is_authenticated(request):
        # ponytail: 把登录用户名挂到 request.state.user_id，供 files/projects 等
        # 接口按 uid 隔离工作目录与项目库。此前从未赋值，导致这些接口全部落到
        # "default" 共享目录，多用户互相看到对方文件/项目（串目录）。
        request.state.user_id = _get_current_user(request)
        return await call_next(request)
    if _wants_html(request):
        return Response(status_code=302, headers={"Location": "/login"})
    return Response(
        json.dumps({"detail": "未登录或登录已过期"}, ensure_ascii=False),
        status_code=401,
        media_type="application/json",
    )


# ---------- 静态文件 ----------

UI_DIR = _app_base_dir() / "desktop"
_html_content: Optional[str] = None
if UI_DIR.exists():
    ui_index = UI_DIR / "index.html"
    if ui_index.exists():
        # 给 index.html 的 <script src> 追加内容哈希版本号，根治长驻标签页跑旧 JS
        from agent_core.ui_versioning import versioned_html
        _html_content = versioned_html(ui_index.read_text(encoding="utf-8"), UI_DIR)
        logger.info("📁 桌面 UI: %s", UI_DIR / "index.html")
    # 挂载静态文件目录，使 index.html 中的 /static/libs/、/static/styles/、/static/js/ 可访问
    app.mount("/static", StaticFiles(directory=str(UI_DIR), html=True), name="static")
# 写入 app_state：routes/system.py 的 serve_ui 从这里读取，避免反向 import main
app_state.set_ui_dir(UI_DIR)
app_state.set_html_content(_html_content)

# 给静态文件添加 no-cache 头，避免浏览器缓存旧版本 JS/CSS
@app.middleware("http")
async def add_no_cache_static(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


# ---------- MCP 工具初始化 ----------

def _init_mcp_tools_sync(server_configs: list[dict]) -> list:
    """同步入口：直接调用同步封装的 MCP 工具创建函数。"""
    if not server_configs:
        return []
    from tools.mcp_tools import create_mcp_tools
    return create_mcp_tools(server_configs)


async def _load_mcp_tools_background(server_configs: list[dict]):
    """后台加载 MCP 工具，不阻塞 Agent 启动。"""
    if not server_configs:
        return
    try:
        # 给后台 loop 一点时间启动
        await asyncio.sleep(0.5)
        # 把同步阻塞调用移出事件循环线程，避免冻结 HTTP 服务
        loop = asyncio.get_running_loop()
        mcp_tools = await loop.run_in_executor(None, _init_mcp_tools_sync, server_configs)
        if not mcp_tools:
            return
        # 更新 agent 的工具列表，若 agent 未就绪则最多重试 3 次
        for attempt in range(3):
            agent_obj = app_state.get_agent()
            if agent_obj is not None:
                current_tools = list(app_state.get_base_tools())
                current_tools.extend(mcp_tools)
                agent_obj.set_tools(current_tools)
                logger.info("  MCP 工具: 已加载 %d 个", len(mcp_tools))
                return
            logger.warning("[MCP] agent 未就绪，等待重试 (%d/3)", attempt + 1)
            await asyncio.sleep(1)
        logger.error("[MCP] agent 始终未就绪，MCP 工具加载失败")
    except Exception:
        logger.exception("MCP 工具后台加载失败")


# ---------- Agent 生命周期 ----------

def init_agent(caller: str = "unknown", force: bool = False):
    """初始化 Agent（幂等）。

    - caller: 记录触发来源（如 /health 探测、/run 请求、system.save_settings），
      便于排查"为什么又初始化了一次"（2026-08-03 事故：运行时重复 init_agent
      无条件停止所有微信 bot，导致 fe65f591 任务被取消、最终回复丢失）。
    - force: 显式重启路径（保存设置/删 Provider）传 True，跳过幂等检查，
      走完整重建（含停止旧微信 Bot 再拉起）；其余隐式触发保持幂等。
    """
    existing = app_state.get_agent()
    if existing is not None and not force:
        logger.info("[init_agent] 跳过重复初始化（调用方=%s）：Agent 已存在，不停止微信 Bot", caller)
        return existing

    config = AgentConfig.load()
    # 保存配置到 app_state，供后台 MCP 加载等异步任务使用
    app_state.set_agent_config(config)
    
    # 初始化工作区
    file_tools.set_workspace(Path(config.workspace))
    git_tools.set_workspace(Path(config.workspace))
    shell_tools.set_workspace(Path(config.workspace))
    browser_tools.set_workspace(Path(config.workspace))
    web_tools.configure_search(
        tavily_search_enabled=config.tavily_search_enabled,
        tavily_api_key=config.tavily_api_key,
        tavily_search_url=config.tavily_search_url,
        anysearch_api_key=config.anysearch_api_key,
    )
    
    # 注册所有工具（MCP 工具延后到后台加载，避免阻塞启动）
    all_tools = []
    all_tools.extend(file_tools.TOOLS)
    all_tools.extend(code_tools.TOOLS)
    all_tools.extend(system_tools.TOOLS)
    all_tools.extend(web_tools.TOOLS)
    all_tools.extend(memory_tools.TOOLS)
    all_tools.extend(git_tools.TOOLS)
    all_tools.extend(subagents.TOOLS)
    all_tools.extend(database_tool.TOOLS)
    all_tools.extend(shell_tools.TOOLS)
    all_tools.extend(browser_tools.TOOLS)
    all_tools.extend(todo_tools.TOOLS)
    all_tools.extend(ocr_tools.TOOLS)
    all_tools.extend(session_tools.TOOLS)
    all_tools.extend(context_tools.TOOLS)
    all_tools.extend(ask_user_tools.TOOLS)

    # 插件机制：加载已启用插件并收集其贡献的工具（参考 deepseek-harness 插件思想）。
    # 单个插件加载失败会被隔离，绝不影响主流程启动。
    from plugin_loader import get_registry as get_plugin_registry
    from config import _split_path_list
    plugin_registry = get_plugin_registry(
        enabled_plugins=list(config.enabled_plugins or []),
        plugin_dirs=_split_path_list(config.plugin_dirs),
    )
    plugin_records = plugin_registry.load_all()
    plugin_tools = plugin_registry.collect_tools()
    if plugin_tools:
        all_tools.extend(plugin_tools)
    loaded_plugins = [r.id for r in plugin_records if r.status == "loaded"]
    failed_plugins = [(r.id, r.error) for r in plugin_records if r.status == "error"]
    if loaded_plugins:
        logger.info("  插件: 已加载 %d 个（%s），贡献工具 %d 个",
                    len(loaded_plugins), ", ".join(loaded_plugins), len(plugin_tools))
    for pid, err in failed_plugins:
        logger.warning("  插件: %s 加载失败（已隔离）: %s", pid, err)

    subagents.manager.configure(config, all_tools, review_llm=None)
    
    # 先加载 Skills，再构建 Agent graph
    app_base = _app_base_dir()
    skills_dirs = [
        Path(config.skills_dir),
        app_base / "skills",
        app_base / ".claude" / "skills",
        app_base / ".agents" / "skills",
    ]
    skills_count = get_registry().load_from(skills_dirs)

    # 初始化 Agent
    agent_obj = DesktopAgent(config)
    context_tools.bind_agent(agent_obj)
    agent_obj.set_tools(all_tools)
    app_state.set_agent(agent_obj)
    # 捕获基准工具集（不含 MCP），供会话级 MCP 重载时作为 set_tools 的基准
    app_state.set_base_tools(list(all_tools))
    
    logger.info("✅ Agent 初始化完成")
    logger.info("  模型: %s", config.model)
    logger.info("  工作区: %s", config.workspace)
    logger.info("  Skills 目录: %s", ", ".join(str(p) for p in skills_dirs))
    logger.info("  已加载技能: %d 个", skills_count)

    # 初始化微信 Bot（按用户懒加载 + 启动时主动拉起所有已登录用户的 Bot）
    old_bots = app_state.get_wechat_bots()
    if old_bots and app_state.get_main_loop():
        loop = app_state.get_main_loop()
        for uid, bot in list(old_bots.items()):
            if bot.is_running:
                try:
                    fut = asyncio.run_coroutine_threadsafe(bot.stop(), loop)
                    fut.result(timeout=2)
                    logger.info("[微信Bot] 已停止用户 %s 的旧 Bot", uid)
                except asyncio.TimeoutError:
                    logger.warning("[微信Bot] 停止用户 %s 的 Bot 超时", uid)
                except Exception as e:
                    logger.warning("[微信Bot] 停止用户 %s 的 Bot 时出错: %s", uid, e)
    app_state.set_wechat_bots({})
    _start_all_wechat_bots()


# ---------- 更新检查 ----------

def _check_update_on_startup():
    """启动时后台检查更新，不阻塞主流程。"""
    try:
        config = AgentConfig.load()
        server = config.update_server or ""
        # 注意：main.py 以脚本/冻结 exe 方式运行，__package__ 为空，
        # 不能用相对导入（会抛 attempted relative import）。其余模块均为扁平绝对导入，保持一致。
        from updater import check_update_async

        def _on_result(result):
            if not result:
                return
            if result.get("error"):
                logger.debug("[更新] 检查失败: %s", result["error"])
                return
            if result.get("has_update"):
                logger.info(
                    "[更新] 发现新版本: %s -> %s",
                    result.get("current_version"),
                    result.get("latest_version"),
                )
            else:
                logger.debug("[更新] 已是最新版本: %s", result.get("current_version"))

        check_update_async(update_server=server, callback=_on_result)
    except Exception:
        logger.exception("启动时更新检查异常")


def _get_all_users_with_bot() -> list[str]:
    """获取所有可能有所属微信 Bot 的用户 ID。"""
    users = ["admin"]
    try:
        from user_manager import list_users
        for u in list_users():
            uid = u.get("id", "")
            if uid and uid not in users:
                users.append(uid)
    except Exception:
        pass
    try:
        data_root = Path.home() / ".desktop_agent"
        for p in data_root.glob("wechat_*"):
            uid = p.name[len("wechat_"):]
            if uid and uid not in users:
                users.append(uid)
    except Exception:
        pass
    return users


def _start_all_wechat_bots():
    """为所有有 token 的用户自动启动微信 Bot 轮询。"""
    loop = app_state.get_main_loop()
    started = 0
    for uid in _get_all_users_with_bot():
        try:
            bot = app_state.get_or_create_wechat_bot(uid)
            if bot.is_logged_in and not bot.is_running:
                if loop and loop.is_running():
                    asyncio.run_coroutine_threadsafe(bot.start(), loop)
                    started += 1
                    logger.info("[微信Bot] 用户 %s 的 Bot 已自动启动轮询", uid)
        except Exception as e:
            logger.warning("[微信Bot] 用户 %s 的 Bot 启动失败: %s", uid, e)
    if started:
        logger.info("[微信Bot] 共自动启动 %d 个微信 Bot", started)


def _get_wechat_bot(uid: str):
    """获取或创建当前用户的微信 Bot（懒加载，委托 app_state）。"""
    return app_state.get_or_create_wechat_bot(uid)


# ---------- 默认用户初始化 ----------

def _init_default_users():
    AUTH_FILE = Path.home() / ".desktop_agent" / "auth.json"
    secret = os.getenv("DESKTOP_AGENT_AUTH_SECRET") or ""
    users: dict[str, str] = {}
    file_data: dict = {}
    if AUTH_FILE.exists():
        try:
            file_data = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            file_data = {}
    old_username = file_data.get("username") or os.getenv("DESKTOP_AGENT_AUTH_USER") or ""
    old_password = file_data.get("password") or os.getenv("DESKTOP_AGENT_AUTH_PASSWORD") or ""
    if old_username and old_password:
        users[old_username] = old_password
    file_users = file_data.get("users", {})
    if isinstance(file_users, dict):
        users.update(file_users)
    env_users = os.getenv("AGENT_USERS", "").strip()
    if env_users:
        for pair in env_users.split(";"):
            pair = pair.strip()
            if ":" in pair:
                u, p = pair.split(":", 1)
                users[u.strip()] = p.strip()
        try:
            AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
            AUTH_FILE.write_text(
                json.dumps({"users": users, "secret": secret or file_data.get("secret", "")}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            AUTH_FILE.chmod(0o600)
        except OSError:
            pass
    secret = secret or file_data.get("secret") or ""
    if not users or not secret:
        AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not secret:
            secret = secrets.token_urlsafe(32)
        if not users:
            users["admin"] = "admin123"
        AUTH_FILE.write_text(
            json.dumps({"users": users, "secret": secret}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            AUTH_FILE.chmod(0o600)
        except OSError:
            pass


# ---------- 注册路由模块 ----------

# 将 init_agent 注册到 app_state：路由层的兜底重试（routes/agent.py、monitoring.py）
# 通过 app_state.get_init_agent() 调用，避免反向 import main 造成循环依赖。
app_state.set_init_agent(init_agent)

from api.auth import router as auth_router
from api.routes.agent import router as agent_router
from api.routes.sessions import router as sessions_router
from api.routes.skills import router as skills_router
from api.routes.artifacts import router as artifacts_router
from api.routes.db import router as db_router
from api.routes.system import router as system_router
from api.routes.workbuddy_sync import ensure_shim_on_boot, router as workbuddy_sync_router
from api.routes.wechat import router as wechat_router
from api.routes.monitoring import router as monitoring_router
from api.routes.update import router as update_router
from api.routes.mcp import router as mcp_router
from api.routes.projects import router as projects_router
from api.routes.cron import router as cron_router
from api.routes.files import router as files_router
from api.routes.admin_evolution import router as admin_evolution_router
from api.routes.browser import router as browser_router
from api.routes.terminal import router as terminal_router
from api.routes.agents import router as agents_router

# composition root 的注册顺序即 tuple 顺序。用循环而非逐条 include_router，
# 避免每新增一个路由模块就往 main.py 堆两行（行数守护要求 main.py 保持精简）。
for _router in (
    auth_router, agent_router, sessions_router, skills_router, artifacts_router,
    db_router, system_router, wechat_router, monitoring_router, update_router,
    mcp_router, projects_router, cron_router, files_router,
    admin_evolution_router, browser_router, terminal_router, workbuddy_sync_router,
    agents_router,
):
    app.include_router(_router)


# ---------- 入口 ----------

if __name__ == "__main__":
    import uvicorn

    # 兼容 start.sh 的 AGENT_PORT / DESKTOP_AGENT_PORT；host 可由 AGENT_HOST 覆盖
    # （Electron 壳场景绑定 127.0.0.1，仅本机可访问，不暴露到局域网）
    host = os.getenv("AGENT_HOST") or os.getenv("DESKTOP_AGENT_HOST") or "0.0.0.0"
    port = int(os.getenv("DESKTOP_AGENT_PORT") or os.getenv("AGENT_PORT") or "8899")

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        reload=False,
        log_level="info",
        loop="asyncio",
        timeout_keep_alive=120,  # 保持连接 120 秒，减少代理/浏览器空闲断开
    )
    server = uvicorn.Server(config)

    async def _serve():
        # ponytail: 复刻 uvicorn.Server._serve 的启动序列，以便在 startup 之后、
        # main_loop 之前读取 port=0 时系统分配的真实端口并打印供 Electron 解析。
        # 不能直接调 server.startup()，因为 self.lifespan 要在 config.load() 之后才赋值。
        config.load()
        server.lifespan = config.lifespan_class(config)
        await server.startup()
        # port=0 时由系统分配随机端口，启动后读取真实端口
        actual_port = port
        if port == 0 and server.servers:
            actual_port = server.servers[0].sockets[0].getsockname()[1]
        # 打印一行固定前缀的监听地址，Electron 主进程用正则提取后即可 loadURL
        print(f"AGENT_LISTEN_URL=http://{host}:{actual_port}", flush=True)
        logger.info("🚀 Moss Agent 就绪: http://%s:%d", host, actual_port)
        try:
            from context_manager import is_tiktoken_available
            if is_tiktoken_available():
                logger.info("[Context] tiktoken 已加载，使用精确 token 计数")
            else:
                logger.warning("[Context] tiktoken 不可用，回退启发式 token 估算（压缩预算精度下降）")
        except Exception:
            pass
        try:
            await server.main_loop()
        finally:
            # 关停时清理 MCP 连接，避免孤儿进程泄漏
            try:
                from tools.mcp_tools import close_all_connections
                close_all_connections(timeout=10)
            except Exception:
                logger.exception("[MCP] 关停清理失败")
            await server.shutdown()

    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        pass
