"""Agent 运行路由"""
import asyncio
import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request, Response, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from services.workspace import _safe_attachments, _display_user_message, _user_image_urls, _append_artifact_links, _workspace_for_user
from services.agent_service import (
    _ensure_session,
    _is_skill_inventory_query,
    _image_model_override,
    _image_switch_notice,
    _format_loaded_skills,
    _save_assistant_result,
    _resolve_user,
    _apply_session_workspace,
    _async_reflect,
    _reflect_from_feedback,
    _strip_screenshot_urls,
    _request_effective_model,
)
from logger import set_log_context, get_logger
from config import AgentConfig, normalize_reasoning_effort
from sse_schema import sse
from agent import DesktopAgent
import session_store
import stream_log
from memory.local_memory import get_memory

logger = get_logger(__name__)

router = APIRouter(tags=["agent"])

# 当前活跃的 Python 工具进度 WebSocket 连接
_active_tool_progress_ws: set[WebSocket] = set()

# ---------- API 模型 ----------

class AttachmentRequest(BaseModel):
    name: str = "pasted-image.png"
    mime_type: str = "image/png"
    data_url: str


class RunRequest(BaseModel):
    message: str
    thread_id: str = "default"
    attachments: list[AttachmentRequest] = Field(default_factory=list)
    project_id: str = ""
    provider: str = ""  # 可选：指定本次请求使用的 provider id（覆盖全局 active_provider，仅本次生效）
    model: str = ""  # 可选：指定本次请求使用的模型名（覆盖 provider 默认模型，仅本次生效）
    reasoning_effort: str = ""  # 可选：指定本次请求的思考档位（覆盖全局 reasoning_effort，仅本次生效）
    agent: str = ""  # 可选：与会话绑定的 agent（空 = desktop-agent；claude = 走 claude CLI）


class RunResponse(BaseModel):
    result: str
    steps: list[dict] = []
    todo_list: Optional[dict] = None


# ---------- 全局 Agent 实例 ----------

agent: Optional[DesktopAgent] = None


def init_agent(caller: str = "route.agent", force: bool = False):
    """初始化 Agent（委托 main 模块，同步本地引用）"""
    global agent
    # 防御：本地引用已就绪时不重复初始化。否则每次调用都会触发 main.init_agent()
    # 里「停止旧微信 Bot → 重启」的逻辑，打断正在轮询的 bot（2026-08-03 事故：运行时
    # 重复 init_agent 停掉了 bot，补发任务被取消，最终回复丢失）。
    # force=True 为显式重启路径（保存设置/删 Provider），总是重建。
    if agent is not None and not force:
        return
    from app_state import get_init_agent, get_agent
    _main_init = get_init_agent()
    if _main_init is not None:
        _main_init(caller=caller, force=force)
    agent = get_agent()



# ---------- SSE 后台驱动（刷新可恢复） ----------
# agent 流不挂在 HTTP 连接上：连接断开/刷新只退订，driver 继续后台跑完并实时落盘
# stream_log（事件 jsonl + running 登记），终态统一「落历史 + clear_running + 反思」。
# 客户端通过 hub 订阅实时事件；刷新后通过 /sessions/{id}/stream/active 拿落盘事件回放。

_END_SENTINEL = object()   # driver 结束标志，广播给所有订阅者
_live_hubs: dict = {}      # message_id -> _StreamHub（活跃 run 的事件广播器）
# uid:session_id -> asyncio.Task：活跃 run 的后台 driver 任务，供「彻底终止」端点取消。
# 前端 abort 只断开 SSE 订阅，driver 与 HTTP 解耦仍会跑完；必须能拿到并 cancel 该 task 才能真正停止。
# 同会话并发护栏（_reject_if_session_busy）也读它判断「该会话是否有 run 在跑」。
_live_run_tasks: dict = {}   # "<uid>:<session_id>" -> asyncio.Task


def _reject_if_session_busy(uid: str, session_id: str, message: str) -> None:
    """同会话并发护栏：已有后台 run 在跑时，不再并发开第二轮。

    事故 2026-12-08（会话 b237d636）：任务①跑 OCR/LLM 重试时，任务②「继续」并发打到
    同一会话，两个 provider 混跑、history 交错、tool 工作区互相踩踏。使用层规避之外的
    服务端兜底：忙时把新消息转入 inbox turn 桶（落盘），当前回合结束后由 driver 的
    finally claim 并经 inbox_next_turn 事件发起新一轮——消息不丢，只排队。

    ponytail: 本检查与 driver 真正注册进 _live_run_tasks 之间隔着若干 await（历史加载等），
    同一秒内的并发双击理论上可双双通过；注册已尽量提前到 create_task 处把窗口压到微秒级。
    彻底消除需按会话加 asyncio.Lock（升级路径：_live_run_locks 字典 + async with 包住
    检查到注册段），当前人为操作节奏下不值得。
    排队语义沿用既有 turn 注入链路（driver finally claim → inbox_next_turn → 前端重发），
    天花板：前端错过一次投递时消息会在下一轮经 restore() 复活重发（可能重复执行一次），
    与 /inject mode=turn 现状一致，不在本护栏单独收紧。
    """
    task = _live_run_tasks.get(f"{uid}:{session_id}")
    if task is None or task.done():
        return
    from inbox import get_inbox_manager
    mgr = get_inbox_manager()
    mgr.get(uid, session_id).append("turn", message)
    mgr.persist(uid, session_id)
    logger.warning("[busy-guard] 会话已在执行，消息转入 turn 队列: uid=%s session=%s content=%.80s",
                   uid, session_id, message)
    raise HTTPException(409, "该会话已有任务在执行，本条已转入队列，当前任务结束后自动处理")

class _StreamHub:
    """单个 run 的事件广播器：driver 产出 SSE 文本 -> 写 buffer + 推给所有订阅队列。

    订阅者（每个 SSE 连接一个队列）先回放 buffer 再实时续接，保证晚到的新连接不丢事件。
    buffer 保留全量事件（单 run 事件数有限），run 结束且无订阅者后由 _cleanup 回收。
    """
    def __init__(self):
        self.buffer: list = []
        self.subs: set = set()
        self.finished = False
        self.created_at = time.time()

    def publish(self, sse_text: str) -> None:
        self.buffer.append(sse_text)
        for q in list(self.subs):
            try:
                q.put_nowait(sse_text)
            except Exception:
                pass

    def finish(self) -> None:
        if self.finished:
            return
        self.finished = True
        for q in list(self.subs):
            try:
                q.put_nowait(_END_SENTINEL)
            except Exception:
                pass

    def subscribe(self):
        q = asyncio.Queue()
        self.subs.add(q)
        return q

    def unsubscribe(self, q) -> None:
        self.subs.discard(q)


def _cleanup_finished_hubs() -> None:
    """回收已结束且无订阅者的 hub（宽限 300s 让刚结束的 run 仍可被 active 接口短暂回放）。"""
    now = time.time()
    for mid in list(_live_hubs.keys()):
        hub = _live_hubs[mid]
        if hub.finished and not hub.subs and (now - hub.created_at) > 300:
            _live_hubs.pop(mid, None)


# ---------- claude agent 分支（参考 ekko studio 的 coding-agent 路由） ----------

def _resolve_workdir(uid: str, session_id: str, project_id: str = "") -> str:
    """claude 子进程的工作目录，与 desktop-agent 分支同一套解析（方案B）：

    1. 前端实时传入的 project_id 对应项目目录（用户当前选中的项目，立即生效）
    2. 会话关联项目的 directory_path
    3. 会话自身 workspace 兜底
    4. 都没有 → 用户默认工作区（WORKSPACE_BASE/<uid>），而不是空串继承服务端 cwd
       （否则 claude 会落在 /opt/desktop-agent 这类安装目录里干活）。
    """
    ws = ""
    if project_id:
        ws = session_store.get_project_workspace(uid, project_id)
    if not ws:
        ws = session_store.get_session_workspace(uid, session_id)
    return ws or str(_workspace_for_user(uid))

def _session_agent(uid: str, session_id: str, req_agent: str = "") -> str:
    """会话绑定的 agent 优先，请求里显式指定时可覆盖。空 = 内置 desktop-agent。"""
    sess = session_store.get_session(uid, session_id) or {}
    return (req_agent or sess.get("agent") or "desktop-agent").strip()


# 走 CLI 子进程的 agent 白名单（各自模块见 agent_core/claude_agent.py / codex_agent.py / deepseek_agent.py）
CLI_AGENTS = {"claude", "codex", "deepseek"}


def _deepseek_image_notes(img_paths: list[str]) -> str:
    """DeepSeek(dsh) 通道当前模型不支持图片输入：用视觉模型把图片转成文字描述。

    dsh 的 read 工具只接受 UTF-8 文本（图片直接报 binary file），read_image 又要求
    模型声明 image 输入；而 DeepSeek 文本模型（deepseek-v4-flash / v4.1-flash 等）
    在 dsh 目录里默认只有 text 模态，因此 CLI 通道无法直接看图。这里复用 desktop-agent
    已有的 vision_router，把图片交给用户标记的视觉模型生成中文描述，再把文本喂给 dsh。
    """
    from tools.vision_router import describe_image_file, _NO_VISION_TEXT
    parts = []
    for idx, p in enumerate(img_paths, 1):
        desc = describe_image_file(p) or _NO_VISION_TEXT
        parts.append(f"[图片 {idx} 描述]\n{desc}")
    return "\n\n".join(parts)


async def _cli_prepare_message(uid: str, cli: str, req_message: str,
                               attachments: list[Any]) -> tuple[str, str]:
    """CLI 分支的附件预处理：保存图片/文档，返回 (发给 CLI 的消息, 落库展示文本)。

    图片以本地绝对路径注入消息，claude 用 Read 工具读图（原生视觉能力，实测 2.1.337
    可解析 png 截图），codex 用其文件读取能力读同一路径；deepseek(dsh) 模型不支持
    直接读图，改用视觉模型生成文字描述（见 _deepseek_image_notes）。display_text 与
    desktop-agent 分支同构（JSON 含 images 路径），session_store 回放时转 data_url，
    历史里缩略图可见。
    """
    atts = _safe_attachments(attachments)
    display_text = _display_user_message(uid, req_message, atts)
    cli_msg = req_message
    try:
        parsed = json.loads(display_text)
        if isinstance(parsed, dict):
            cli_msg = parsed.get("text") or req_message
            img_paths = parsed.get("images") or []
            if img_paths and cli == "deepseek":
                notes = await asyncio.to_thread(_deepseek_image_notes, img_paths)
                cli_msg += (
                    f"\n\n[用户上传了图片，当前模型不支持直接读图，已由视觉模型转为文字描述：]\n{notes}"
                )
            elif img_paths:
                path_lines = "\n".join(f"- {p}" for p in img_paths)
                cli_msg += (
                    f"\n\n[用户上传了图片，已保存在服务器本地，请用 Read 工具读取并解析：]\n{path_lines}"
                )
            doc_files = parsed.get("doc_files") or []
            if doc_files:
                doc_lines = "\n".join(
                    f"- {d.get('name', '')} 已保存到 {d.get('path', '')}" for d in doc_files)
                cli_msg += f"\n\n[用户上传了文档附件，可用 Read 工具查看：]\n{doc_lines}"
            manifest = parsed.get("zip_manifest")
            if manifest:
                cli_msg += f"\n\n{manifest}"
    except (json.JSONDecodeError, TypeError):
        pass
    return cli_msg, display_text


async def _cli_stream(uid: str, session_id: str, message: str, workdir: str,
                      cli: str = "claude", display_text: str = "",
                      model: str = "", provider: str = "", reasoning_effort: str = ""):
    """CLI agent（claude / codex）会话的 SSE 流：跑 CLI，逐事件映射成现有 SSE 协议。

    事件映射：过程叙述→narration；thinking→thought；tool_use→tool_start；
    tool_result→tool_result；最终回答→done。全部事件落 stream_log，历史回放可见
    工具卡片（与 desktop-agent 分支同款体验）。多轮 id 存 session 的 agent_session_id
    （claude=session_id，codex=thread_id）。
    display_text：附件预处理后的落库文本（含图片路径 JSON），空则退回 message。

    ponytail: 2026-12-08 修正——执行与订阅解耦（与桌面 agent 分支同款 hub 机制）。
    旧实现把 CLI 的 stdout 消费直接写在 SSE 生成器里，浏览器一次闲时 abort
    （CLI 连续跑工具时后端没有任何字节可发）就会 cancel gen() → async for 停止
    → run_stream 的 finally 杀掉 CLI，整轮工作全废且因 text_blocks 为空连兜底落库都不走。
    现在 CLI 消费在后台 driver 里跑，HTTP 连接只是 hub 的一个订阅者。
    2026-12-24：claude/codex 两条 CLI 链路共用本函数——模块选择、上游端点解析与
    个别事件差异按 cli 分支，其余（hub/落库/兜底/取消）完全同构。
    """
    if cli == "codex":
        import codex_agent as cli_mod
    elif cli == "deepseek":
        import deepseek_agent as cli_mod
    else:
        import claude_agent as cli_mod

    message_id = str(uuid.uuid4())
    hub = _StreamHub()
    _live_hubs[message_id] = hub

    async def _drive() -> None:
        """后台执行：消费 CLI 事件并广播。与 HTTP 连接彻底解耦。"""
        task_self = asyncio.current_task()
        run_key = f"{uid}:{session_id}"
        if task_self is not None:
            _live_run_tasks[run_key] = task_self

        def emit(payload: dict) -> None:
            stream_log.append_event(uid, session_id, message_id, payload)
            hub.publish(sse(payload))

        if not cli_mod.available():
            emit({"type": "error", "content": f"{cli} CLI 未安装，请在 Agent 管理页安装后再试"})
            hub.publish("data: [DONE]\n\n")
            hub.finish()
            return
        sess = session_store.get_session(uid, session_id) or {}
        native_id = sess.get("agent_session_id", "")
        # claude 分支此前不落 user 消息：一旦失败/页面刷新，用户刚发的话凭空消失，
        # 观感就是「没有正确响应」。与 desktop-agent 分支对齐：进分支先落 user 消息。
        await _ensure_session(uid, session_id)
        session_store.add_message(uid, session_id, "user", display_text or message)
        # 问题1修复：--resume 会把 claude 转录全量重放（353 条历史每轮重发）。
        # 改为每轮全新 CLI 会话 + 只注入最近 N 条桌面历史摘要（HISTORY_LIMIT）。
        full_session = session_store.get_session(uid, session_id) or {}
        history_text = cli_mod.build_history_context(full_session.get("messages") or [])
        wire_message = cli_mod.compose_message(history_text, message)
        # 上游路由：claude 按 provider 归属解析端点（workbuddy 白名单走 shim，其他
        # provider 直连/前缀）；codex 一律走 shim 的 /v1/responses 桥（provider 由
        # shim 剥 /p/<pid> 前缀路由）。
        run_kwargs = {"workdir": workdir, "model": model, "resume": False,
                      "effort": reasoning_effort}
        direct = False
        if cli == "claude":
            base_url, api_key, _m = cli_mod.resolve_endpoint(model, provider)
            run_kwargs.update({"base_url": base_url, "api_key": api_key,
                               # can_use_tool 询问的归属键：resolve 端点按同一个
                               # "{uid}:{session_id}" 校验，防跨会话/跨用户放行
                               "ask_key": f"{uid}:{session_id}"})
            direct = bool(base_url)
        else:
            run_kwargs.update({"provider": provider,
                               # codex/dsh 审批受阻回执的归属键（同 claude 的 ask_key 语义）
                               "ask_key": f"{uid}:{session_id}"})
        stream_log.mark_running(uid, session_id, message_id)
        logger.info(
            "[%s] stream start uid=%s sid=%s resume=%s history=%d direct=%s model=%s msg_len=%d",
            cli, uid, session_id, bool(native_id), len(history_text.splitlines()),
            direct, model or "(shim默认)", len(message))
        tool_started_at = {}  # step -> monotonic 起点，算 tool_result 耗时
        tool_args = {}        # step -> tool_start 的 args，tool_result 回填给前端标签
        text_blocks = []      # 过程性 text 块，result 为空时兜底拼接
        collected_steps = []  # 随最终回复落库（JSON payload），刷新后回放才能重建工具卡片
        final_text = ""
        saved = False  # 正常路径落库后置 True，finally 兜底跳过（避免重复 insert）
        thought_streamed = False  # 本轮 thinking 已通过 thought_delta 逐块发给前端
        new_native_id = native_id  # init 事件会刷新；失败时至少保住上一轮的 id
        try:
            async for ev in cli_mod.run_stream(wire_message, native_id, **run_kwargs):
                kind = ev["kind"]
                payload = None
                if kind == "ping":
                    # 心跳：CLI 长时间跑工具/思考无输出时保活前端 SSE，避免 15s 僵死判定
                    emit({"type": "ping"})
                    continue
                if kind == "init":
                    # init 在 CLI 启动时就带 session_id；失败/超时也要能续接
                    if ev.get("session_id"):
                        new_native_id = ev["session_id"]
                    continue
                # ponytail: claude_agent 把 assistant 的 text 块改名为 narration —— 它们是
                # 工具轮之间的过程叙述，不是最终回答（最终回答走 result→done）。前端按
                # narration 渲染在「当前执行」区，done 时收进执行历史；不落 steps，
                # 历史回放不再复现这些过程文本（内容已在最终回答里）。
                if kind in ("text", "narration", "error_item"):
                    # error_item（codex 的 CLI 级 warning/error，如重连提示）按过程叙述
                    # 展示：不是终态错误，不该中断整轮。
                    text_blocks.append(ev["text"])
                    payload = {"type": "narration", "content": ev["text"]}
                    if ev.get("id") is not None:
                        payload["id"] = ev["id"]
                elif kind == "thought_delta":
                    # --include-partial-messages 的增量思考：逐块推给前端做打字机效果
                    thought_streamed = True
                    payload = {"type": "thought_delta", "content": ev["text"]}
                elif kind == "thought":
                    collected_steps.append({"type": "thought", "thought": ev["text"]})
                    payload = {"type": "thought", "thought": ev["text"]}
                    if thought_streamed:
                        # 内容已逐块流过，完整块只用于落库/历史回放，前端不再重复追加
                        payload["streamed"] = True
                        thought_streamed = False
                elif kind == "tool_start":
                    tool_started_at[ev["step"]] = time.monotonic()
                    tool_args[ev["step"]] = ev.get("args") or {}
                    collected_steps.append({"type": "tool_start", "step": ev["step"],
                                            "tool": ev["tool"], "args": ev.get("args") or {}})
                    payload = {"type": "tool_start", "step": ev["step"],
                               "tool": ev["tool"], "args": ev.get("args") or {}}
                elif kind == "tool_result":
                    started = tool_started_at.get(ev["step"])
                    dur = int((time.monotonic() - started) * 1000) if started else 0
                    collected_steps.append({"type": "tool_result", "step": ev["step"],
                                            "tool": ev["tool"], "args": tool_args.get(ev["step"], {}),
                                            "result": ev["result"], "error": ev["error"], "duration_ms": dur})
                    payload = {"type": "tool_result", "step": ev["step"],
                               "tool": ev["tool"], "args": tool_args.get(ev["step"], {}),
                               "result": ev["result"], "error": ev["error"], "duration_ms": dur}
                elif kind == "result":
                    final_text = ev["text"]
                    if ev.get("session_id"):
                        new_native_id = ev["session_id"]
                    if ev.get("is_error"):
                        raise RuntimeError(final_text or f"{cli} 返回错误")
                    continue
                elif kind == "turn_done":
                    # codex 终态（usage 已在 result/done 里体现），无 payload
                    continue
                elif kind == "turn_failed":
                    raise RuntimeError(ev.get("text") or "codex turn failed")
                elif kind == "permission_ask":
                    # CLI 审批询问（claude=can_use_tool；codex=app-server 审批服务端
                    # 请求），两边都是挂起等宿主回执的真闸门。前端按确认卡片渲染，
                    # 用户点击 → POST /sessions/{sid}/permission/{ask_id}/resolve。
                    tool_name = ev.get("tool") or "bash"
                    args = ev.get("args") if isinstance(ev.get("args"), dict) else {}
                    if not args and ev.get("command"):
                        args = {"command": ev["command"]}
                    payload = {"type": "permission_ask", "ask_id": ev["ask_id"],
                               "tool": tool_name, "args": args,
                               "hint": ev.get("hint") or "",
                               "step": ev.get("step"), "session_id": session_id}
                if payload:
                    emit(payload)
            if not final_text:
                final_text = "\n\n".join(text_blocks).strip()
            if not final_text:
                raise RuntimeError(f"{cli} 无返回内容")
            _save_assistant_result(uid, session_id, display_text or message, final_text,
                                   steps=collected_steps or None, model=cli)
            saved = True
            emit({"type": "done", "content": final_text, "model": cli})
        except asyncio.CancelledError:
            logger.info("[%s] driver cancelled: uid=%s session=%s message=%s steps=%d text_blocks=%d",
                        cli, uid, session_id, message_id, len(collected_steps), len(text_blocks))
        except Exception as e:
            logger.exception("[%s] run failed", cli)
            err = f"{cli} 调用失败: {e}"
            # ponytail: 与 _save_assistant_result 的守卫一致——❌ 纯错误文本不落 assistant，
            # 否则下轮回灌 LLM 触发级联 400（2026-10-02 事故）。错误只走 SSE 给用户看。
            emit({"type": "error", "content": err})
        finally:
            # 无论成功/失败都保存 session_id：init/result 都可能带新 id，丢了就无法续接
            if new_native_id and new_native_id != native_id:
                session_store.set_agent_session_id(uid, session_id, new_native_id)
            # SSE 中途断开（刷新/切走）不再影响这里：driver 独立跑，兜底仍要落库，
            # 否则用户亲眼看到的进度在重开会话后凭空消失。
            if not saved and (final_text or text_blocks):
                partial = (final_text or "\n\n".join(text_blocks)).strip()
                if partial:
                    _save_assistant_result(uid, session_id, display_text or message, partial,
                                           steps=collected_steps or None, model=cli)
                    emit({"type": "done", "content": partial, "model": cli, "interrupted": True})
            elif not saved:
                # 2026-12-08 新增：只跑了工具、一个字都没输出就结束（模型空转 / 中途被杀），
                # 旧实现什么都不写，用户看到的是彻底空白。补一条说明，至少让回放有据可查。
                logger.info("[%s] stream closed without text: uid=%s session=%s steps=%d",
                            cli, uid, session_id, len(collected_steps))
                emit({"type": "done", "model": cli, "interrupted": True,
                      "content": "本轮已结束，但没有生成最终回答（只执行了工具步骤）。可直接重试。"})
            stream_log.clear_running(uid, session_id, message_id, finished=True)
            hub.publish("data: [DONE]\n\n")
            hub.finish()
            if task_self is not None:
                _live_run_tasks.pop(run_key, None)

    asyncio.create_task(_drive())

    async def gen():
        q = hub.subscribe()
        try:
            start = len(hub.buffer)
            for s in hub.buffer[:start]:
                yield s
            # 竞态兜底：driver 可能在本次订阅之前就已结束（finish 时 subs 为空，
            # sentinel 未入队）。此时 buffer 已含全部事件，重放完直接收尾。
            if hub.finished:
                return
            while True:
                item = await q.get()
                if item == _END_SENTINEL:
                    break
                yield item
        except asyncio.CancelledError:
            pass
        finally:
            # 浏览器断开：只解绑本订阅者，driver 继续跑完并落库。
            hub.unsubscribe(q)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )

# ---------- 路由 ----------


@router.post("/run", response_model=RunResponse)
async def run_agent(req: RunRequest, request: Request):
    """发送消息给 Agent 并获取回复"""
    uid = _resolve_user(request)
    session_id = req.thread_id
    if _session_agent(uid, session_id, req.agent) in CLI_AGENTS:
        # CLI agent 只保留流式一条路：steps 落库/断连兜底/事件回放都在 _cli_stream，
        # 非流式分支（曾丢 steps 导致刷新后轨迹回放不出来）已删除
        raise HTTPException(400, f"{_session_agent(uid, session_id, req.agent)} 会话仅支持流式接口 /run/stream")
    if not agent:
        init_agent(caller="route.agent.run")
    if not agent:
        logger.error("Agent 初始化失败，请检查 API Key 设置")
        raise HTTPException(503, "Agent 初始化失败，请检查 API Key 设置")
    _reject_if_session_busy(uid, session_id, req.message)

    message_id = str(uuid.uuid4())
    set_log_context(session_id=session_id, message_id=message_id)
    _apply_session_workspace(uid, session_id, req.project_id)
    session = await _ensure_session(uid, session_id)
    history_messages = session.get("messages", [])

    attachments = _safe_attachments(req.attachments)
    display_text = _display_user_message(uid, req.message, attachments)
    session_store.add_message(uid, session_id, "user", display_text)
    model_override = _image_model_override(attachments) or req.model
    # 解析可选的 provider 覆盖：仅当该 provider 在配置中存在时才生效（否则回退到全局 active_provider）
    provider_override = req.provider if (req.provider and agent and req.provider in (getattr(agent.config, "providers", {}) or {})) else ""
    reasoning_effort = normalize_reasoning_effort(req.reasoning_effort)
    # 本次请求实际生效的模型名（与 LLM 构建同一个规则：override > provider.model > config.model）。
    # 回放消息展示「用户请求用的模型」，不能用全局默认模型（_current_model_name）。
    effective_model = _request_effective_model(model_override, provider_override)
    # ── 解析文本文件内容，直接嵌入 agent 消息 ──
    agent_message = req.message
    if attachments:
        try:
            parsed = json.loads(display_text)
            if isinstance(parsed, dict) and parsed.get("text_files"):
                text_content = parsed.get("text", "")
                if text_content and text_content != req.message:
                    agent_message = text_content
        except (json.JSONDecodeError, TypeError):
            pass
    # ── 解析文档路径，追加到 LLM 消息中供 agent 用文件工具查看 ──
    if attachments and any(a.get("raw") for a in attachments):
        try:
            parsed = json.loads(display_text)
            doc_notes = parsed.get("text", "") if isinstance(parsed, dict) and parsed.get("doc_files") else ""
            if doc_notes and doc_notes != req.message:
                agent_message = req.message + "\n\n" + doc_notes
        except (json.JSONDecodeError, TypeError):
            pass
    # ── 解析 ZIP 清单，追加到 LLM 消息中 ──
    if attachments and any(a.get("mime_type") == "application/zip" for a in attachments):
        try:
            parsed = json.loads(display_text)
            manifest = parsed.get("zip_manifest", "")
            if manifest:
                agent_message = req.message + "\n\n" + manifest
        except (json.JSONDecodeError, TypeError):
            pass
    # ── 解析图片下载地址，追加到 LLM 消息中供图生图模型使用 ──
    if attachments and any(a.get("mime_type", "").startswith("image/") for a in attachments):
        try:
            parsed = json.loads(display_text)
            img_paths = parsed.get("images", [])
            if img_paths:
                img_urls = _user_image_urls(uid, img_paths, request)
                url_lines = "\n".join(f"- {url}" for url in img_urls)
                # 同时给出本地绝对路径：ocr_image / read_bytes 等工具可直接读，
                # 不必再靠 find / 全盘搜索去猜「用户传的图在哪」。
                path_lines = "\n".join(f"- {p}" for p in img_paths)
                agent_message += (
                    f"\n\n[上传的图片已在服务器保存，本地绝对路径（可直接交给 ocr_image 等工具）：]\n{path_lines}"
                    f"\n\n[以上图片的下载地址（供图生图模型使用）：]\n{url_lines}"
                )
        except (json.JSONDecodeError, TypeError):
            pass
    if _is_skill_inventory_query(req.message):
        result = _format_loaded_skills()
        _save_assistant_result(uid, session_id, req.message, result, model=effective_model)
        return RunResponse(result=result, steps=[])

    result, steps = await agent.run(
        agent_message,
        history=history_messages,
        attachments=attachments,
        model_override=model_override,
        thread_id=session_id,
        provider_override=provider_override,
        reasoning_effort=reasoning_effort,
    )
    # 从 todo store 取出清单（非流式模式）。
    # 用 peek（只查内存不读盘）+ 完整 key（"uid:session_id"）：工具按 LangGraph config
    # 的完整 thread_id 写入，本轮 ainvoke 刚执行完 manage_todo 必在缓存中。无参/读盘会
    # 取到其它会话或上一轮残留的清单。取出后立即清缓存防跨请求残留；磁盘文件保留供"继续"恢复。
    todo_list_r = None
    try:
        from tools.todo_tools import peek_todo_list, pop_todo_list
        _todo_key = f"{uid}:{session_id}"
        todo_list_r = peek_todo_list(_todo_key)
        pop_todo_list(_todo_key)
    except Exception:
        pass
    artifact_paths = [
        str(step.get("args", {}).get("path", ""))
        for step in steps
        if step.get("type") == "tool_call"
        and step.get("tool") in {"write_file", "edit_file"}
        and isinstance(step.get("args"), dict)
        and step.get("args", {}).get("path")
    ]
    result = _append_artifact_links(result, uid, artifact_paths)
    _save_assistant_result(uid, session_id, req.message, result, todo_list=todo_list_r, model=effective_model)
    
    # 后台反思
    asyncio.create_task(_async_reflect(uid, req.message, steps, result))
    
    return RunResponse(result=result, steps=steps, todo_list=todo_list_r)


@router.post("/run/stream")
async def run_agent_stream(req: RunRequest, request: Request):
    """流式处理消息（SSE）"""
    uid = _resolve_user(request)
    session_id = req.thread_id
    reasoning_effort = normalize_reasoning_effort(req.reasoning_effort)
    # CLI agent 会话不依赖内置 agent 初始化，先分流（避免无 key 时 503）
    cli = _session_agent(uid, session_id, req.agent)
    if cli in CLI_AGENTS:
        _reject_if_session_busy(uid, session_id, req.message)
        # 请求级选择写回会话绑定：刷新/重开页面后选择器能恢复（否则丢回 desktop-agent）
        if req.agent in CLI_AGENTS:
            await _ensure_session(uid, session_id)
            session_store.set_agent(uid, session_id, req.agent)
        cli_msg, _display = await _cli_prepare_message(uid, cli, req.message, req.attachments)
        return await _cli_stream(uid, session_id, cli_msg, _resolve_workdir(uid, session_id, req.project_id),
                                 cli=cli, display_text=_display, model=req.model, provider=req.provider,
                                 reasoning_effort=reasoning_effort)
    if not agent:
        init_agent(caller="route.agent.stream")
    if not agent:
        raise HTTPException(503, "Agent 初始化失败")
    _reject_if_session_busy(uid, session_id, req.message)
    message_id = str(uuid.uuid4())
    set_log_context(session_id=session_id, message_id=message_id)
    _apply_session_workspace(uid, session_id, req.project_id)
    session = await _ensure_session(uid, session_id)
    if req.agent == "desktop-agent":
        session_store.set_agent(uid, session_id, req.agent)
    history_messages = session.get("messages", [])

    attachments = _safe_attachments(req.attachments)
    display_text = _display_user_message(uid, req.message, attachments)
    session_store.add_message(uid, session_id, "user", display_text)
    model_override = _image_model_override(attachments) or req.model
    provider_override = req.provider if (req.provider and agent and req.provider in (getattr(agent.config, "providers", {}) or {})) else ""
    # 本次请求实际生效的模型名（与 LLM 构建同一个规则：override > provider.model > config.model）。
    # 回放消息展示「用户请求用的模型」，不能用全局默认模型（_current_model_name）。
    effective_model = _request_effective_model(model_override, provider_override)
    agent_message = req.message
    if attachments:
        try:
            parsed = json.loads(display_text)
            if isinstance(parsed, dict) and parsed.get("text_files"):
                text_content = parsed.get("text", "")
                if text_content and text_content != req.message:
                    agent_message = text_content
        except (json.JSONDecodeError, TypeError):
            pass
    # ── 解析文档路径，追加到 LLM 消息中供 agent 用文件工具查看 ──
    if attachments and any(a.get("raw") for a in attachments):
        try:
            parsed = json.loads(display_text)
            doc_notes = parsed.get("text", "") if isinstance(parsed, dict) and parsed.get("doc_files") else ""
            if doc_notes and doc_notes != req.message:
                agent_message = req.message + "\n\n" + doc_notes
        except (json.JSONDecodeError, TypeError):
            pass
    if attachments and any(a.get("mime_type") == "application/zip" for a in attachments):
        try:
            parsed = json.loads(display_text)
            manifest = parsed.get("zip_manifest", "")
            if manifest:
                agent_message = req.message + "\n\n" + manifest
        except (json.JSONDecodeError, TypeError):
            pass
    if attachments and any(a.get("mime_type", "").startswith("image/") for a in attachments):
        try:
            parsed = json.loads(display_text)
            img_paths = parsed.get("images", [])
            if img_paths:
                img_urls = _user_image_urls(uid, img_paths, request)
                url_lines = "\n".join(f"- {url}" for url in img_urls)
                # 同时给出本地绝对路径：ocr_image / read_bytes 等工具可直接读，
                # 不必再靠 find / 全盘搜索去猜「用户传的图在哪」。
                path_lines = "\n".join(f"- {p}" for p in img_paths)
                agent_message += (
                    f"\n\n[上传的图片已在服务器保存，本地绝对路径（可直接交给 ocr_image 等工具）：]\n{path_lines}"
                    f"\n\n[以上图片的下载地址（供图生图模型使用）：]\n{url_lines}"
                )
        except (json.JSONDecodeError, TypeError):
            pass
    if _is_skill_inventory_query(req.message):
        result = _format_loaded_skills()
        _save_assistant_result(uid, session_id, req.message, result, model=effective_model)

        async def skill_inventory_stream():
            yield sse({'type': 'done', 'content': result})
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            skill_inventory_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
        )

    artifact_paths: list[str] = []
    collected_steps: list[dict] = []
    collected_todo_list = None

    # ── 刷新可恢复：agent 流由后台 driver 持有，HTTP 连接只是订阅者 ──
    hub = _StreamHub()
    _live_hubs[message_id] = hub
    asyncio.create_task(_drive_agent_stream(
        uid=uid, session_id=session_id, message_id=message_id,
        agent_message=agent_message, history=history_messages,
        attachments=attachments, model_override=model_override,
        provider_override=provider_override,
        reasoning_effort=reasoning_effort,
        effective_model=effective_model,
        req=req, artifact_paths=artifact_paths,
        collected_steps=collected_steps,
        collected_todo_list=collected_todo_list,
        hub=hub,
    ))

    async def event_stream():
        # subscribe 与 len(buffer) 之间没有 await，因此这一对是原子的：
        # 不会重复推送、也不会漏掉此间 publish 的事件。
        q = hub.subscribe()
        try:
            start = len(hub.buffer)
            for s in hub.buffer[:start]:
                yield s
            # 竞态兜底：driver 可能在本次订阅之前就已结束（finish 时 subs 为空，
            # sentinel 未入队）。此时 buffer 已含全部事件，重放完直接收尾，
            # 否则会永远卡在下面的 q.get()。
            if hub.finished:
                return
            while True:
                item = await q.get()
                if item == _END_SENTINEL:
                    break
                yield item
                if await request.is_disconnected():
                    break
        except asyncio.CancelledError:
            pass
        finally:
            hub.unsubscribe(q)

    return StreamingResponse(
        event_stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions/{session_id}/stream/active")
async def session_stream_active(session_id: str, request: Request):
    """刷新浏览器后恢复：返回该会话最近一个 run 的落盘事件 + 状态。"""
    uid = _resolve_user(request)
    run = stream_log.last_active_run(uid, session_id)
    if run is None:
        return {"active": False}
    return {
        "active": True,
        "message_id": run["message_id"],
        "running": run["running"],
        "finished": run["finished"],
        "events": _trim_events_for_replay(run["events"]),
    }


def _trim_events_for_replay(events: list) -> list:
    """回放端只保留前端渲染所需的事件，裁掉高频 token / thought_delta 碎片。"""
    out = []
    pending_tokens = []
    pending_thoughts = []
    def _flush_tokens():
        if pending_tokens:
            out.append({"type": "token_delta", "content": "".join(pending_tokens)})
            pending_tokens.clear()
        if pending_thoughts:
            out.append({"type": "thought_delta", "content": "".join(pending_thoughts)})
            pending_thoughts.clear()
    for ev in events:
        t = ev.get("type")
        if t == "token":
            pending_tokens.append(ev.get("content", ""))
        elif t == "thought_delta":
            pending_thoughts.append(ev.get("content", ""))
        else:
            _flush_tokens()
            out.append(ev)
    _flush_tokens()
    return out

class FeedbackRequest(BaseModel):
    rating: int = 0  # -1 | 0 | 1
    correction: Optional[str] = None


@router.post("/sessions/{session_id}/feedback")
async def submit_session_feedback(session_id: str, req: FeedbackRequest, request: Request):
    """收集用户对某轮结果的反馈（👍/👎 + 纠错），存入长期记忆并触发反思。"""
    uid = _resolve_user(request)
    session = session_store.get_session(uid, session_id)
    if session is None:
        raise HTTPException(404, "会话不存在或无权访问")
    rating = max(-1, min(1, int(req.rating)))
    correction = (req.correction or "").strip()
    mem = get_memory(uid)
    mem.set(f"_feedback_{session_id}_{int(time.time())}", {"rating": rating, "correction": correction})
    # 仅在自进化开关开启时，根据纠错触发偏好/踩坑反思（_reflect_from_feedback 内部再判一次开关）
    if correction:
        asyncio.create_task(_reflect_from_feedback(uid, session_id, rating, correction))
    return {"ok": True}


class InjectRequest(BaseModel):
    content: str = Field(..., min_length=1)
    mode: str = "step"  # "step"=注入当前回合下一步(实时干预) | "turn"=排队到当前回合结束后


@router.post("/sessions/{session_id}/inject")
async def inject_session_message(session_id: str, req: InjectRequest, request: Request):
    """执行期间实时注入一条用户干预消息。

    - mode="step": 写入 next_step 桶，由运行中 agent 在下一个 LLM 调用边界消费（实时 steering）。
    - mode="turn": 写入 next_turn 桶，当前回合结束后由前端/下轮消费。
    返回待命状态；实际生效时机由 agent 循环的 pre_model_hook 决定。
    """
    uid = _resolve_user(request)
    session = session_store.get_session(uid, session_id)
    if session is None:
        raise HTTPException(404, "会话不存在或无权访问")
    mode = req.mode if req.mode in ("step", "turn") else "step"
    target = "step" if mode == "step" else "turn"
    content = (req.content or "").strip()
    if not content:
        raise HTTPException(400, "intervention content cannot be empty")
    from inbox import get_inbox_manager
    m = get_inbox_manager()
    inbox = m.get(uid, session_id)
    # step 模式只对「正在运行的回合」有意义：没有活跃 run 时消息不会被 claim，
    # 会滞留在 next_step 桶里、等下一轮 run 开始时被意外重复注入。
    # 此时直接拒绝（ok=False），由前端改走普通发送，保证「立即生效」语义不落空。
    if mode == "step" and not inbox.active:
        logger.info("[inject] rejected(no active run): uid=%s session=%s content=%.80s",
                    uid, session_id, content)
        return {"ok": False, "active": False, "reason": "no_active_run"}
    inbox.append(target, content)
    m.persist(uid, session_id)
    inbox = m.get(uid, session_id)
    logger.info("[inject] uid=%s session=%s mode=%s content=%.80s active=%s",
                uid, session_id, mode, content, inbox.active)
    return {"ok": True, "queued": target, "active": inbox.active}


@router.get("/sessions/{session_id}/inbox")
async def session_inbox_state(session_id: str, request: Request):
    """查询某会话的 inbox 状态（待注入 / 待下轮 消息数）。供前端轮询/恢复。"""
    uid = _resolve_user(request)
    session = session_store.get_session(uid, session_id)
    if session is None:
        raise HTTPException(404, "会话不存在或无权访问")
    from inbox import get_inbox_manager
    inbox = get_inbox_manager().get(uid, session_id)
    counts = inbox.turn_counts()
    return {"ok": True, "active": inbox.active,
            "next_step": counts["step"], "next_turn": counts["turn"]}


class AskAnswerRequest(BaseModel):
    answer: str = ""


@router.post("/sessions/{session_id}/ask/{ask_id}/resolve")
async def resolve_session_ask(session_id: str, ask_id: str, req: AskAnswerRequest, request: Request):
    """用户提交 ask_user 征询的答复：唤醒等待中的 agent 继续执行。

    answer: 用户选择的选项内容或自定义输入。空时视为取消。
    """
    uid = _resolve_user(request)
    session = session_store.get_session(uid, session_id)
    if session is None:
        raise HTTPException(404, "会话不存在或无权访问")
    thread_key = f"{uid}:{session_id}"
    answer = (req.answer or "").strip()
    from tools.ask_user_tools import resolve_ask, cancel_ask
    if not answer:
        resolved = cancel_ask(thread_key, ask_id, "用户关闭了征询")
        return {"ok": resolved, "resolved": resolved, "answer": ""}
    resolved = resolve_ask(thread_key, ask_id, answer)
    return {"ok": resolved, "resolved": resolved, "answer": answer}


class PermissionResolveRequest(BaseModel):
    decision: str = "deny"   # "allow"（确认执行）| "deny"（取消）
    message: str = ""


@router.post("/sessions/{session_id}/permission/{ask_id}/resolve")
async def resolve_session_permission(session_id: str, ask_id: str,
                                     req: PermissionResolveRequest, request: Request):
    """claude 模式确认卡片：用户点「确认执行/取消」→ 唤醒挂起的 can_use_tool 询问。

    与 ask_user 的 resolve 同构（同一个后台 driver / 事件 loop）。resolve 后
    run_stream 写 control_response，CLI 在同一轮内继续执行。
    """
    uid = _resolve_user(request)
    session = session_store.get_session(uid, session_id)
    if session is None:
        raise HTTPException(404, "会话不存在或无权访问")
    import claude_agent
    import codex_agent
    import deepseek_agent
    # claude 通道：唤醒挂起的 can_use_tool 询问。
    # codex 通道：唤醒 app-server 的审批服务端请求（reviewer=user）；
    # deepseek 通道：唤醒 ACP session/request_permission 服务端请求；
    # 均在同一轮内继续执行（或拒绝）。
    resolved = claude_agent.resolve_permission(
        ask_id, f"{uid}:{session_id}", req.decision, req.message)
    if not resolved:
        resolved = codex_agent.resolve_approval(
            ask_id, f"{uid}:{session_id}", req.decision, req.message)
    if not resolved:
        resolved = deepseek_agent.resolve_approval(
            ask_id, f"{uid}:{session_id}", req.decision, req.message)
    return {"ok": resolved, "resolved": resolved, "decision": req.decision}


@router.post("/sessions/{session_id}/cancel")
async def cancel_session_run(session_id: str, request: Request):
    """彻底终止某会话当前正在运行的后台 driver。

    前端「停止」按钮不再只 abort SSE 连接（那只会断开订阅、后台 driver 照跑），
    而是调用本端点取消 driver 的 asyncio task，让真正的 stream 停止。
    driver 的 except asyncio.CancelledError + finally 会完成清理
    （落历史 + clear_running + hard 掉 inbox active 标记）。
    """
    uid = _resolve_user(request)
    session = session_store.get_session(uid, session_id)
    if session is None:
        raise HTTPException(404, "会话不存在或无权访问")
    key = f"{uid}:{session_id}"
    task = _live_run_tasks.get(key)
    if task is None or task.done():
        # 可能此刻 driver 刚结束（竞态），或该会话本来就没有后台 run。
        # 若 inbox 仍标记 active（如前端 abort 但 driver 仍跑），尝试置 inactive 避免残留。
        from inbox import get_inbox_manager
        get_inbox_manager().mark_run_active(uid, session_id, False)
        return {"ok": False, "running": False,
                "detail": "没有正在运行的后台任务（可能已完成或本会话无运行中请求）"}
    task.cancel()
    # 协作取消后等待 driver 走完清理（driver 内部会处理 CancelledError；不会真的 stuck）
    try:
        await asyncio.wait_for(task, timeout=5.0)
    except asyncio.TimeoutError:
        logger.warning("[cancel] 等待 driver 取消超时，session=%s（driver 仍在收尾，稍后前台会收到 done）", session_id)
    except (asyncio.CancelledError, Exception):
        pass
    from inbox import get_inbox_manager
    get_inbox_manager().mark_run_active(uid, session_id, False)
    _live_run_tasks.pop(key, None)
    logger.info("[cancel] 已取消后台 driver: uid=%s session=%s", uid, session_id)
    return {"ok": True, "running": False}


async def _drive_agent_stream(
    uid: str,
    session_id: str,
    message_id: str,
    agent_message: str,
    history: list,
    attachments: list,
    model_override: str,
    provider_override: str,
    reasoning_effort: str,
    effective_model: str,
    req: RunRequest,
    artifact_paths: list,
    collected_steps: list,
    collected_todo_list: Optional[dict],
    hub: "_StreamHub",
) -> None:
    """后台驱动：消费 agent 流并实时落盘 + 广播给所有 SSE 订阅者。

    与 HTTP 连接解耦：客户端断开/刷新只影响订阅侧，driver 继续后台跑完。
    终态由本函数统一处理（落历史 + clear_running + 反思），保证只发生一次。
    """
    stream_log.mark_running(uid, session_id, message_id)
    # 把本 driver 任务注册到 _live_run_tasks，供「彻底终止」端点取消。
    # 前端 abort 只断 SSE；只有 cancel 该 task，才真正停止后台 driver 继续跑。
    _run_task_key = f"{uid}:{session_id}"
    _run_task_self = asyncio.current_task()
    if _run_task_self is not None:
        _live_run_tasks[_run_task_key] = _run_task_self
    from inbox import get_inbox_manager
    get_inbox_manager().mark_run_active(uid, session_id, True)
    get_inbox_manager().restore(uid, session_id)  # 刷新/重启后恢复未消费的干预消息
    final_content = ""
    error_content = ""
    turn_usage = None   # 本轮 token 累计（done 事件携带），用于落历史 + 前端逐条展示
    forwarded_terminal_event = False
    _turn_flushed = False   # next_turn 桶是否已在本轮结束后落历史（防重复）

    def _persist(parsed: Optional[dict]) -> None:
        if parsed:
            stream_log.append_event(uid, session_id, message_id, parsed)

    try:
        stream = agent._stream_done_wrapper(
            agent_message,
            history=history,
            attachments=attachments,
            model_override=model_override,
            thread_id=session_id,
            provider_override=provider_override,
            reasoning_effort=reasoning_effort,
        )
        # 只在「本轮真带图片 + 当前模型不支持视觉」时提示，且显示视觉路由真正会用的模型名。
        # 事故（2026-12-05）：旧代码只要 model_override 非空（用户在发送框选了模型就会非空）
        # 就发提示，纯文本请求也弹「已切换到支持的模型：hy4flash-free」，且模型名是用户选的
        # 而非真正标记了视觉的模型。
        _switch_vision_model = _image_switch_notice(attachments, model_override, provider_override)
        if _switch_vision_model:
            hub.publish(sse({'type': 'model_switch', 'model': _switch_vision_model, 'reason': '图片输入'}))
        async for sse_event in stream:
            if sse_event.strip() == "data: [DONE]":
                continue
            # 解析并持久化
            data = None
            try:
                m = re.search(r"data: ({.*})", sse_event)
                if m:
                    data = json.loads(m.group(1))
            except Exception:
                pass
            _persist(data)
            # 收集 steps/todo（复用原 event_stream 逻辑）
            if data:
                try:
                    if data.get("type") == "tool_start":
                        args = data.get("args") or {}
                        if data.get("tool") in {"write_file", "edit_file"} and args.get("path"):
                            artifact_paths.append(str(args["path"]))
                        collected_steps.append(data)
                    elif data.get("type") == "tool_result":
                        collected_steps.append(data)
                    elif data.get("type") == "thought":
                        collected_steps.append(data)
                    elif data.get("type") in ("subagent_start", "subagent_end"):
                        collected_steps.append(data)
                    elif data.get("type") == "context_compacted":
                        collected_steps.append(data)
                    elif data.get("type") == "todo":
                        todo_data = data.get("todo_list")
                        if todo_data:
                            collected_todo_list = todo_data
                    elif data.get("type") == "done":
                        # 拦截原始 done（仅记录 content），终态段统一构造并下发最终 done，避免双发
                        final_content = data.get("content", "")
                        turn_usage = data.get("usage") or None
                        forwarded_terminal_event = True
                        continue
                    # ponytail: 其余事件（tool/result/thought/...）统一 publish 到下方
                    elif data.get("type") == "error":
                        error_content = data.get("content", "")
                        forwarded_terminal_event = True
                except Exception:
                    pass
            hub.publish(sse_event)
    except asyncio.CancelledError:
        logger.info("[driver] stream cancelled: uid=%s session=%s message=%s", uid, session_id, message_id)
    except Exception as e:
        logger.exception("[driver] stream error")
        err_sse = sse({'type': 'error', 'content': f'service internal error: {e}'})
        hub.publish(err_sse)
        stream_log.append_event(uid, session_id, message_id, {"type": "error", "content": str(e)})
    finally:
        # 终态处理：落历史 + 清 running + 反思（只执行一次）
        try:
            final_content = final_content or ""
            if final_content:
                final_content = _strip_screenshot_urls(final_content)
                final_content = _append_artifact_links(final_content, uid, artifact_paths)
                _save_assistant_result(uid, session_id, req.message, final_content, collected_steps, collected_todo_list, model=effective_model, usage=turn_usage)
                hub.publish(sse({'type': 'done', 'content': final_content, 'model': effective_model, 'usage': turn_usage}))
            elif error_content:
                _save_assistant_result(uid, session_id, req.message, "❌ " + error_content, collected_steps, collected_todo_list, model=effective_model)
            elif artifact_paths:
                summary = _append_artifact_links("任务已完成，文件已保存。", uid, artifact_paths)
                _save_assistant_result(uid, session_id, req.message, summary, collected_steps, collected_todo_list, model=effective_model)
                hub.publish(sse({'type': 'done', 'content': summary, 'model': effective_model}))
            elif not forwarded_terminal_event:
                fallback = (
                    "任务已结束，但模型没有生成最终回答"
                    f"（本轮只输出了推理内容、未给出正文，或已接近最大推理步数）。"
                    f"当前最大推理步数为 {agent.config.recursion_limit}。可直接重试；"
                    "若任务较复杂，可提高该值或把任务拆小后再试。"
                )
                _save_assistant_result(uid, session_id, req.message, fallback, collected_steps, collected_todo_list, model=effective_model)
                hub.publish(sse({'type': 'done', 'content': fallback, 'model': effective_model}))
            else:
                note = "（本轮已结束，但未生成正文；已记录以下工作步骤。）"
                _save_assistant_result(uid, session_id, req.message, note, collected_steps, collected_todo_list, model=effective_model)
                hub.publish(sse({'type': 'done', 'content': note, 'model': effective_model}))
        except Exception as e:
            logger.exception("[driver] finalize error")
            hub.publish(sse({'type': 'done', 'content': '服务内部错误: ' + str(e), 'model': effective_model}))
        # ── 实时干预收尾：本轮结束，标记 inactive；把 next_turn 桶（排队到下轮）归还给前端 ──
        # next_turn 消息不在本轮 LLM 边界注入（本轮已结束），交由前端在 done 后按序发起新一轮，
        # 与 send() 的 interventionQueue 行为一致（一次一条）。
        try:
            _mgr = get_inbox_manager()
            _mgr.mark_run_active(uid, session_id, False)
            if not _turn_flushed:
                _turn_flushed = True
                _pending_turn = _mgr.get(uid, session_id).claim_next_turn()
                if _pending_turn:
                    hub.publish(sse({'type': 'inbox_next_turn', 'messages': [p['content'] for p in _pending_turn]}))
        except Exception:
            pass
        hub.publish("data: [DONE]\n\n")
        hub.finish()
        stream_log.clear_running(uid, session_id, message_id, finished=True)
        # 移除本 driver 的任务注册（run 已结束）
        if _run_task_self is not None:
            _live_run_tasks.pop(_run_task_key, None)
        asyncio.create_task(_async_reflect(uid, req.message, collected_steps, final_content or "", outcome="error" if error_content else "success"))
