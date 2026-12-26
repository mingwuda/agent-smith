"""DesktopAgent 混入：构造 / 配置 / 模型与图构建。"""
import asyncio
import contextvars
import json
import os
import re
import socket
import time
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncGenerator, Optional
from urllib.parse import urlparse

from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver

from config import AgentConfig, normalize_reasoning_effort
from context_manager import (
    checkpoint_replacement,
    compact_messages,
    compaction_threshold_tokens,
    estimate_message_tokens,
    estimate_messages_tokens,
    should_compact,
)
from logger import get_logger
from memory.local_memory import set_current_user
from monitoring.usage_tracker import get_tracker, UsageTracker
from network_resolver import configure_host_resolution
from skills.registry import get_registry, SkillRegistry
from agent_helpers import *  # noqa: F401,F403
from agent_helpers import _on_llm_idle_retry  # import * 不导入下划线名
from agent_helpers import (
    _make_early_stop_post_hook,
    _make_inbox_pre_hook,
    _make_todo_guard_post_hook,
)  # import * 不导入下划线名

logger = get_logger(__name__)

def _dynamic_datetime_block(now: datetime) -> str:
    """生成「当前日期与时间」块（每次 LLM 调用时由 _volatile_prompt_block 现算现注入）。

    这块内容必须每轮反映真实时间。P0-1：日期不再固化进 system prompt——
    固化会让图缓存键带上日期，跨天即整图重建并使 provider prefix cache 全失效。
    改为每次 LLM 调用边界动态生成，图与静态提示保持字节稳定。
    """
    return (
        "## 当前日期与时间\n"
        + f"- 当前日期：{now.date().isoformat()}\n"
        + f"- 当前时间：{now.strftime('%Y-%m-%d %H:%M:%S %Z%z')}\n"
        + "- 遇到\u201c今天/昨日/今年/最新/current/latest/recent\u201d等相对时间时，必须以这里的日期为准。\n"
    )



def _make_volatile_prompt(agent: "AgentInitMixin"):
    """构造 create_react_agent 的 prompt callable（P0-1 提示词缓存拆分的核心）。

    旧实现把「当前日期 + 学习经验/踩坑/Case」拼进静态 system prompt，且
    create_react_agent(prompt=str) 只在建图时求值一次 → 图缓存键被迫带上
    (today, mem_version)：每写一条记忆或跨天，整图重建，provider 的
    prefix cache（system prompt + 历史消息前缀）全部失效。

    拆分后：
    - 静态部分（_build_system_prompt，字节稳定）仍作为图内常量，是缓存前缀；
    - 易变部分（日期、经验）每次 LLM 调用边界现算，作为第二个 SystemMessage
      拼在静态块之后。Anthropic 路径相邻 SystemMessage 会被 langchain 合并成
      一个 system（静态文本块在前）——前缀命中不受影响；OpenAI 路径原生支持
      多条 system。
    - 图缓存键退回 (user_id, scene)：记忆写入不再触发重建，新经验随下一次
      LLM 调用即生效（比旧机制更快且零成本）。

    callable 签名 (state)：langgraph 的 prompt runnable 每次进 LLM 节点都会
    以当前 state 调用它（返回 [SystemMessage...] + state.messages）。
    """
    def _prompt(state):
        try:
            now = datetime.now().astimezone()
            volatile = agent._volatile_prompt_block(now)
        except Exception:
            volatile = ""  # 易变块失败不阻塞主流程，静态提示兜底
        msgs = state["messages"] if isinstance(state, dict) else state.messages
        if volatile:
            return [
                SystemMessage(content=agent._static_prompt),
                SystemMessage(content=volatile),
            ] + msgs
        return [SystemMessage(content=agent._static_prompt)] + msgs

    return _prompt


def _model_owner(config, model: str) -> str:
    """返回唯一配置了该模型的 provider id；无主或歧义（多个 provider 都有）时返回 ""。"""
    owners = [
        pid for pid, p in (config.providers or {}).items()
        if isinstance(p, dict) and model in (p.get("models") or [])
    ]
    return owners[0] if len(owners) == 1 else ""


def resolve_provider_config(config, model_override: str = "", provider_override: str = ""):
    """根据可选的 provider 覆盖解析本次 LLM 调用的有效参数。

    不修改 config（active_provider 保持不变），仅用于本次请求临时选用指定 provider。
    返回 (provider_id, model, api_key, base_url, is_anthropic)。
    """
    providers = config.providers or {}
    pid = provider_override or config.active_provider
    prov = providers.get(pid)
    if not isinstance(prov, dict):
        prov = {}
    # 模型级选择（provider + model 两个独立参数）可能给出不一致的组合：前端可能保留了
    # 已被移除/改属的模型，调用方也可能只传 model。若直接拼成"该 provider 的 base_url +
    # 别人的 model"，上游只会回 400（如 deepseek 网关收到 hy4flash-free），且错误对用户
    # 完全不可读。这里在入口把组合纠正为自洽的一对：
    #   1) 该模型唯一归属另一个 provider → 跟随模型切换 provider（用户意图明确）
    #   2) 否则回落该 provider 的默认模型（不改变 provider）
    if model_override:
        owned = (prov.get("models") or [])
        if model_override not in owned and model_override != prov.get("model"):
            owner = _model_owner(config, model_override)
            if owner and owner != pid:
                logger.warning(
                    "[provider] 模型 %s 不属于 %s，按其归属自动改用 provider=%s",
                    model_override, pid or "(空)", owner,
                )
                pid, prov = owner, providers[owner]
            else:
                fallback = prov.get("model") or config.model
                logger.warning(
                    "[provider] 模型 %s 不属于 %s，回落默认模型 %s",
                    model_override, pid or "(空)", fallback,
                )
                model_override = ""
    is_anthropic = (pid == "anthropic")
    model = model_override or prov.get("model") or config.model
    api_key = prov.get("api_key") or config.api_key or "sk-no-key-required"
    base_url = prov.get("base_url") or ""
    return pid, model, api_key, base_url, is_anthropic


def build_llm(config, model_override: str = "", provider_override: str = "",
              reasoning_effort: str = "", timeout: Optional[float] = None):
    """按 provider/model/reasoning_effort 构建 LLM（主对话、压缩摘要、提交信息共用）。"""
    pid, model, api_key, base_url, is_anthropic = resolve_provider_config(
        config, model_override, provider_override
    )
    # P2 修复（2026-12-14）：单轮输出上限。ChatOpenAI 的 max_tokens 默认是 None（无上限），
    # 实测长上下文下模型会「无限输出」（单轮 6204 tok / chunk 破万、单轮 300s+），
    # 且 400 秒看门狗看不到空闲永不触发，用户侧表现为「卡住」。
    # 这里显式下发上限，由上游 finish_reason=length 正常收尾（不会丢数据，只是截断点更早）。
    max_out = int(getattr(config, "llm_max_output_tokens", 0) or 0)
    kwargs = {
        "model": model,
        "api_key": api_key,
        "temperature": 0,
        "max_retries": config.api_max_retries,
        "timeout": timeout if timeout is not None else config.api_timeout_seconds,
    }
    if max_out > 0:
        kwargs["max_tokens"] = max_out
    if base_url:
        kwargs["base_url"] = base_url
        host = urlparse(base_url).hostname
        if host:
            configure_host_resolution(host, config.api_host_ips)
    reasoning_effort = normalize_reasoning_effort(reasoning_effort) or normalize_reasoning_effort(
        getattr(config, "reasoning_effort", "")
    )
    if reasoning_effort:
        kwargs["reasoning"] = {"effort": reasoning_effort}
    if is_anthropic:
        anthropic_kwargs = {
            "model": model,
            "api_key": api_key,
            "base_url": base_url or None,
            "temperature": kwargs["temperature"],
            "max_retries": kwargs["max_retries"],
            "timeout": kwargs["timeout"],
        }
        if max_out > 0:
            anthropic_kwargs["max_tokens"] = max_out
        return ChatAnthropic(**anthropic_kwargs)
    return ChatOpenAI(**kwargs)


class AgentInitMixin:
    def __init__(self, config: AgentConfig):
        self.config = config
        self.llm = self._build_llm()
        self.review_llm = self._build_review_llm()  # 审核模型（可选）
        self.memory = MemorySaver()
        self._user_id = "default"
        self._tracker: UsageTracker = get_tracker(self._user_id)
        self.registry: SkillRegistry = get_registry()
        self.tools: list = []  # 由外部设置
        self._thread_id = "default"
        # 图缓存按 (user_id, scene) 分键：system prompt 与 inbox pre_hook 闭包都固化了
        # user_id，单例缓存跨用户复用会串味（A 用户经验进 B 用户 prompt、实时注入静默失效）。
        self._graphs: dict[tuple[str, str], object] = {}
        self._current_workspace = ""  # 当前会话/项目实际工作目录，用于动态修正系统提示
        self._hydrated_threads: set[str] = set()
        self._ctx_token_sizes: dict[str, int] = {}  # run_id(12位) -> 真实上下文 token 估算，用于 LLM_END 对比网关虚高
        self._agents_md_cache = ""
        self._agents_md_mtime = 0.0
        self._agents_md_path = ""  # 当前缓存的 AGENTS.md 路径（工作区切换时失效）


    def set_user(self, user_id: str):
        """切换当前用户"""
        self._user_id = user_id
        set_current_user(user_id)
        self._tracker = get_tracker(user_id)
        # 同步文件工具的用户上下文（用于工作区外授权校验）
        try:
            from tools.file_tools import set_current_user as _set_ft_user
            _set_ft_user(user_id)
        except Exception:
            pass
        # 同步 shell 工具的用户上下文（用于高危命令确认按用户隔离）
        try:
            from tools.shell_tools import set_current_user as _set_st_user
            _set_st_user(user_id)
        except Exception:
            pass


    def set_workspace(self, ws: str):
        """设置当前会话/项目的实际工作目录。

        当工作目录发生变化时，使缓存的 graph（含系统提示）失效，
        下次 run 会重建并注入正确的工作区路径，避免 LLM 始终按
        硬编码的 ~/agent_workspace 去找目录。
        """
        ws = str(ws or "").strip()
        if ws and ws != self._current_workspace:
            self._current_workspace = ws
            self._graphs.clear()  # 系统提示含工作区路径 → 所有用户的场景图一并失效
        elif not ws and self._current_workspace:
            # 回落到默认配置工作区
            self._current_workspace = ""
            self._graphs.clear()


    def user_id(self) -> str:
        return self._user_id


    def tracker(self) -> UsageTracker:
        return self._tracker


    def set_tools(self, tools: list):
        self.tools = tools
        self._rebuild_graph()
        self._graphs.clear()  # 工具集变化 → 所有用户的图缓存全部失效


    def _model_owner(self, model: str) -> str:
        """返回唯一配置了该模型的 provider id；无主或歧义（多个 provider 都有）时返回 ""。"""
        return _model_owner(self.config, model)

    def _resolve_provider_config(self, model_override: str = "", provider_override: str = ""):
        return resolve_provider_config(self.config, model_override, provider_override)

    def _build_llm(self, model_override: str = "", provider_override: str = "", reasoning_effort: str = ""):
        return build_llm(self.config, model_override, provider_override, reasoning_effort)


    def _build_review_llm(self):
        """构建审核模型 LLM 实例（从 review_provider_id 配置）。"""
        pid = (self.config.review_provider_id or "").strip()
        if not pid or pid not in self.config.providers:
            return None
        prov = self.config.providers[pid]
        model = (self.config.review_model or "").strip() or prov.get("model", "")
        api_key = prov.get("api_key", "") or ""
        base_url = prov.get("base_url", "") or ""
        if not model:
            return None
        reasoning_effort = (getattr(self.config, "reasoning_effort", "") or "").strip().lower()
        reasoning_kwargs = {"reasoning": {"effort": reasoning_effort}} if reasoning_effort else {}
        if pid == "anthropic":
            return ChatAnthropic(
                model=model,
                api_key=api_key,
                base_url=base_url or None,
                temperature=0,
                max_retries=self.config.api_max_retries,
                timeout=self.config.api_timeout_seconds,
            )
        return ChatOpenAI(
            model=model,
            api_key=api_key or "sk-no-key-required",
            base_url=base_url or None,
            temperature=0,
            max_retries=self.config.api_max_retries,
            timeout=self.config.api_timeout_seconds,
            **reasoning_kwargs,
        )


    def _create_graph(self, model_override: str = "", provider_override: str = "", scene: str = "",
                      reasoning_effort: str = ""):
        llm = self._build_llm(model_override, provider_override, reasoning_effort)
        # P0-1：静态提示建图时求值一次并固化为字节稳定常量；日期/经验改由
        # _make_volatile_prompt 的 prompt callable 在每次 LLM 调用边界现算注入。
        self._static_prompt = self._build_system_prompt()
        # 包裹「首 token 空闲看门狗 + 仅重发 LLM 调用」的健壮层：
        # 模型卡住时快速失败并重试，不动已执行的工具，也不重跑整轮。
        llm = RetryableLLM(
            llm,
            idle_timeout=self.config.llm_idle_timeout_seconds,
            max_idle_retries=self.config.llm_idle_max_retries,
            on_retry=_on_llm_idle_retry,
            # 限流(429)：不立即抛，固定等待后重试本次 LLM 调用（通过 on_retry → SSE 告知前端）
            rate_limit_wait=getattr(self.config, "llm_rate_limit_wait_seconds", 30.0),
            max_rate_limit_retries=getattr(self.config, "llm_rate_limit_max_retries", 3),
            # 上下文超长(context-overflow)：运行层注入压缩 handler 后，压缩 checkpoint 再重试
            max_overflow_retries=getattr(self.config, "llm_context_overflow_retries", 1),
        )
        # —— 实时干预（next_step 桶）注入钩子：每次进 LLM 节点前取走待办消息 ——
        # create_react_agent 原生 pre_model_hook 在每个「LLM 调用边界」前触发，正好满足
        # 「只在 LLM 调用边界注入、不打断正在执行的工具」的语义。返回 messages 追加进 agent 输入，
        # 仅当本轮有待注入消息时才活动（claim 后为空即原样返回，无额外内容、零行为变化）。
        pre_hook = _make_inbox_pre_hook(self._user_id)
        # —— 任务清单收尾守卫（Stop hook）：模型准备结束但 todo 未收尾时提醒一次并续跑 ——
        # post_model_hook 在每次模型输出后触发；返回 Command(goto="agent") 可让模型再走一轮，
        # 正好用来「拦住 3/4 完成的收尾」。关闭开关即完全不装，图行为与旧版一致。
        _todo_hook = (
            _make_todo_guard_post_hook()
            if getattr(self.config, "enable_todo_guard", True)
            else None
        )
        # 行动预告式早停守卫：与 todo guard 共用一个 post_model_hook 插槽，
        # 谁先拦下就用谁的 Command（todo 未收尾优先，避免两边同轮拉扯）。
        _early_stop_hook = _make_early_stop_post_hook()

        def post_hook(state, runtime=None, config=None):
            for _h in (_todo_hook, _early_stop_hook):
                if _h is None:
                    continue
                _cmd = _h(state, runtime=runtime, config=config)
                if _cmd is not None:
                    return _cmd
            return None
        # —— 场景化工具过滤：命中场景时只把白名单工具暴露给 LLM ——
        # ponytail: create_react_agent 的 tools 参数同时用于 bind_tools 和 ToolNode
        # （langgraph L286/L309），无法只过滤 bind 保留全量执行。取舍：被隐藏的工具
        # 若被幻觉调用，ToolNode 会返回「not a valid tool」错误消息，模型看到后可
        # 自行纠正——这正是 Claude Code deny rule 的语义，可接受。
        # 未命中场景（scene=""）→ 全量工具，行为与旧版完全一致。
        graph_tools = self.tools
        if scene:
            from agent_helpers import filter_tools_for_scene
            graph_tools = filter_tools_for_scene(self.tools, scene)
        return create_react_agent(
            llm,
            graph_tools,
            prompt=_make_volatile_prompt(self),
            checkpointer=self.memory,
            pre_model_hook=pre_hook,
            post_model_hook=post_hook,
        )


    def _build_system_prompt(self) -> str:
        # P0-1：这是「静态提示」——建图时求值一次、图存活期间字节不变，作为
        # provider prefix cache 的锚点。日期块与学习经验（易变内容）已移出，
        # 由 _make_volatile_prompt 的 prompt callable 在每次 LLM 调用时注入。
        # 动态修正系统提示中的工作区路径：用当前实际工作目录替换硬编码的
        # ~/agent_workspace（否则 LLM 始终认为工作区在固定目录，可能跑错目录）
        ws = self._current_workspace or self.config.workspace
        prompt_base = self.config.system_prompt.replace(
            str(Path.home() / "agent_workspace"), ws
        )
        prompt = (
            prompt_base
            + "\n\n"
            + "## 推理策略\n"
            + "- 复杂任务先分解为可验证的子任务，再列出执行计划（用 manage_todo 工具维护）。\n"
            # ponytail: 2026-12-15 agnes-3.0-flash 多次只输出「我先查一下…」「让我…」这类
            # 开场白就 finish=stop、零工具调用，用户得手动回「继续」。此处显式禁止该行为，
            # 不动截断检测/自动续跑（那会和「用户本就想停」冲突）。
            + "- 不要只输出一句「我将…」「我先…」「让我…」之类的打算就结束回复。"
            + "要么立刻调用工具执行，要么给出完整的最终结论；正文里不要只有行动预告。\n"
            # 「每步检查结果」已在 system.md 工作规范·任务执行第 3 条，此处不重复。
            + "- 如果连续 2 次工具调用未取得实质进展，停下来重新评估策略，不要盲目重试。\n"
            + "- 优先利用「从过往任务中学到的经验」避免已知陷阱，不要重复踩坑。\n"
            # ponytail: 原「长任务异步」「ask_user 征询」两段已删除（~696 tok/轮）。
            # 理由：run_shell 超时转后台时返回值已逐条列出跟进工具（shell_tools.py L593-604），
            # ask_user 工具 docstring 已完整覆盖使用场景/参数/阻塞语义（ask_user_tools.py L200-215）。
            # 静态 prompt 是重复信息，且工具描述在真正需要时随工具 schema 常驻——删掉零信息损失。
        )

        # ── 注入当前工作区目录下的 AGENTS.md（仅当工作区恰为项目仓库/目录时注入，带缓存）──
        # 原实现固定注入本仓库根的 AGENTS.md，导致普通会话（如微信日常问答）也背上
        # ponytail 开发规范（~2.8KB）。改为按当前工作区查找：只有工作区目录下存在
        # AGENTS.md（即用户正在操作该仓库）才注入，其余会话不再携带，节省每轮 token。
        try:
            agents_md_path = Path(ws) / "AGENTS.md"
            if agents_md_path.exists() and agents_md_path.is_file():
                key = str(agents_md_path)
                mtime = agents_md_path.stat().st_mtime
                if (self._agents_md_path == key
                        and self._agents_md_cache
                        and self._agents_md_mtime == mtime):
                    agents_content = self._agents_md_cache
                else:
                    agents_content = agents_md_path.read_text(encoding="utf-8").strip()
                    if agents_content:
                        self._agents_md_cache = agents_content
                        self._agents_md_mtime = mtime
                        self._agents_md_path = key
                if agents_content:
                    prompt += "\n\n" + agents_content
        except Exception:
            pass

        skill_block = self.registry.generate_prompt_block()
        if skill_block:
            prompt += skill_block

        return prompt


    def _volatile_prompt_block(self, now: datetime) -> str:
        """易变提示块：每次 LLM 调用边界由 prompt callable 现算（P0-1）。

        内容 = 日期时间块 + 学习经验/踩坑/Case。它们以前固化在 system prompt，
        迫使图缓存键带 (today, mem_version)；现在每次调用现读现拼，图与静态
        提示保持稳定，provider prefix cache 不会因记忆写入或跨天而失效。

        ponytail: 每次 LLM 调用做一次记忆读（list_items 为内存缓存，微秒级）
        + Case 扫描（同样内存缓存），远小于一次 LLM 调用本身的耗时；若未来
        记忆量级暴涨，升级路径是加 5s TTL 的 memoize。
        """
        block = _dynamic_datetime_block(now)
        patterns = self._load_learned_patterns()
        if patterns:
            block += "\n\n" + patterns
        return block


    def _load_learned_patterns(self, prune: bool = True) -> str:
        """从长期记忆中读取经验模式，用于注入系统提示。
        按类型分级自动遗忘过期经验，避免记忆膨胀。

        支持两种存储格式（向后兼容）：
        - 旧：_learned_<hash> = "关键词|一句话"（纯字符串）
        - 新：_learned_<hash> = {"t": "technique"|"preference", "v": "..."}
              _avoid_<hash>  = {"t": "pitfall", "v": "不要 X"}

        时效分级（P0-8：原实现一律 10 天硬 TTL，用户核心偏好与代价高昂的
        踩坑经验也会被删，且与 50 条封顶双保险叠加后经验窗口过短）：
        - preference（用户偏好）   ：不过期——偏好不该有时效
        - pitfall（_avoid_ 踩坑）  ：60 天——纠正成本高，多保留
        - technique（_learned_）   ：30 天——迭代快，靠封顶+刷新自然淘汰
        复用的经验会随 mem.set 刷新 updated_at/mtime，持续保鲜不被误删。

        prune=False 时只读不删（供子代理等只读方注入使用，避免读路径隐式写）。
        """
        if not self._user_id:
            return ""
        from memory.local_memory import get_memory, user_manager
        mem = get_memory(self._user_id)
        items = mem.list_items()
        # 获取记忆文件目录以便检查文件年龄
        mem_dir = user_manager.memory_dir(self._user_id)

        now = time.time()
        # 类型分级 TTL（秒）：preference 永久，pitfall 60 天，technique/旧格式 30 天
        TTL_PREFERENCE = 0                 # 0 = 不过期
        TTL_PITFALL = 60 * 24 * 3600
        TTL_TECHNIQUE = 30 * 24 * 3600
        learned = []   # (updated_at, text)
        avoid = []     # (updated_at, text)
        deleted_count = 0

        def extract_value(val) -> str:
            if isinstance(val, dict):
                return str(val.get("v", "")).strip()
            if isinstance(val, str):
                return val.strip()
            return ""

        def extract_evidence(val) -> str:
            """取记忆条目里的「出处」（P0：让经验带依据，而不是只有一句结论）。"""
            if isinstance(val, dict):
                return str(val.get("evidence", "")).strip()
            return ""

        for entry in items:
            key = entry.get("key", "")
            val = entry.get("value", "")
            if not (key.startswith("_learned_") or key.startswith("_avoid_")):
                continue
            if not isinstance(val, (str, dict)):
                continue

            # 按类型取 TTL：dict 值读 t 字段；旧纯字符串按 technique 处理
            if isinstance(val, dict):
                kind = str(val.get("t") or "technique")
            else:
                kind = "technique"
            if key.startswith("_avoid_") and kind != "preference":
                kind = "pitfall"
            ttl_seconds = {
                "preference": TTL_PREFERENCE,
                "pitfall": TTL_PITFALL,
            }.get(kind, TTL_TECHNIQUE)

            if prune and ttl_seconds > 0:
                # 只在清理模式下检查文件修改时间（读路径不隐式改数据）；
                # ttl<=0 的类型（如 preference）不参与过期判断
                mem_file = mem_dir / f"{key}.json"
                file_age = now
                try:
                    if mem_file.exists():
                        file_age = now - mem_file.stat().st_mtime
                except OSError:
                    file_age = 0  # 无法获取则保留

                if file_age > ttl_seconds:
                    # 过期，从磁盘和缓存中删除
                    try:
                        mem.delete(key)
                    except Exception:
                        pass
                    deleted_count += 1
                    continue

            text = extract_value(val)
            if not text:
                continue
            # 记录更新时间（P0-1：旧实现按 key 字典序注入，与相关性无关；
            # 改为按 updated_at 倒序，让「最新经验」优先进入 system prompt ——
            # system prompt 在 agent 构建时静态生成、没有当轮 user query，
            # 无法做 query 相关召回，这里用"时效优先"作为务实的相关性代理）。）
            ua = entry.get("updated_at") or 0
            ev = extract_evidence(val)
            if key.startswith("_avoid_"):
                avoid.append((ua, f"- 不要 {text}", ev))
            else:
                learned.append((ua, f"- {text}", ev))

        if deleted_count:
            logger.info("[记忆] 自动清理了 %d 条过期学习经验", deleted_count)

        # 按更新时间倒序（最新优先），再按时效取前 N；避免旧经验长期霸占注入位
        learned.sort(key=lambda x: x[0], reverse=True)
        avoid.sort(key=lambda x: x[0], reverse=True)

        # ── 限制 learnings 数量与长度，避免 system prompt 膨胀 ──
        MAX_LEARNED = 5
        MAX_AVOID = 5
        MAX_ITEM_CHARS = 100
        MAX_EVIDENCE_CHARS = 60

        def _shorten(items: list, limit: int) -> list[str]:
            """裁剪到 N 条并限长；三元组 (updated_at, text, evidence) 会把出处一并渲染。

            出处（依据）以「依据: …」附在结论后——它的作用是让模型判断这条经验
            可信度（来自哪个工具、看到了什么），所以必须和结论同屏出现而不是分开存。
            上限比结论更短：system prompt 里每轮都注入，出处只是佐证，不能喧宾夺主。
            """
            out = []
            for item in items:
                text = item
                ev = ""
                if isinstance(item, (list, tuple)):
                    text = item[-1] if len(item) == 2 else item[1]
                    if len(item) >= 3:
                        ev = item[2] or ""
                if len(text) > MAX_ITEM_CHARS:
                    text = text[:MAX_ITEM_CHARS] + "..."
                if ev:
                    if len(ev) > MAX_EVIDENCE_CHARS:
                        ev = ev[:MAX_EVIDENCE_CHARS] + "..."
                    text = f"{text}（依据: {ev}）"
                out.append(text)
                if len(out) >= limit:
                    break
            return out

        learned = _shorten(learned, MAX_LEARNED)
        avoid = _shorten(avoid, MAX_AVOID)

        # ── Case → Skill 蒸馏的可复用工作流注入（需求4）──
        # 仅注入达到晋升阈值（多次成功）的 Case，作为「已验证可行路径」提示，
        # 让 agent 遇到同类任务时优先采用，而非从头摸索。同样有数量/长度上限。
        # P1-3+P1-6：按「时效×次数」混合排序——最近更新 + 验证次数多的优先注入，
        # 避免 90 天前 occ=10 的旧 Case 永远压过今天 occ=3 的新 Case（旧经验霸占注入位）。
        # 保留次数权重但仍让新近案例有机会进入注入位。
        case_lines = []
        try:
            from case_forge import find_promotable_cases
            import time as _time
            _now = _time.time()
            case_list = find_promotable_cases(self._user_id)
            def _recency_score(c):
                val = c.get("value") or {}
                occ = int(val.get("occurrences") or 0)
                upd = float(val.get("updated_at") or c.get("updated_at") or 0)
                # 时效衰减：距上次更新每过 1 天，一次性衰减；30 天以上归零
                age_days = max(0, (_now - upd) / 86400)
                recency = max(0.0, 1.0 - age_days / 30.0)
                return (occ * recency) + occ * 0.1
            case_list.sort(key=_recency_score, reverse=True)
            for c in case_list:
                val = c.get("value") or {}
                v = str(val.get("v", "")).strip()
                actions = [str(a) for a in (val.get("actions") or []) if a]
                if not v:
                    continue
                if actions:
                    case_lines.append(f"- {v}（已验证 {val.get('occurrences', 0)} 次，路径: {' → '.join(actions)}）")
                else:
                    case_lines.append(f"- {v}（已验证 {val.get('occurrences', 0)} 次）")
        except Exception:
            pass  # Case 注入失败不影响基础经验注入
        case_lines = _shorten(case_lines, MAX_LEARNED)

        sections = []
        if learned:
            sections.append("## 从过往任务中学到的经验\n" + "\n".join(learned))
        if avoid:
            sections.append("## 历史踩坑与用户纠正（务必避免）\n" + "\n".join(avoid))
        if case_lines:
            sections.append("## 已验证的可复用工作流（Case 蒸馏）\n"
                            "遇到相同类型任务时，可直接复用以下已验证成功的处理路径：\n"
                            + "\n".join(case_lines))
        return "\n\n".join(sections)
