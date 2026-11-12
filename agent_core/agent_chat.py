"""DesktopAgent 混入：chat_sync / 反思 / 技能 / 用量统计。"""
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

from config import AgentConfig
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
from agent_helpers import _truncate_args  # import * 不导入下划线名

logger = get_logger(__name__)


class AgentChatMixin:
    async def chat_sync(self, message: str, attachments: Optional[list[dict]] = None, thread_id: str = "") -> str:
        """同步聊天：运行 agent 并收集完整的流式回复文本。

        适用于非浏览器场景（如微信、API 调用）需要一次性获取完整回复。

        thread_id: 显式指定会话线程，避免并发时多个调用方互相覆盖共享的
        self._thread_id（曾导致微信多用户并发串会话）。不传则回退到默认线程。
        """
        full = ""
        async for sse_line in self._stream_done_wrapper(message, attachments=attachments, thread_id=thread_id):
            line = sse_line.strip()
            if line.startswith("data: ") and not line.startswith("data: [DONE]"):
                try:
                    data = json.loads(line[6:])
                    event_type = data.get("type")
                    if event_type == "done":
                        full = data.get("content", "")
                    elif event_type == "error":
                        content = data.get("content", "")
                        if not full:
                            full = f"❌ {content}"
                except json.JSONDecodeError:
                    pass
        return full


    async def chat_stream_events(self, message: str, attachments: Optional[list[dict]] = None, thread_id: str = "", history: Optional[list[dict]] = None) -> AsyncGenerator[dict, None]:
        """流式运行 agent，逐条产出精简事件（thought/tool_start/tool_result/done/error）。

        供非流式渠道（如微信）边执行边分段回复：思考与每步工具执行即时可见，
        无需等 agent 全部处理完才拿到第一条反馈。done/error 事件携带最终回复。

        history: 会话历史（session_store messages 格式），透传给 stream_run。
        非流式渠道（微信）的 checkpoint 是内存态、重启即丢，必须显式传历史恢复上下文。
        """
        async for sse_line in self._stream_done_wrapper(message, attachments=attachments, thread_id=thread_id, history=history):
            line = sse_line.strip()
            if line.startswith("data: ") and not line.startswith("data: [DONE]"):
                try:
                    data = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                if data.get("type") in ("thought", "tool_start", "tool_result", "reflection", "done", "error"):
                    yield data


    async def quick_reflection(
        self,
        user_message: str,
        tool_call_history: list[dict],
    ) -> Optional[str]:
        """过程反思：任务执行中途快速自检是否偏航，返回纠偏提示（或 None=无需干预）。

        - 与 reflect_on_task（任务结束后总结经验）互补，这里只关注「现在是否走偏了」。
        - 用审核模型（可选回退主模型）做轻量判断，15s 超时，失败静默返回 None，
          绝不阻塞主流程。
        - 返回文本会作为 SystemMessage 注入 checkpoint，引导模型在下一轮 LLM 调用
          时重新评估策略（ReAct 图会自然读取到该消息）。
        """
        # 无工具调用历史（首轮或纯问答）不反思
        if not tool_call_history:
            return None
        tool_summary = "\n".join(
            f"- {c.get('tool', '?')}({_truncate_args(c.get('args', {}))})"
            for c in tool_call_history[-10:]  # 只看最近 10 步，控制 prompt 长度
        )
        context = (
            "你是一个 AI 助手的执行监督者。该助手正在执行多步任务，请检查它是否偏航。\n\n"
            f"## 用户需求\n{user_message[:300]}\n\n"
            f"## 最近工具调用\n{tool_summary}\n\n"
            "## 判断准则（严格遵守）\n"
            "- 仅在以下情况纠偏：明显重复同一工具相同参数（绕圈）、多次失败重试同一路径、"
            "工具调用明显与用户需求无关、已偏离用户原始目标。\n"
            "- 仅给出「下一步建议」但当前流程仍正常推进 → 不算偏航。\n"
            "- 仅给出「可优化项」但当前任务未受影响 → 不算偏航。\n\n"
            "## 回复格式\n"
            "- 若一切正常，请**只**回复一个字：「正常」。不要补充说明、不要给下一步建议、不要列举可优化点。\n"
            "- 若确实偏航/停滞，用一句话（30 字以内）指出问题。\n"
        )
        # 优先用审核模型（与主模型解耦、控成本）；未配置则回退主模型
        llm = self._build_review_llm() or self._build_llm()
        # P0：`request_timeout` 不是 LangChain ChatOpenAI 的生效属性（旧注释误以为生效），
        # 真正起作用的是 timeout。这里两个都设，并对不支持属性赋值的实现静默降级；
        # quick_reflection 的最终硬超时由调用方 asyncio.wait_for 兜底。
        for _attr in ("request_timeout", "timeout"):
            try:
                setattr(llm, _attr, 15)
            except Exception:
                pass
        try:
            resp = await llm.ainvoke([HumanMessage(content=context)])
            text = str(resp.content).strip()
            if not text:
                return None
            # 抑制条件（ponytail：原只看前 10 字符，误判多）：
            # 1) 标准"正常"回复（去标点后等于"正常"）
            # 2) 开头即"进展正常/整体正常/基本正常/暂时正常/暂无偏航/无需干预"等正向短语
            # 注：不开头"正常"是因为"正常情况下..."/"正常来说..."等句首修饰词会误伤（改为靠 rstrip 兜底纯"正常"回复）
            if text.rstrip("。.,， ") == "正常":
                return None
            if any(text.startswith(kw) for kw in (
                "进展正常", "整体正常", "基本正常", "暂时正常",
                "暂无偏航", "暂无问题", "无需干预", "无需纠偏",
            )):
                return None
            return text
        except Exception:
            return None


    async def reflect_on_task(
        self,
        user_message: str,
        steps: list[dict],
        final_result: str,
        outcome: str = "success",
        feedback: Optional[str] = None,
    ) -> Optional[dict]:
        """任务完成后反思，总结可复用模式 / 用户偏好 / 踩坑。返回 {t, v} 或 None。

        t ∈ {technique, preference, pitfall}：
        - technique：可复用的工作流/模式（成功且值得记）
        - preference：用户明确表达的个人偏好
        - pitfall：踩过的坑 / 不要再做的事
        """
        # 成功路径保持原有行为：只对涉及工具调用的任务反思。
        # step 类型有两种来源：流式路径收集的 SSE 事件用 "tool_start"；
        # 非流式 agent.run / 定时任务用 _extract_steps_from_messages 产出的 "tool_call"。
        # 二者都要认，否则非流式与定时任务的反思会因过滤不到工具步骤而直接 return None
        # （P0-1：自进化采集面只剩流式聊天一条路）。
        tool_steps = [s for s in steps if s.get("type") in ("tool_start", "tool_call")]
        if not tool_steps and outcome == "success":
            return None

        # P0：反思此前只看「工具名 + 截断 80 字的参数」，看不到任何工具**返回值** ——
        # 于是总结出的经验是「根据我调了什么猜的」，无法带出处，也无法判断某条规则
        # 凭什么成立（Anthropic 经验：能闭合学习循环的 agent，其记忆条目都带「怎么知道这是真的」）。
        # 现在把每组 tool_start/tool_call 与它后面那条 tool_result 配成一对，
        # 附上状态分类（ok/empty/error/timeout，来自 tool_result.classify）与结果摘要。
        tool_summary = self._build_evidence_trace(tool_steps, steps)

        # 失败 / 用户反馈：走根因 / 纠正分支
        if outcome == "error" or feedback:
            if outcome == "error":
                instruction = (
                    "这个任务执行失败了。请分析根因，总结一条「不要再这样做」的踩坑经验。\n"
                    "必须依据上面「工具调用过程」里**实际返回的错误内容**（退出码、报错原文、空结果）判断根因，不要凭空推测。\n"
                    "回复格式：一句话（20 字以内），说明「不要 X」或「应改 Y」。\n"
                    "若无法总结出有用教训，回复：无需记录"
                )
            else:
                instruction = (
                    "用户对刚才的结果给出了反馈/纠正。请归纳其中反映的用户偏好或可复用纠正。\n"
                    "若属于个人偏好，回复格式：偏好|一句话\n"
                    "若属于「不要再这样做」的纠正，回复格式：不要|一句话\n"
                    "若只是随意评价无明确偏好，回复：无需记录"
                )
            context = (
                f"## 用户需求\n{user_message[:300]}\n\n"
                f"## 工具调用过程\n{tool_summary or '（无工具调用）'}\n\n"
                f"## 最终结果\n{final_result[:500]}\n\n"
                f"## 用户反馈\n{(feedback or '')[:500]}\n\n"
                f"{instruction}"
            )
        else:
            context = (
                "你是一个 AI 助手，刚刚完成了一个多步骤任务。请回顾执行过程，总结可复用的经验。\n\n"
                f"## 用户需求\n{user_message[:300]}\n\n"
                f"## 工具调用过程（含每步返回值与状态，这是判断依据）\n{tool_summary}\n\n"
                f"## 最终结果\n{final_result[:500]}\n\n"
                "请用 20 字以内总结这个任务中是否有可复用的模式、工作流或经验教训。\n"
                "- 如果有用且可复用的模式，回复格式：关键词|一句话总结|依据\n"
                "  「依据」必须来自上面工具返回值的**实际内容**（如「exit code 0」「grep 命中 3 条」「报错 path not found」），\n"
                "  不要复述自己的推断。没有可引用的依据就留空。\n"
                "  例如：zip分析|用户上传zip后先解压再逐文件分析|unzip 退出码 0，ls 列出 12 个文件\n"
                "- 如果只是普通的问答或一次性工具调用，回复：无需记录"
            )

        # 优先用审核模型（与主模型解耦、控成本）；未配置则回退主模型
        llm = self._build_review_llm() or self._build_llm()
        # P0：`request_timeout` 不是 LangChain ChatOpenAI 的生效属性（旧注释误以为生效），
        # 真正起作用的是 timeout。这里两个都设，并对不支持属性赋值的实现静默降级；
        # quick_reflection 的最终硬超时由调用方 asyncio.wait_for 兜底。
        for _attr in ("request_timeout", "timeout"):
            try:
                setattr(llm, _attr, 15)
            except Exception:
                pass
        try:
            resp = await llm.ainvoke([HumanMessage(content=context)])
            text = str(resp.content).strip()
            if not text or "无需记录" in text:
                return None
            return self._classify_reflection(text, outcome=outcome, feedback=feedback)
        except Exception:
            return None


    def _build_evidence_trace(self, tool_steps: list[dict], steps: list[dict]) -> str:
        """把工具调用与其返回值配对，渲染成「带出处」的证据轨迹，供反思使用。

        为什么要配对（P0）：tool_start/tool_call 与 tool_result 是 steps 里两条独立记录，
        原来只渲染前者，反思完全看不到工具返回了什么 —— 它只能看到自己「调了什么」，
        于是产出的经验无法说明「凭什么」。配对后反思能看到：某条命令退出码非 0、
        某个 grep 命中 0 条、某个文件不存在 —— 这些才是经验真正的依据。

        返回格式（每行一条调用）：
            - 1. run_shell({"command":"..."}) → [error] exit code 1
            - 2. read_file({"path":"a.py"}) → [ok] 行范围 1–120 / 500 行
        """
        if not tool_steps:
            return ""

        # 按「工具名」建立结果队列：同一次 step 的 start/result 顺序相邻，
        # 但并行子代理/并发工具会让同名工具的结果交错，故用队列按出现顺序消费。
        result_by_tool: dict[str, list[dict]] = {}
        for s in steps:
            if not isinstance(s, dict) or s.get("type") != "tool_result":
                continue
            name = str(s.get("tool") or "")
            result_by_tool.setdefault(name, []).append(s)

        lines = []
        for idx, s in enumerate(tool_steps, 1):
            tool = str(s.get("tool") or "?")
            args = _truncate_args(s.get("args", {}), max_len=100)
            res_list = result_by_tool.get(tool) or []
            res = res_list.pop(0) if res_list else None
            if res is None:
                # 无配对结果：可能是被中止/转后台，也可能 steps 里没有 result 记录
                lines.append(f"- {idx}. {tool}({args}) → [未返回]")
                continue
            status = str(res.get("status") or "")
            if not status:
                # 兼容旧事件：没有 status 字段时用 classify 现算
                try:
                    from tool_result import classify
                    status = classify(str(res.get("result") or ""))
                except Exception:
                    status = "ok"
            # 结果摘要：优先短错误摘要（error_msg 通常只有出错时才有），其次 error_kind，
            # 最后从完整结果截断。带状态前缀让反思一眼看出「成功 / 空 / 报错 / 超时」。
            brief = str(res.get("error_msg") or "").strip()
            if not brief:
                brief = str(res.get("error_kind") or "").strip()
            if not brief:
                body = str(res.get("result") or res.get("result_full") or "")
                brief = _truncate(body.strip().replace("\n", " "), 160)
            flag = "error" if status in ("error", "timeout") else status or "ok"
            lines.append(
                f"- {idx}. {tool}({args}) → [{flag}] {brief}" if brief
                else f"- {idx}. {tool}({args}) → [{flag}]"
            )
        return "\n".join(lines)

    def _classify_reflection(self, text: str, outcome: str, feedback: Optional[str]) -> dict:
        """把反思文本归类成结构化 {t, v, evidence}（纯函数，便于单测）。

        evidence（出处）：反思模型被要求给出「依据」，即从工具返回值里实际看到的东西
        （exit code / grep 命中数 / 报错原文）。它随记忆一起存储，注入提示词时一并展示，
        让后续会话能判断这条经验「凭什么成立」，而不是只能盲信一句话。
        取不到依据时为空串——旧格式（两段 / 无分隔）保持原有 {t, v} 形状不变。
        """
        def _split_tech(raw: str) -> tuple[str, str]:
            """把 `关键词|一句话|依据` 拆成 (v, evidence)，并兼容旧的两段/无分隔格式。"""
            parts = [p.strip() for p in raw.split("|")]
            if len(parts) >= 3:
                # 依据里可能还有 |，其余全部归入 evidence
                return "|".join(parts[:2]), "|".join(parts[2:]).strip()
            return raw.strip(), ""

        # ponytail: 反馈分支用显式前缀（偏好| / 不要|）区分类型；其余按 outcome 兜底。
        if feedback:
            if text.startswith("不要"):
                v = text.split("|", 1)[-1].strip() or text
                return {"t": "pitfall", "v": v}
            if text.startswith("偏好"):
                v = text.split("|", 1)[-1].strip() or text
                return {"t": "preference", "v": v}
            return {"t": "preference", "v": text}
        if outcome == "error":
            return {"t": "pitfall", "v": text}
        v, evidence = _split_tech(text)
        out = {"t": "technique", "v": v}
        if evidence:
            out["evidence"] = evidence
        return out


    def maybe_generate_skill(self, uid: str, pattern: dict,
                             user_message: str = "",
                             tool_steps: Optional[list] = None) -> Optional[str]:
        """Case → Skill 蒸馏入口（半自动）：把多次成功的同类 technique 累积为 Case，
        达到阈值后起草候选 SKILL.md 到待审批目录，待用户确认后生效。

        仅在 enable_self_evolution 开启时激活；否则只做无副作用的行为记录。

        pattern: reflect_on_task 产出的反思 dict {t, v}（仅 technique 参与蒸馏）。
        uid / user_message / tool_steps 一律由调用方**显式传入**：
        反思跑在 asyncio.create_task 的后台任务里，而 self._user_id / self._last_* 是
        全局单例 agent 上的可变字段，会被并发请求的 set_user() 覆盖 →
        曾导致 Case 与 _skill_ 指针写进**别的用户**的记忆（2026-09-29 修复）。
        """
        # 仅 technique 类型的经验才值得蒸馏成技能；preference/pitfall 走原负向/偏好路径
        if not pattern or pattern.get("t") != "technique":
            return None
        # 自进化开关关闭时不自动起草技能（保持默认保守行为）
        if not getattr(self.config, "enable_self_evolution", False):
            return None
        if not uid:
            return None
        try:
            from case_forge import accumulate_case, find_promotable_cases, draft_skill
            # 采集当前会话工具轨迹（由调用方随请求一起传入，不读单例可变字段）
            actions = tool_steps or []
            accumulate_case(uid, user_message or "", pattern, actions=actions)
            # 达到阈值 → 起草候选技能（半自动：写 pending，不直接生效）
            # 用 config 的唯一解析入口：空 skills_dir 会正确回退到内置 samples，
            # 不会像 `Path("")` 那样变成进程 CWD（见 AgentConfig.skills_root）。
            skills_dir = self.config.skills_root()
            promotable = find_promotable_cases(uid)
            for case in promotable:
                draft_skill(uid, case["key"], skills_dir)
            return "case-accumulated"
        except Exception as exc:
            logger.warning("[蒸馏] Case 累积/起草失败（已忽略）: %s", exc)
            return None


    def _record_model_usage(self, input_tokens: int, output_tokens: int, cached_tokens: int = 0, source: str = "llm", thread_id: str = "", real_output_hint: int = 0):
        if input_tokens <= 0 and output_tokens <= 0:
            return
        # ponytail: 上游网关偶发把 session 累计 token 当作单次 input_tokens 上报（虚高），
        # 真实单次调用不可能在数秒内处理数百万 token。这类读数直接把 input 归零，
        # 不计入用量统计，避免面板被假数字撑高。
        if input_tokens > 500_000:
            logger.warning(
                "[usage] 单次 input_tokens=%d 异常偏高（疑似网关累计值虚高，已将该次 input 归零、不计入用量统计）",
                input_tokens,
            )
            input_tokens = 0
        # output_tokens 同样会被网关虚高（如 435 字回复报 out=30525）。这里用本地基于
        # 实际输出内容估算的 real_output_hint 做基准：当上报值远高于本地估算（3 倍且超 2000）
        # 时，判定为网关虚高，改用本地估算值，保证用量统计中的输出 token 贴近真实。
        if real_output_hint > 0 and output_tokens > max(real_output_hint * 3, 2000):
            logger.warning(
                "[usage] 单次 output_tokens=%d 异常偏高（远超本地估算 %d，疑似网关虚高，已按本地估算修正）",
                output_tokens, real_output_hint,
            )
            output_tokens = real_output_hint
        self._tracker.record_model_call(
            provider=self.config.active_provider,
            model=self.config.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_tokens,
            thread_id=thread_id or self._thread_id,
            source=source,
        )


    def _record_tool_call(self, tool_name: str, thread_id: str = ""):
        self._tracker.record_tool_call(
            tool_name=tool_name,
            provider=self.config.active_provider,
            model=self.config.model,
            thread_id=thread_id or self._thread_id,
        )


    def reload_skills(self):
        """热加载技能 -> 重建 system prompt"""
        count = self.registry.reload()
        self._rebuild_graph()
        return count
