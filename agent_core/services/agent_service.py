"""Agent 调用 / 会话辅助函数。提取自 main.py"""
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Optional
import threading

from fastapi import Request

import session_store
import user_manager
from api.deps import get_user_id, _workspace_for_user
from tools import file_tools, browser_tools, shell_tools, git_tools, database_tool
from skills.registry import get_registry
from memory.local_memory import get_memory, set_current_project, set_current_user
from logger import get_logger

logger = get_logger(__name__)


# ── 从 main.py 导出的函数 ──


async def _ensure_session(uid: str, session_id: str) -> dict:
    session = session_store.get_session(uid, session_id)
    if session is None:
        session = session_store.create_session(
            uid, title=f"会话 {session_id[:8]}",
            session_id=session_id,
        )
    return session or {}


def _is_skill_inventory_query(message: str) -> bool:
    """判断是否为「查询已加载 Skills」的明确请求。只匹配精确短语，避免误触发。"""
    text = (message or "").strip().lower()
    if not text or len(text) > 60:
        return False
    exact_phrases = {
        "你有哪些技能", "技能列表", "你的技能列表", "what skills do you have", "list skills",
        "list your skills", "show skills", "show your skills", "列出技能", "加载了哪些技能",
        "加载了哪些技能", "已加载的技能", "skills list",
    }
    return text.rstrip("?.！。？") in exact_phrases


def _image_model_override(attachments: list[dict]) -> str:
    from app_state import get_agent
    agent = get_agent()
    if not attachments or not agent:
        return ""
    cfg = agent.config
    model = (cfg.model or "").strip().lower()
    if "mimo" in model and model not in {"mimo-v2.5", "mimo-v2-omni"}:
        return "mimo-v2.5"
    return ""


def _image_switch_notice(
    attachments: list[dict],
    model_override: str = "",
    provider_override: str = "",
    vision_resolver=None,
) -> str:
    """本轮是否要提示「图片已切换到视觉模型」，返回真正会用的视觉模型名（空串=不提示）。

    事故（2026-12-05）：旧逻辑在 agent.py 里只要 model_override 非空就发 model_switch，
    而 model_override = _image_model_override() or req.model —— 用户在发送框选了模型就会
    非空，于是纯文本请求也弹「本轮图片输入已自动切换到支持的模型：hy4flash-free」，
    且显示的是用户选的模型而非真正标记了视觉的模型。

    现在只在「本轮真带图片 + 当前模型不支持视觉 + 系统确实会用视觉模型描述」时提示，
    模型名取视觉路由真正会用的那个（与 describe_image_data_url 同源）。
    """
    if not any((a.get("mime_type") or "").lower().startswith("image/") for a in (attachments or [])):
        return ""  # 没带图片 → 静默

    # 当前模型本身支持视觉 → 不会切换，静默
    try:
        from agent_core.agent_helpers import _model_supports_vision
        from app_state import get_agent
        agent = get_agent()
        cfg = getattr(agent, "config", None)
        if cfg is not None and _model_supports_vision(cfg, provider_id=provider_override, model=model_override):
            return ""
    except Exception:
        pass  # 取不到配置时保守：继续走视觉路由判断

    # 取视觉路由真正会用的模型名（注入 resolver 便于测试）
    resolve = vision_resolver
    if resolve is None:
        try:
            from tools.vision_router import _resolve_vision_model as resolve
        except Exception:
            return ""
    try:
        triple = resolve()
    except Exception:
        return ""
    if not triple:
        return ""  # 没配视觉模型 → 没有切换发生，静默
    return str(triple[2] or "")  # (api_key, base_url, model_name)


def _format_loaded_skills() -> str:
    skills = sorted(get_registry().list_all(), key=lambda item: item.name)
    if not skills:
        return "当前没有加载任何 Skills。"

    lines = [
        f"当前已加载 {len(skills)} 个 Skills：",
        "",
    ]
    for skill in skills:
        triggers = "、".join(skill.triggers[:8]) if skill.triggers else "未声明"
        mcp_note = "；声明 MCP（当前仅识别，不执行）" if "mcp" in skill.metadata else ""
        lines.append(f"- **{skill.name}**：{skill.description or '无描述'}")
        lines.append(f"  触发词：{triggers}；来源：`{skill.root}`{mcp_note}")
    lines.extend([
        "",
        "另外，我也有文件读写、Python 执行、网页搜索/抓取、系统信息、长期记忆等底层工具能力。",
    ])
    return "\n".join(lines)


def _current_model_name() -> str:
    """取当前生效的模型名，用于回放时标注「该条回复由哪个模型生成」。

    取不到（配置未初始化/异常）时返回空串：调用方据此不记录，
    前端只显示时间不显示模型名，不做猜测填充。
    """
    try:
        from app_state import get_agent_config
        cfg = get_agent_config()
        return str(getattr(cfg, "model", "") or "")
    except Exception:
        return ""


def _request_effective_model(model_override: str = "", provider_override: str = "") -> str:
    """解析本次请求真正生效的模型名（与 _build_llm 同一套规则）。

    规则（见 agent_init._resolve_provider_config）：
        pid    = provider_override or config.active_provider
        model  = model_override or provider.model or config.model
    返回实际的模型名；任何异常回退到全局默认模型名（_current_model_name）。
    """
    try:
        from app_state import get_agent
        agent = get_agent()
        if agent is not None and hasattr(agent, "_resolve_provider_config"):
            _pid, model = agent._resolve_provider_config(model_override, provider_override)[:2]
            if model:
                return str(model)
    except Exception:
        pass
    return _current_model_name()


def _title_from_message(user_message: str) -> str:
    """会话自动标题：取用户消息前 30 字。

    带附件的消息落库为 JSON 信封（{"text": ..., "images": [...]}，见 workspace._display_user_message），
    直接截断会把 {"text": " 带进标题栏（2026-12-21 用户截图事故），先解包再截断。
    """
    text = user_message or ""
    if text.lstrip().startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("text"), str):
                text = parsed["text"]
        except ValueError:
            pass
    text = " ".join(text.split())
    return text[:30] + ("..." if len(text) > 30 else "")


def _save_assistant_result(uid: str, session_id: str, user_message: str, result: str, steps: Optional[list[dict]] = None, todo_list: Optional[dict] = None, model: str = "", usage: Optional[dict] = None):
    # ── 写边界守卫：失败请求不落脏 assistant 消息 ─────────────────────────
    # 根因：agent.py 失败路径把 "❌ " + error_content 当 assistant 落盘 →
    # 下轮 session_messages_to_langchain 把它转成 AIMessage 回灌 LLM →
    # OpenAI 侧校验 tool_calls JSON 失败 → 级联 400（见 2026-10-02 事故）。
    # 判定：纯错误文本（❌ 前缀）且无 steps/todo → 不落 assistant 消息。
    # 注意：失败时 agent.py 已先 add_message(user)，会话 updated_at 已刷新，
    # 此处直接 return 即可，无需再额外写任何东西。
    if (result or "").startswith("❌") and not steps and not todo_list:
        return
    # 存储前剥离历史浏览器截图引用，防止旧截图 URL 持久化到 session store
    result = _strip_screenshot_urls(result)
    content = result
    if steps or todo_list or usage:
        payload = {"text": result}
        if steps:
            payload["steps"] = steps
        if todo_list:
            payload["todo_list"] = todo_list
        if usage:
            payload["usage"] = usage
        content = json.dumps(payload, ensure_ascii=False)
    session_store.add_message(uid, session_id, "assistant", content, model=model or _current_model_name())
    title = _title_from_message(user_message)
    session_store.rename_session(uid, session_id, title or f"会话 {session_id[:8]}")


def _strip_screenshot_urls(text: str) -> str:
    """移除文本中的浏览器截图 Markdown 图片引用。"""
    if not text or "/api/screenshot" not in text:
        return text
    cleaned = re.sub(r"!\[([^\]]*)\]\(/api/screenshot\?token=[^)]+\)", "", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _resolve_user(request: Request) -> str:
    """从请求获取当前用户并设置到 agent"""
    uid = get_user_id(request)
    file_tools.set_workspace(_workspace_for_user(uid))
    shell_tools.set_workspace(_workspace_for_user(uid))
    browser_tools.set_workspace(_workspace_for_user(uid))
    # 当前用户上下文无条件绑定（不依赖 agent 是否已初始化）：工具层读取的是
    # ContextVar，冷启动首个请求时 agent 可能还没创建，漏设会让工具落到 default 用户。
    set_current_user(uid)
    try:
        file_tools.set_current_user(uid)
        shell_tools.set_current_user(uid)
    except Exception:
        pass
    from app_state import get_agent
    if get_agent():
        get_agent().set_user(uid)
        # 同步给子代理管理器：子代理运行时按它注入主代理的经验模式（P0-10）。
        # 放在 set_user 后一起切，避免并发请求串用户（与 agent_service 其他
        # per-request 同步同一时机）。失败不阻塞请求。
        try:
            from subagents import manager as _sub_manager
            _sub_manager.set_user(uid)
        except Exception:
            pass
    # 设置数据库交互上下文（角色和用户信息，后续可从用户配置扩展）
    try:
        user = user_manager.get_user(uid) or {}
        role = user.get("role", "")
        user_context = {"user_id": uid, "role": role, **(user.get("context", {}) or {})}
        database_tool.set_db_context(role=role, user_context=user_context)
    except Exception:
        database_tool.set_db_context()  # fallback：无上下文
    return uid


def _apply_session_workspace(uid: str, session_id: str, project_id: str = ""):
    """根据会话/项目设置的工作目录覆盖当前工具的工作区。

    解析优先级（方案B：项目目录优先于会话级 workspace）：
      1. 前端实时传入的 project_id 对应项目目录（用户当前选中的项目，立即生效）
      2. 会话关联项目的 directory_path（get_session_workspace 已反转优先级）
      3. 会话自身 workspace（兜底）
    设置成功后同步告知 Agent 实例当前工作目录，使其能动态修正系统提示。
    """
    ws = ""
    # 1. 前端实时项目目录优先（用户当前选中的项目，无需等会话表同步）
    if project_id:
        dp = session_store.get_project_workspace(uid, project_id)
        if dp:
            ws = dp
    # 同步项目上下文给记忆模块：remember 写入自动附带 project 标记，
    # recall_memory / 查询时自动召回按它过滤，实现「按项目精准命中」。
    # 每次请求都重设（ContextVar 随请求隔离；project_id 为空时也清空，防串项目）。
    set_current_project(project_id)
    # 2/3. 回退到会话/项目解析
    if not ws:
        ws = session_store.get_session_workspace(uid, session_id)
    # 最终工作目录：明确目录优先，否则回落默认用户工作区
    # （保证 system_prompt 与工具 cwd 始终一致）
    effective = ws or str(_workspace_for_user(uid))
    try:
        ws_path = Path(effective).expanduser().resolve()
        # 即使目录不存在也设置工作目录（保证 system_prompt 与工具 cwd 一致）
        # 工具调用时若目录不存在会自行报错，但 agent 必须知道当前会话的预期工作区
        file_tools.set_workspace(ws_path)
        shell_tools.set_workspace(ws_path)
        browser_tools.set_workspace(ws_path)
        try:
            git_tools.set_workspace(ws_path)
        except Exception:
            pass
        # 同步当前工作目录给 Agent（用于动态修正系统提示里的工作区路径）
        try:
            from app_state import get_agent
            if get_agent():
                get_agent().set_workspace(str(ws_path))
        except Exception:
            pass
    except Exception:
        pass
    # 触发会话级 MCP 重载（后台线程执行，不阻塞当前请求）
    try:
        _apply_session_mcp(uid, session_id)
    except Exception:
        pass


# ── 会话级 MCP 重载（按工作目录 .mcp.json 合并全局配置） ──

_last_mcp_workspace: Optional[str] = None
_last_mcp_lock = threading.Lock()


def _apply_session_mcp(uid: str, session_id: str):
    """根据会话工作目录的 .mcp.json（合并全局配置）后台重载 MCP 工具。

    同一 workspace 仅在首次/切换时触发一次重载，避免连续消息反复重建连接。
    重载在 daemon 后台线程执行，不阻塞 HTTP 请求线程。
    """
    ws = session_store.get_session_workspace(uid, session_id)
    ws_key = ws or "__global__"
    with _last_mcp_lock:
        if _last_mcp_workspace == ws_key:
            return  # 同一 workspace 已加载，跳过重复 reload
        _last_mcp_workspace = ws_key

    try:
        ws_path = str(Path(ws).expanduser().resolve()) if ws else ""
    except Exception:
        ws_path = ""
    threading.Thread(target=_reload_mcp_in_thread, args=(ws_path,), daemon=True).start()


def _reload_mcp_in_thread(workspace: str):
    """后台线程：计算合并配置 → 重载 MCP 连接 → 替换 agent 工具列表。"""
    try:
        from tools.mcp_tools import build_effective_config, reload_mcp_sync
        configs = build_effective_config(workspace)
        new_tools = reload_mcp_sync(configs)
        from app_state import get_agent, get_base_tools
        agent = get_agent()
        base = get_base_tools()
        if agent is not None and base:
            agent.set_tools(list(base) + new_tools)
            logger.info("[MCP] 会话级重载完成：%d 个 MCP 工具（workspace=%s）", len(new_tools), workspace or "全局")
    except Exception:
        import traceback
        traceback.print_exc()


async def _async_reflect(uid: str, user_message: str, steps: list[dict], result: str, outcome: str = "success"):
    """后台任务反思，总结可复用模式/踩坑并存入长期记忆。

    outcome="success"：成功路径（既有行为，始终启用，存储为 technique）。
    outcome="error"：失败路径（新能力，仅在 enable_self_evolution 开启时记录 pitfall）。
    reflection 现在为结构化 dict {t, v}（向后兼容旧纯字符串读取）。
    """
    try:
        from app_state import get_agent
        agent = get_agent()
        if not agent:
            return
        reflection = await agent.reflect_on_task(user_message, steps, result, outcome=outcome)
        if not reflection:
            return
        # 新类型（踩坑/偏好）仅在自进化开关开启时落盘，避免回归既有行为
        if reflection.get("t") in ("pitfall", "preference") and not agent.config.enable_self_evolution:
            return
        t = reflection.get("t", "technique")
        prefix = "_avoid_" if t == "pitfall" else "_learned_"
        key = f"{prefix}{hashlib.md5((reflection.get('v', '') + t).encode()).hexdigest()[:12]}"
        mem = get_memory(uid)
        # P1-2(a)：重复出现同一经验也刷新 updated_at（mem.set 对相同值仍更新 meta），
        # 否则会被 50 条封顶 / 10 天 TTL 优先淘汰——尽管它仍被反复复用。
        mem.set(key, reflection)
        # ── Case → Skill 馏（需求1/4）：成功 technique 经验累积为 Case，
        #    达到阈值后由 maybe_generate_skill 起草候选技能（半自动：待用户确认再生效）──
        if t == "technique":
            try:
                # 显式传入 uid 与本轮轨迹：反思跑在 asyncio 后台任务里，
                # 不能依赖全局单例 agent 上的 self._user_id / self._last_*（会被并发请求的
                # set_user() 覆盖 → Case 与 _skill_ 指针写进别的用户记忆，2026-09-29 修复）。
                agent.maybe_generate_skill(
                    uid,
                    reflection,
                    user_message=user_message,
                    tool_steps=[
                        # P1-1：透传 args + 是否报错，供 Case 蒸馏存储"怎么做"而不仅是工具名。
                        # 流式 tool_start 带 args；非流式 tool_call 也带 args。
                        {
                            "tool": s.get("tool"),
                            "step": s.get("step"),
                            "args": s.get("args") or {},
                            "is_error": bool(s.get("is_error") or s.get("error")),
                        }
                        for s in (steps or [])
                        if isinstance(s, dict)
                        # 兼容两种步骤来源：流式 SSE 事件 (tool_start) 与
                        # 非流式 agent.run/cron 的 _extract_steps_from_messages (tool_call)。
                        if s.get("type") in ("tool_start", "tool_call")
                    ],
                )
            except Exception:
                pass  # 蒸馏失败绝不阻塞主流程
    except Exception:
        pass


async def _reflect_from_feedback(uid: str, session_id: str, rating: int, correction: str):
    """根据用户反馈触发一次反思，产出 preference / pitfall 记忆。

    仅在 enable_self_evolution 开启时生效（自进化新能力）。
    """
    try:
        from app_state import get_agent
        agent = get_agent()
        if not agent or not agent.config.enable_self_evolution:
            return
        session = session_store.get_session(uid, session_id)
        messages = (session or {}).get("messages", [])
        user_msg = ""
        assistant_content = ""
        for m in reversed(messages):
            role = m.get("role")
            content = m.get("content", "")
            if role == "user" and not user_msg:
                user_msg = content
            elif role == "assistant" and not assistant_content:
                assistant_content = content
            if user_msg and assistant_content:
                break
        reflection = await agent.reflect_on_task(
            user_msg, steps=[], result=assistant_content or "",
            outcome="feedback", feedback=correction or "",
        )
        if not reflection:
            return
        t = reflection.get("t", "preference")
        prefix = "_avoid_" if t == "pitfall" else "_learned_"
        key = f"{prefix}{hashlib.md5((reflection.get('v', '') + t).encode()).hexdigest()[:12]}"
        mem = get_memory(uid)
        # P1-2(a)：同内容重复出现的经验也应刷新 updated_at（mem.set 对相同值仍会更新
        # updated_at），否则会被 50 条封顶 / 10 天 TTL 优先淘汰——尽管它仍在被反复复用。
        mem.set(key, reflection)
    except Exception:
        pass
