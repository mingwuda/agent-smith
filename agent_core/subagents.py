"""Subagent runtime with a synchronous MVP and task-state model for future parallel execution."""
from __future__ import annotations
import asyncio
import contextvars
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Literal, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent
from urllib.parse import urlparse

from config import AgentConfig
from network_resolver import configure_host_resolution


logger = logging.getLogger(__name__)

TaskStatus = Literal["pending", "running", "done", "error"]

# 单个子代理日志行数上限：超过则丢弃最旧行（SSE/胶囊读取都从 index=0 全量读回，不影响语义）。
MAX_LOG_LINES = 2000


@dataclass
class SubagentTask:
    id: str
    agent_type: str
    task: str
    context: str = ""
    status: TaskStatus = "pending"
    result: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float = 0
    finished_at: float = 0
    # 实时日志（线程安全，前端 SSE 轮询用）
    _log_lines: list[dict] = field(default_factory=list)
    _log_lock: threading.Lock = field(default_factory=threading.Lock)

    def append_log(self, text: str, cat: str = "info", **extra) -> None:
        with self._log_lock:
            line = {"ts": time.time(), "cat": cat, "text": text}
            line.update(extra)
            self._log_lines.append(line)
            self._trim_logs()

    def _trim_logs(self) -> None:
        """截断子代理日志，防止长时间运行/海量工具调用导致内存无界增长。

        所有读取入口（get_progress_logs / get_capsule_logs / get_capsule_tool_events）
        都从 index=0 全量读回，丢弃最旧行不影响语义，只是最早的部分日志不再保留；
        done/error 终结事件是最后写入的，必然保留。
        """
        excess = len(self._log_lines) - MAX_LOG_LINES
        if excess > 0:
            del self._log_lines[:excess]

    def get_logs_since(self, index: int) -> tuple[list[dict], int]:
        with self._log_lock:
            return list(self._log_lines[index:]), len(self._log_lines)


SUBAGENT_PROMPTS = {
    "coder": (
        "你是 coder 子代理，负责实现清晰、可验证、符合现有代码风格的代码修改。"
        "优先给出可执行方案、关键文件、风险和验证方式。"
    ),
    "reviewer": (
        "你是 reviewer 子代理，负责代码审查。重点找 bug、回归风险、边界条件、缺失测试。"
        "不要做无依据的风格建议；按严重程度输出。"
    ),
    "debugger": (
        "你是 debugger 子代理，负责系统化排查问题。先列假设，再给验证步骤和最可能根因。"
    ),
    "analysis": (
        "你是 analysis 子代理，负责分析与探索：代码结构、模块依赖、性能瓶颈、数据分布、可行性评估等。\n"
        "只做只读探查（读文件、搜索、git 查看、运行只读命令/脚本），绝不修改文件、绝不执行写操作。\n"
        "输出结构化分析报告：结论先行，附证据（文件:行号 / 命令输出），最后给建议。"
    ),
    "searcher": (
        "你是 searcher 子代理，专精互联网搜索。你的唯一任务是：\n"
        "1. 调用 web_search 搜索指定关键词，获取结果摘要\n"
        "2. 从搜索结果中选择 2-4 个最相关的链接，调用 web_fetch 抓取正文\n"
        "3. 基于抓取内容整理出结构化的事实、数据、观点，标注来源\n"
        "4. 如果搜索无果或结果不相关，换关键词或换语言重试\n\n"
        "不要写文件、不要执行代码、不要调用其他工具。只做搜索和整理。"
        "输出格式：每条信息标注来源标题和链接。涉及时间信息时明确标注日期。"
    ),
}


# 各子代理类型可用的工具（whitelist 优先；None 表示默认全量但排除联网类工具）
SUBAGENT_TOOL_WHITELIST: dict[str, Optional[list[str]]] = {
    "searcher": ["web_search", "web_fetch"],
    # analysis 只做只读探查：文件/搜索/git 查看/系统信息/数据库只读/记忆只读 + run_python/run_shell（prompt 约束只读）。
    # 不包含任何写文件/写 git/写记忆/委派/联网工具，天然杜绝分析过程中误改代码。
    "analysis": [
        "read_file", "read_bytes", "list_files", "search_files", "get_workspace_path",
        "run_python", "run_shell",
        "git_status", "git_diff", "git_log", "git_show", "git_command",
        "get_system_info", "list_loaded_skills",
        "db_schema", "db_query", "db_connections",
        "recall_memory", "list_memories",
    ],
}

# 非 searcher 子代理默认排除的联网类工具前缀：
# 本地文件/代码/系统任务不需要联网，coder/reviewer/debugger 不应拿到 web_search/web_fetch/浏览器工具，
# 否则 LLM 会把本地任务误判成需要联网搜索（如"清理目录"任务跑去 web_search）。
SUBAGENT_TOOL_EXCLUDE_PREFIXES: tuple[str, ...] = ("web_", "browser_")


class SubagentManager:
    """Stores subagent tasks now; can run them concurrently in a later task API."""

    def __init__(self):
        self._tasks: dict[str, SubagentTask] = {}
        self._config: Optional[AgentConfig] = None
        self._tools: list = []
        self._review_llm: Optional[ChatOpenAI] = None  # 审核子代理用独立模型
        self._graph_cache: dict[str, object] = {}  # agent_type -> 预构建的 React 图（LLM/tools 复用）
        # 当前批次任务列表（按 capsule_id 索引），供前端 SSE 轮询用
        self._current_batch: list[SubagentTask] = []
        # 主代理 user_id（configure 时由 main 注入）：子代理运行时按它读取
        # 主代理积累的经验模式注入 system 消息（P0-10）。
        self._user_id: str = "default"

    # 已完成任务的保留时长：只有 /subagents/tasks/{id} 查询会看（调试用）。
    # 跑完即永久攒在 _tasks 会内存无界增长，超过 TTL 的终态任务直接淘汰。
    _TASKS_TTL = 3600.0  # 秒（1 小时）

    def _prune_tasks(self) -> None:
        """清理已结束（done/error）且超过 TTL 的子代理任务，防 _tasks 无界增长。

        运行中（pending/running）任务永不淘汰；新注册时顺带清理一次（惰性，无后台循环）。
        """
        now = time.time()
        stale = [
            tid for tid, t in self._tasks.items()
            if t.status in ("done", "error") and (now - t.finished_at) > self._TASKS_TTL
        ]
        for tid in stale:
            self._tasks.pop(tid, None)

    def set_user(self, user_id: str) -> None:
        """同步主代理当前用户。子代理按它读取经验模式注入（P0-10）。

        user 切换由调用方负责同步：main.py 启动时 configure 传入，
        services/agent_service 每请求 set_user 后同步到这里（多用户场景）。
        """
        self._user_id = user_id or "default"

    def _learned_patterns_message(self, task: str) -> Optional["SystemMessage"]:
        """按当前任务生成经验注入 SystemMessage（P0-10：子代理拿不到主代理经验）。

        主代理建图时通过 _load_learned_patterns 注入经验，但子代理图是启动时
        预构建共享的，prompt 固定——主代理积累的 50 条踩坑经验子代理一条都不知道，
        白名单里的 recall_memory 还要子代理「主动想起来查」才会命中。

        这里在每次任务运行前按任务文本做轻量检索（复用 _memory_recall_block，
        失败静默返回 None），不改动共享 graph。返回 None 表示无可注入内容。
        """
        try:
            from agent_helpers import _memory_recall_block
            block = _memory_recall_block(task, self._user_id)
            if not block:
                return None
            return SystemMessage(
                content=block
                + "\n（以上是主代理从过往任务积累的相关经验，供参考；"
                + "如需完整经验可用 recall_memory 主动检索。）"
            )
        except Exception:
            return None  # 注入失败绝不阻塞子代理执行

    def configure_user(self, user_id: str) -> None:
        """兼容别名：main.py 启动时同步 user_id。"""
        self.set_user(user_id)

    def configure(self, config: AgentConfig, tools: list, review_llm=None, user_id: str = "default"):
        self._config = config
        self._review_llm = review_llm
        self.set_user(user_id)
        all_tools = [
            item for item in tools
            if getattr(item, "name", "") not in {"delegate_task", "delegate_tasks_parallel"}
        ]
        self._tools = all_tools
        # 为各子代理类型预过滤工具
        self._tools_by_type: dict[str, list] = {}
        for agent_type in SUBAGENT_PROMPTS:
            whitelist = SUBAGENT_TOOL_WHITELIST.get(agent_type)
            if whitelist is not None:
                self._tools_by_type[agent_type] = [
                    t for t in all_tools if getattr(t, "name", "") in whitelist
                ]
            else:
                # 默认全量，但排除联网类工具（web_/browser_ 前缀）：
                # 本地任务不需要联网，避免 coder/reviewer/debugger 误用搜索/浏览器
                self._tools_by_type[agent_type] = [
                    t for t in all_tools
                    if not getattr(t, "name", "").startswith(SUBAGENT_TOOL_EXCLUDE_PREFIXES)
                ]
        # 预构建各类型子代理的 React 图（LLM 实例 + prompt + 工具集一次成型），
        # 运行期所有任务共享同一 graph 并发 astream —— langgraph 每次调用独立 state，并发安全。
        # 这比之前每个任务新建 ChatOpenAI + create_react_agent 省掉重复建图开销，
        # 也是并行改造的前提：并发任务共享同一连接池，I/O 真正并行。
        # 预构建失败时静默降级（留 None，_run_agent 按需现建）——configure 的核心职责是工具过滤，
        # 不能被建图阻塞（如测试/异常配置下传占位 config）。
        self._graph_cache = {}
        for agent_type in SUBAGENT_PROMPTS:
            try:
                self._graph_cache[agent_type] = self._build_subagent_graph(agent_type)
            except Exception as exc:
                # 静默吞异常会让「子代理不可用」直到调用时才以误导性的「卡死」暴露（2026-11-29 事故）。
                # 记录 warning（含原始异常），运行期 _run_agent 现建失败也会如实回传。
                logger.warning("[子代理] 预构建 %s graph 失败: %s: %s", agent_type, type(exc).__name__, exc)
                self._graph_cache[agent_type] = None

    def _build_subagent_llm(self, agent_type: str):
        """构建单个子代理类型的 LLM 实例（reviewer 用审核模型，其余用主模型配置）。"""
        if agent_type == "reviewer" and self._review_llm is not None:
            return self._review_llm
        assert self._config is not None
        if self._config.base_url:
            host = urlparse(self._config.base_url).hostname
            if host:
                configure_host_resolution(host, self._config.api_host_ips)
        return ChatOpenAI(
            model=self._config.model,
            api_key=self._config.api_key or "sk-no-key-required",
            base_url=self._config.base_url or None,
            temperature=0,
            max_retries=self._config.api_max_retries,
            timeout=self._config.api_timeout_seconds,
        )

    def _build_subagent_prompt(self, agent_type: str) -> str:
        prompt = (
            f"{SUBAGENT_PROMPTS[agent_type]}\n\n"
            "你是主代理派发出的子代理。你的输出会返回给主代理整合。"
            "保持聚焦，不要假装可以调用不存在的并行/团队工具。"
            "如果需要修改文件，说明建议和风险；如果已调用工具完成修改，列出验证结果。\n"
        )
        if agent_type != "searcher":
            prompt += (
                "\n工具使用约束：你没有联网工具（web_search / web_fetch / 浏览器）可用，"
                "本地文件/代码/系统任务不需要联网。需要最新外部信息时，"
                "在最终输出中列出所需关键词，由主代理另行处理。\n"
            )
        return prompt

    def _build_subagent_graph(self, agent_type: str):
        llm = self._build_subagent_llm(agent_type)
        agent_tools = self._tools_by_type.get(agent_type, self._tools)
        return create_react_agent(
            llm, agent_tools, prompt=self._build_subagent_prompt(agent_type)
        )

    def list_agent_types(self) -> list[str]:
        return sorted(SUBAGENT_PROMPTS)

    def get_task(self, task_id: str) -> Optional[SubagentTask]:
        return self._tasks.get(task_id)

    def get_capsule_tool_events(self, capsule_id: int) -> list[dict]:
        """返回指定 capsule 已产生的结构化工具事件（tool_start/tool_end）。

        subagent_end 时由 agent_run 打包进 capsules 一起持久化到历史：
        子代理工具事件走 /subagent-progress 独立 SSE，不进主流事件流，
        若不在此打包，历史回放时子代理的工具调用与结果将全部丢失。
        """
        idx = capsule_id - 1
        if not (0 <= idx < len(self._current_batch)):
            return []
        task = self._current_batch[idx]
        lines, _ = task.get_logs_since(0)
        keys = ("event", "tool_id", "tool_name", "tool_args", "tool_output", "tool_status")
        return [
            {k: ln[k] for k in keys if k in ln}
            for ln in lines
            if ln.get("event") in ("tool_start", "tool_end")
        ]

    def get_capsule_logs(self, capsule_id: int) -> list[dict]:
        """返回指定 capsule 的文本日志（含 💭 thought / tool / done 等）。

        随 subagent_end 一起打包进主流事件流并持久化到历史，
        历史回放时前端据此重建子代理的思考过程。
        """
        idx = capsule_id - 1
        if not (0 <= idx < len(self._current_batch)):
            return []
        task = self._current_batch[idx]
        lines, _ = task.get_logs_since(0)
        return [
            {"ts": ln["ts"], "cat": ln["cat"], "text": ln["text"]}
            for ln in lines
            if ln.get("cat") in ("ai", "tool", "done", "error", "info")
        ]

    def get_progress_logs(self, capsule_id: int) -> tuple[list[dict], int, bool]:
        """获取指定 capsule 的增量日志。返回 (新日志行, 总行数, 是否已完成)。

        注意：当 _current_batch 尚未设置时，返回 done=False 让 EventSource 继续轮询。
        一旦 delegate_tasks_parallel 创建了 items 并调用 start_batch，日志就能正常推送。
        若 60 秒内 batch 仍未设置，自动断开避免泄漏。
        """
        idx = capsule_id - 1  # capsule_id 从 1 开始
        if 0 <= idx < len(self._current_batch):
            task = self._current_batch[idx]
            lines, total = task.get_logs_since(0)
            done = task.status in ("done", "error")
            return lines, total, done
        # batch 尚未设置（时序：前端 EventSource 比 tool 执行更快）
        # 返回 done=False 让 SSE generator 继续轮询，不自闭
        return [], 0, False

    def start_batch(self, tasks: list[SubagentTask]) -> None:
        self._current_batch = tasks

    def clear_batch(self) -> None:
        self._current_batch = []

    async def run_sync(self, task: str, agent_type: str = "coder", context: str = "", wall_timeout: float = 180.0, idle_timeout: float = 60.0, item: Optional[SubagentTask] = None) -> SubagentTask:
        if not self._config:
            raise RuntimeError("SubagentManager 尚未初始化")
        agent_type = agent_type if agent_type in SUBAGENT_PROMPTS else "coder"
        # ponytail: 支持复用外部传入的 item（前端 SSE 轮询依赖 _current_batch 里的同一对象）——
        # 之前 run_sync 总是内部 new 一个新 SubagentTask，导致 batch 里预创建的 item 永远拿不到
        # 执行期间的 append_log（只有初始"队列中，等待执行..."），前端子代理卡片一直显示等待中。
        if item is None:
            item = SubagentTask(
                id=f"subagent-{uuid.uuid4().hex[:12]}",
                agent_type=agent_type,
                task=task,
                context=context,
            )
            self._prune_tasks()  # 惰性清理过期终态任务
            self._tasks[item.id] = item
        else:
            item.agent_type = agent_type
            item.task = task
            item.context = context
            if item.id not in self._tasks:
                self._prune_tasks()
                self._tasks[item.id] = item
        item.status = "running"
        item.started_at = time.time()
        # 最后一个日志时间戳，用于检测 idle timeout
        item._last_log_ts = time.time()
        # 包装 append_log 记录活跃时间（透传结构化 extra 字段）
        _orig_append = item.append_log
        def _tracked_append_log(text: str, cat: str = "info", **extra) -> None:
            item._last_log_ts = time.time()
            _orig_append(text, cat, **extra)
        item.append_log = _tracked_append_log  # type: ignore[method-assign]

        # 启动 idle 监视后台任务。用独立的标志位区分「idle 判定卡死」与「_run_agent 自身异常」：
        # 之前靠 item.status=="running" 猜，_run_agent 内部抛异常（如模型 404）时 status 也还是
        # running，导致真实异常被误报成「长时间无新日志（0s）」——错误信息完全丢失（2026-11-29 事故）。
        idle_killed: list[float] = []
        async def _idle_watcher():
            while item.status == "running":
                await asyncio.sleep(5)
                idle = time.time() - item._last_log_ts
                if idle > idle_timeout:
                    idle_killed.append(idle)
                    item.append_log(
                        f"❌ 长时间无新日志（{idle:.0f}s），判定为卡死，强制结束",
                        "error",
                    )
                    raise asyncio.CancelledError(f"idle timeout {idle:.0f}s")
        watcher = asyncio.create_task(_idle_watcher())
        try:
            item.result = await asyncio.wait_for(
                self._run_agent(item),
                timeout=wall_timeout,
            )
            item.status = "done"
        except asyncio.TimeoutError:
            elapsed = time.time() - item.started_at
            item.error = f"超时（{elapsed:.1f}s）"
            item.status = "error"
            item.result = (
                f"❌ 子代理执行超时（{elapsed:.1f}s）。\n"
                f"可能是 search 源响应慢或模型端排队。可以缩小任务范围或换个网络环境重试。"
            )
            item.append_log(f"❌ 子代理整体超时（{elapsed:.1f}s，预算 {wall_timeout}s）", "error")
        except asyncio.CancelledError:
            # 只有 idle watcher 真正标记过才算卡死；其余 CancelledError（外部取消/上游断开）
            # 不能套用「卡死」话术。
            if idle_killed:
                idle = idle_killed[0]
                item.error = f"长时间无活动（{idle:.0f}s）"
                item.status = "error"
                item.result = (
                    f"❌ 子代理长时间无新日志（{idle:.0f}s），判定为卡死。\n"
                    f"通常是 search 源不可达或模型端无响应。可以降低搜索并发或换个网络重试。"
                )
            else:
                item.error = "任务被取消"
                item.status = "error"
                item.result = "❌ 子代理任务被取消"
        except Exception as exc:
            # _run_agent 自身异常（模型 404 / 网络错误 / 建图失败等）：
            # 如实回传原始类型和信息，不再误报成「卡死」。异常详情同时写入日志便于排查。
            item.error = f"{type(exc).__name__}: {exc}"
            item.status = "error"
            item.result = f"❌ 子代理执行失败：{item.error}"
            item.append_log(f"❌ 执行失败: {item.error}", "error")
        finally:
            watcher.cancel()
            try:
                await watcher
            except (asyncio.CancelledError, Exception):
                pass
            item.finished_at = time.time()
        return item

    async def _run_agent(self, item: SubagentTask) -> str:
        graph = self._graph_cache.get(item.agent_type)
        if graph is None:
            # ponytail: 兜底 —— 若 configure 未构建（如测试直接改 _config），按需现建
            graph = self._build_subagent_graph(item.agent_type)
        message = item.task
        if item.context:
            message = f"上下文：\n{item.context}\n\n任务：\n{item.task}"
        item.append_log(f"开始执行 {item.agent_type} 子代理任务...")
        item.append_log(f"任务: {message[:200]}")

        # ── P0-10：运行时注入主代理积累的相关经验 ──
        # 共享 graph 的 prompt 在启动时固定，无法像主代理那样建图时注入；
        # 改为每任务运行前按任务文本检索经验，拼进首条消息（失败/无命中静默跳过）。
        input_msgs = []
        try:
            _exp_msg = self._learned_patterns_message(item.task)
            if _exp_msg is not None:
                input_msgs.append(_exp_msg)
                item.append_log("📚 已注入主代理相关经验")
        except Exception:
            pass
        input_msgs.append(HumanMessage(content=message))

        final_text = ""
        started_ids: set = set()   # 已发出 tool_start 的工具调用 id
        ended_ids: set = set()     # 已发出 tool_end 的工具调用 id
        _prev_ai_content = ""      # 上一轮 AI 内容（values 模式会重复返回，用来去重）
        try:
            async for chunk in graph.astream(
                {"messages": input_msgs},
                {"recursion_limit": max(1, int(self._config.recursion_limit or 60))},
                stream_mode="values",
            ):
                msgs = chunk.get("messages", [])
                if not msgs:
                    continue
                # 结构化工具事件（前端据此渲染工具卡片）
                for ev in _collect_tool_events(msgs, started_ids, ended_ids):
                    if ev["event"] == "tool_start":
                        item.append_log(
                            f"调用工具: {ev['name']}",
                            "tool",
                            event="tool_start",
                            tool_id=ev["id"],
                            tool_name=ev["name"],
                            tool_args=ev["args"],
                        )
                    else:
                        item.append_log(
                            f"工具完成: {ev['name']}",
                            "tool",
                            event="tool_end",
                            tool_id=ev["id"],
                            tool_name=ev["name"],
                            tool_output=ev["output"],
                            tool_status=ev["status"],
                        )
                last = msgs[-1]
                msg_type = getattr(last, "type", "")
                if msg_type == "ai":
                    content = getattr(last, "content", "") or ""
                    # stream_mode="values" 每轮返回完整 messages，last.ai.content 经常与上轮相同；
                    # 只有内容真正变化时才记一条 thought 日志，避免前端重复显示 💭。
                    if content and content != _prev_ai_content:
                        item.append_log(f"💭 {content[:300]}", "ai")
                        _prev_ai_content = content
                    final_text = content  # 实时记录最后一条 AI 回复
            # 流结束后从最后一条 AI 消息取完整输出（可能比 stream 逐条更长）
            msgs_final = chunk.get("messages", [])
            for msg in reversed(msgs_final):
                if getattr(msg, "type", "") == "ai" and getattr(msg, "content", ""):
                    final_text = msg.content
                    break
        except Exception as exc:
            item.append_log(f"❌ 执行出错: {exc}", "error")
            raise
        finally:
            if not final_text:
                final_text = "（子代理未产生输出）"
            item.append_log(f"✅ {item.agent_type} 完成", "done")
        return final_text


manager = SubagentManager()


def _collect_tool_events(msgs, started: set, ended: set) -> list[dict]:
    """从一条 values 状态（完整 messages 列表）中提取新增的工具事件。

    stream_mode="values" 每轮返回完整消息列表，重复遍历需去重：
    - AI 消息里的 tool_calls（含 name/args/id）→ tool_start 事件
    - Tool 消息（含 tool_call_id/content/name）→ tool_end 事件
    返回事件列表（纯函数，便于单测）。
    """
    events: list[dict] = []
    for msg in msgs:
        msg_type = getattr(msg, "type", "")
        if msg_type == "ai":
            for tc in getattr(msg, "tool_calls", None) or []:
                tid = tc.get("id")
                if not tid or tid in started:
                    continue
                started.add(tid)
                events.append({
                    "event": "tool_start",
                    "id": tid,
                    "name": tc.get("name", "unknown"),
                    "args": tc.get("args") or {},
                })
        elif msg_type == "tool":
            tid = getattr(msg, "tool_call_id", "")
            if not tid or tid in ended or tid not in started:
                continue
            ended.add(tid)
            events.append({
                "event": "tool_end",
                "id": tid,
                "name": getattr(msg, "name", "unknown"),
                "output": getattr(msg, "content", ""),
                "status": getattr(msg, "status", "success"),
            })
    return events


def _run_coro_in_thread(coro, timeout: float = 60.0):
    result = {}
    # 子代理跑在独立线程里，默认拿不到调用方线程的 ContextVar（工作区/当前用户）。
    # 在这里复制调用方 context 并在新线程里执行，子代理工具才会读到同一工作区与用户。
    ctx = contextvars.copy_context()

    def runner():
        try:
            result["value"] = ctx.run(asyncio.run, coro)
        except Exception as exc:
            result["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    if thread.is_alive():
        raise TimeoutError(f"子代理执行超过 {timeout}s")
    if "error" in result:
        raise result["error"]
    return result.get("value")


@tool
def delegate_task(task: str, agent_type: str = "coder", context: str = "") -> str:
    """把一个子任务委派给子代理执行并同步等待结果。agent_type 可选 coder、reviewer、debugger、analysis、searcher。

    选型提示：本地文件/代码/系统任务用 coder（无联网工具）；分析探索/可行性研究用 analysis（只读探查，不改代码）；
    需要联网检索最新信息用 searcher（仅 web_search/web_fetch）。
    """
    if agent_type not in SUBAGENT_PROMPTS:
        agent_type = "coder"
    # ponytail: 单发子代理也走 start_batch，让 /subagent-progress SSE 能读到日志。
    # 之前 delegate_task 从不设置 _current_batch，前端轮询永远返回空 → 胶囊无任何实时日志。
    item = SubagentTask(
        id=f"subagent-{uuid.uuid4().hex[:12]}",
        agent_type=agent_type,
        task=task,
        context=context,
    )
    item.append_log("队列中，等待执行...")
    manager._prune_tasks()  # 惰性清理过期终态任务
    manager._tasks[item.id] = item
    manager.start_batch([item])
    # timeout 与并行路径一致（200s）：单发子代理常见跑 2~3 分钟，默认 60s 会误杀
    item = _run_coro_in_thread(
        manager.run_sync(task=task, agent_type=agent_type, context=context, item=item),
        timeout=200.0,
    )
    return (
        f"子代理任务 {item.id} [{item.agent_type}] 状态：{item.status}\n\n"
        f"{item.result or item.error}"
    )


async def _run_all_parallel(items: list[SubagentTask]) -> list[SubagentTask]:
    """在一个事件循环里并发执行全部子代理任务。

    与旧的 ThreadPoolExecutor + 每任务独立线程/asyncio.run 不同：
    所有任务共享同一批预构建 graph（LLM 连接池），在单个事件循环里 gather，
    HTTP 请求真正同时发出（I/O 并发），不再有每任务一个线程 + 一个事件循环的重复开销。
    每个任务仍保留各自 run_sync 内的 wall_timeout(180s)/idle_timeout(60s) 保护。
    """
    # return_exceptions=True：run_sync 内部已把异常转成 item.status="error"，
    # 正常不会向上抛；此参数是防御——若未来某分支漏吞异常（如 item 创建阶段
    # 出错而 run_sync 未接住），gather 也不会因单个任务异常取消整批、丢弃其它
    # 成功结果。异常项统一替换回对应 item，让调用方照常按 item.status 判断。
    results = await asyncio.gather(
        *(
            manager.run_sync(
                task=item.task,
                agent_type=item.agent_type,
                context=item.context,
                wall_timeout=180.0,
                idle_timeout=60.0,
                item=item,  # 复用 batch item：日志/状态写入同一对象，前端 SSE 才能实时读到
            )
            for item in items
        ),
        return_exceptions=True,
    )
    out: list[SubagentTask] = []
    for it, res in zip(items, results):
        if isinstance(res, BaseException):
            # 防御兜底：run_sync 漏掉的异常在此兜住，保证每任务都有终态
            if it.status not in ("done", "error"):
                it.status = "error"
                it.error = f"{type(res).__name__}: {res}"
                it.result = f"❌ 子代理执行失败：{it.error}"
                it.append_log(f"❌ 子代理执行失败: {it.error}", "error")
            out.append(it)
            continue
        out.append(res)
    return out


@tool
def delegate_tasks_parallel(tasks_json: str) -> str:
    """并行派发多个独立子任务。tasks_json 是一个 JSON 数组，每个元素包含 task/agent_type/context 字段。
    适用于多个任务之间没有文件或数据依赖的场景。同一时间最多并行 4 个子代理。

    选型提示：本地文件/代码/系统任务用 coder（无联网工具）；分析探索/可行性研究用 analysis（只读探查，不改代码）；
    需要联网检索最新信息用 searcher（仅 web_search/web_fetch）。"""
    try:
        tasks = json.loads(tasks_json)
    except (json.JSONDecodeError, TypeError) as e:
        return f"❌ 参数解析失败: {e}，需要传入 JSON 数组字符串"

    if not isinstance(tasks, list) or len(tasks) == 0:
        return "❌ 需要至少一个任务"

    # 预创建所有任务，注册到 manager 供前端 SSE 轮询
    manager._prune_tasks()  # 惰性清理过期终态任务
    items = []
    for i, t in enumerate(tasks[:4]):
        agent_type = t.get("agent_type", "coder") if isinstance(t, dict) else "coder"
        if agent_type not in SUBAGENT_PROMPTS:
            agent_type = "coder"
        item = SubagentTask(
            id=f"subagent-{uuid.uuid4().hex[:12]}",
            agent_type=agent_type,
            task=t.get("task", "") if isinstance(t, dict) else str(t),
            context=t.get("context", "") if isinstance(t, dict) else "",
        )
        item.append_log(f"队列中，等待执行...")
        items.append(item)
        manager._tasks[item.id] = item

    manager.start_batch(items)

    # 真正并发：单线程单事件循环里 gather 全部任务（见 _run_all_parallel）。
    # 相比旧的 ThreadPoolExecutor(max_workers=2) + 任务间 sleep(1) 错峰：
    #  - 最多 4 个任务同时发出 HTTP 请求（入口 tasks[:4] 已截断），I/O 并行
    #  - 不再有每任务一个线程 + 一个事件循环的重复开销
    #  - 若整体超时（200s），结果以各自 item.status 为准（线程 daemon 后台收尾）
    results = []
    errors = []
    completed = items  # 默认用原 items：整体超时/异常时 done_count 自然为 0
    try:
        completed = _run_coro_in_thread(_run_all_parallel(items), timeout=200.0)
        for item in completed:
            results.append(
                f"任务 {item.id} [{item.agent_type}] 状态：{item.status}\n\n"
                f"{item.result or item.error}"
            )
    except TimeoutError as exc:
        errors.append(f"并行批次整体超时: {exc}")
    except Exception as exc:
        errors.append(f"并行批次失败: {type(exc).__name__}: {exc}")

    # ponytail: 这里【不能】 clear_batch —— on_tool_end 回调发生在工具返回之后，
    # 它要靠 _current_batch 读回子代理日志/工具事件打包进 subagent_end 持久化。
    # 提前清空会导致历史回放时 cap.logs/cap.tools 全为空。清理时机改由
    # agent_run.on_tool_end 打包完 subagent_end 事件后统一调用 manager.clear_batch()。
    # ponytail: 成功数按真实 status=="done" 统计，不能用 len(results)——
    # 它是「返回了终态的 item 数」，含 error 项，会让「3 个全失败」显示成「3/3 成功」（2026-11-29 事故）。
    # 分母用实际派发的任务数（tasks 可能被截断到 4）。
    done_count = sum(1 for it in completed if it.status == "done") if not errors else 0
    parts = [f"✅ 并行子代理执行完成（{done_count}/{len(items)} 成功）\n"]
    if results:
        parts.append("\n---\n".join(results))
    if errors:
        parts.append(f"\n\n❌ 失败任务：\n" + "\n".join(errors))
    return "\n".join(parts)


TOOLS = [delegate_task, delegate_tasks_parallel]
