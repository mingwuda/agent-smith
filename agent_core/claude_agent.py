"""claude agent 交互（参考 ekko studio coding-agents 的 claude-code 接入）。

ponytail: 不搬 ekko 那套 ACP 长驻进程，用官方 CLI 的
`claude -p --output-format stream-json --verbose` 单次调用 + `--resume` 续接多轮。
本机 shim（workbuddy_gateway.py，15721）已把 Anthropic 协议转成 WorkBuddy 上游，
故只需注入环境变量，claude 就能无登录可用（check-claude-shim.sh 第 4 步同款）。

流式：stream-json 模式下 claude 逐事件输出（assistant 消息里的 text/thinking/
tool_use 块、user 消息里的 tool_result 块），本模块把事件解析成统一的
{kind, ...} 流，由路由层映射成前端 SSE 协议（token/thought/tool_start/tool_result）。
批处理模式（--output-format json）会吞掉全部中间过程——2026-12-06 实测用户反馈
「看不到执行轨迹、有时没结果」即此因：工具权限被拒时批处理空转数分钟无任何输出。

多轮：claude 的 session_id 从 stream-json 的 init 事件拿，
落在 session_store 的 agent_session_id 列，下次 --resume。
"""

import asyncio
import json
import os
import shutil
import time

from logger import get_logger

logger = get_logger(__name__)

SHIM_BASE_URL = os.getenv("WB_SHIM_BASE_URL", "http://127.0.0.1:15721")
SHIM_TOKEN = os.getenv("WB_SHIM_TOKEN", "workbuddy-shim")
DEFAULT_MODEL = os.getenv("CLAUDE_AGENT_MODEL", "hy4-flash-free")
# claude 单事件最长等待：批处理下权限被拒会反复重试空转，超过即杀进程报错，
# 避免「有时候没结果」——用户侧至少能看到明确的超时错误而不是无限转圈。
IDLE_TIMEOUT = int(os.getenv("CLAUDE_AGENT_IDLE_TIMEOUT", "300"))
# 前端僵死流判定阈值 15s（desktop/js/features/sessions.js _RESUME_STALE_MS）。
# claude 跑长工具期间 stdout 可能几十秒无事件，后端需按 2s 心跳发 ping 刷新前端活跃时间，
# 否则前端会判定流僵死并触发接管，正在执行的卡片被整张清空。
HEARTBEAT_INTERVAL = float(os.getenv("CLAUDE_AGENT_HEARTBEAT_INTERVAL", "2"))
# stream-json 单行（一个 JSON 事件）的字节上限。asyncio 子进程管道默认 64KB，
# 超长行（如工具结果里内嵌大文件/图片 base64 的 tool_use 参数）会触发
# 「Separator is found, but chunk is longer than limit」ValueError 直接炸掉整轮对话。
# ponytail: 16MB 上限对 CLI 事件足够；再大的产物应走文件路径而非塞进 JSON 事件。
CLAUDE_STREAM_LIMIT = int(os.getenv("CLAUDE_AGENT_STREAM_LIMIT", str(16 * 1024 * 1024)))
# 历史注入条数上限：--resume 会把 claude 转录文件全量重放给上游（353 条历史
# 每轮重发，token 成本线性膨胀），改为每轮全新会话 + 只注入最近 N 条摘要。
HISTORY_LIMIT = int(os.getenv("CLAUDE_AGENT_HISTORY_LIMIT", "10"))

# claude 桥接：desktop-agent 的 19 个技能以 desktop-agent-skills: 前缀挂进 claude
# 会话（2026-12-07 实测 19/19 注册）。SKILL.md 必须带 YAML frontmatter
# （name/description），缺了会被插件加载器静默丢弃；无仓库布局（打包单文件）时
# 自动降级为不挂载。
#
# 不能把 --plugin-dir 直接指向仓库根（2026-12-15 实测回归）：claude 把插件树里的
# 文件一律当「须用户批准才能改」，而 dontAsk 把 ask 升级成无提示拒绝——于是
# Edit/Write/Bash 重定向改仓库内任何文件全被拒（实测连 Edit(//repo/**) allow 规则
# 也不生效），在仓库里开发只能靠临时脚本打补丁。改挂只含 plugin.json 的镜像目录，
# skills 用符号链接引回仓库，插件树里就不再包含工作文件。
# ponytail: 镜像用符号链接；若插件加载器哪天拒绝符号链接下的技能，升级路径是
#   把 skills 复制进镜像并随仓库版本更新。
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_PLUGIN_MIRROR = os.path.join(os.path.expanduser("~"), ".desktop_agent", "claude-plugin")


def _plugin_dir() -> str:
    """仓库有 .claude-plugin 时返回技能插件镜像目录，否则空串（不挂载）。"""
    src = os.path.join(_REPO_ROOT, ".claude-plugin", "plugin.json")
    if not os.path.isfile(src):
        return ""
    try:
        cfg_dir = os.path.join(_PLUGIN_MIRROR, ".claude-plugin")
        os.makedirs(cfg_dir, exist_ok=True)
        shutil.copyfile(src, os.path.join(cfg_dir, "plugin.json"))
        link = os.path.join(_PLUGIN_MIRROR, "skills")
        if not (os.path.islink(link) or os.path.exists(link)):
            os.symlink(os.path.join(_REPO_ROOT, "skills"), link)
        return _PLUGIN_MIRROR
    except OSError as exc:
        logger.warning("[claude] 技能插件镜像不可用，本次不挂载: %s", exc)
        return ""


_PLUGIN_DIR = _plugin_dir()


def available() -> bool:
    return bool(shutil.which("claude"))


def _claude_tuning_env(env: dict, effort_override: str = "") -> dict:
    """注入 claude 调参环境变量（设置页「claude 思考预算 / effort 档位」）。

    - MAX_THINKING_TOKENS：预算>0 时设置。CLI 语义（2.1.337 实测反汇编 + 抓包）：
      >0 = 思考预算；0 = thinking 键整体从请求体移除（上游按自身默认，非「禁思考」）；
      不设 = adaptive 自适应思考。2026-12-10 实测 glm-5.3-flash 同题预算 2000：
      思考字符 4100→2000、耗时 35s→23s。
    - CLAUDE_CODE_EFFORT_LEVEL：low/medium/high/xhigh/max，下发 output_config.effort；
      "" = 跟随 CLI 默认。上游是否感知取决于模型。
    两者默认从 AgentConfig.load() 现读——设置保存后无需重启，下一轮 claude 子进程即生效。
    effort_override 非空时优先使用发送区本次请求的档位（none/minimal 视为不注入）。
    """
    override = (effort_override or "").strip().lower()
    try:
        from config import AgentConfig
        cfg = AgentConfig.load()
    except Exception:
        cfg = None
    budget = (getattr(cfg, "claude_thinking_budget", 0) or 0) if cfg else 0
    if budget > 0:
        env["MAX_THINKING_TOKENS"] = str(budget)
    else:
        env.pop("MAX_THINKING_TOKENS", None)
    if override in ("low", "medium", "high", "xhigh", "max"):
        effort = override
    elif override in ("none", "minimal"):
        effort = ""
    else:
        effort = (getattr(cfg, "claude_effort_level", "") or "").strip().lower() if cfg else ""
    if effort in ("low", "medium", "high", "xhigh", "max"):
        env["CLAUDE_CODE_EFFORT_LEVEL"] = effort
    else:
        env.pop("CLAUDE_CODE_EFFORT_LEVEL", None)
    # P2 单轮输出上限（2026-12-14）：claude 通道此前完全没有上限，长上下文下模型
    # 单轮输出失控（实测 chunk 10258 / 310s，且上游一直在发数据导致空闲看门狗永不触发）。
    # CLI 2.1.337 二进制中确认存在 CLAUDE_CODE_MAX_OUTPUT_TOKENS 支持，与 langchain
    # 通道共用同一个配置项，两个通道口径一致。
    max_out = int(getattr(cfg, "llm_max_output_tokens", 0) or 0) if cfg else 0
    if max_out > 0:
        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max_out)
    else:
        env.pop("CLAUDE_CODE_MAX_OUTPUT_TOKENS", None)
    return env


def _env(workdir: str, base_url: str = "", api_key: str = "", model: str = "",
         effort_override: str = "") -> dict:
    """构造 claude 子进程环境。base_url/api_key 为空时走 WorkBuddy shim 默认值。

    直连模式（base_url 非空）只设 ANTHROPIC_AUTH_TOKEN，不设 ANTHROPIC_API_KEY：
    claude CLI 会同时发 Authorization: Bearer 和 x-api-key 两个头，lightvela 网关
    实测双头判 401「Invalid token」，仅 Bearer 才 200（2026-12-07 实测）。
    """
    env = os.environ.copy()
    # 本机 shell 默认开代理，国内上游穿代理只会多一个失败点（与 start-shim.sh 一致）
    for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(k, None)
    m = model or DEFAULT_MODEL
    env["ANTHROPIC_BASE_URL"] = base_url or SHIM_BASE_URL
    env["ANTHROPIC_AUTH_TOKEN"] = api_key or SHIM_TOKEN
    if not base_url:
        # shim 模式才需要 ANTHROPIC_API_KEY（shim 不校验该头）；直连模式设了会双头 401
        env["ANTHROPIC_API_KEY"] = SHIM_TOKEN
    env["ANTHROPIC_MODEL"] = m
    env["ANTHROPIC_SMALL_FAST_MODEL"] = m
    # Claude Code 对内置白名单外的模型名会发 unrecognized_model 警告并可能被上游
    # 判「模型不存在」(实测 400 code=1211)。按 ekko studio launch.sh 同款注入
    # CUSTOM_MODEL_OPTION + 三档位映射，让 CLI 认识该自定义模型（参考 ekko 的
    # custom_workbuddy/claude-code/runs/*/launch.sh）。
    env["ANTHROPIC_CUSTOM_MODEL_OPTION"] = m
    env["ANTHROPIC_CUSTOM_MODEL_OPTION_NAME"] = "Desktop Agent Model"
    env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = m
    env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = m
    env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = m
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["CI"] = "1"
    # IS_SANDBOX=1 是 CLI 为容器/沙箱场景提供的豁免开关（实测 2.1.337 生效）；
    # ekko 不需要它是因为容器内以非 root 跑。批处理模式下权限被拒会空转数分钟
    # （2026-12-06 用户实测「没结果」的根因之一），服务端无人值守必须自动放行。
    # P0 更新：已改用 --permission-mode dontAsk + permissions.deny 结构化权限，
    # 不再需要 --dangerously-skip-permissions，IS_SANDBOX 仅保留为容器环境标记。
    env["IS_SANDBOX"] = "1"
    return _claude_tuning_env(env, effort_override)


# 运行时 settings 文件：覆盖用户全局 ~/.claude/settings.json 里的 env。
# 实测坑：用户全局 settings.json 可能已设 ANTHROPIC_BASE_URL（如指向智谱），
# Claude Code 会用它覆盖进程环境变量 → 注入的 shim env 全部失效（请求打到智谱，
# 自定义模型 400「模型不存在」，shim 日志无记录即是此症）。--settings 的
# setting-sources 优先级高于用户全局，故把 shim env 也写进 settings 文件双保险。

# ── Claude 链路结构化权限（P0 安全边界）────────────────────────
# 此前 _build_cmd 用 --dangerously-skip-permissions 全局跳过权限检查，
# Claude 子代理可以无提示写任意文件/执行任意命令——与主 agent 的
# file_tools 授权体系完全脱节。
#
# 2026-12-14 回归修复：上一版把 Write/Edit/NotebookEdit 也放进 deny，并配合
# --permission-mode dontAsk，导致 **所有写操作被静默拒绝**——会话退化为纯只读
# （实测用户反馈：「阻塞：当前会话是只读模式」，touch/printf>/cp/sed -i/python3
# 全部被自动拒绝）。而 deny 规则优先级高于 --allowedTools：实测同一命令下
# settings 里留着 "Write" 时，即便加 --allowedTools Write 仍 BLOCKED；
# 去掉后立即 DONE 并真实落盘。故 Write/Edit 必须移出 deny，改由 allow 放行。
#
# 分级策略（与主 agent shell_tools._HIGH_RISK_PATTERNS 对齐）：
#   - deny 硬禁：仅破坏性/不可逆操作（rm/dd/mkfs/关机/权限变更/强推/重置）+ 高危工具
#   - allow 放行：Read/Write/Edit/Glob/Grep 等常规开发操作（claude 作为编码子代理
#     的正当能力，不应被阉割）
# ponytail: 这里不做路径级白名单——claude CLI 的 Write(...) 规则只按路径前缀匹配，
#   而主 agent 的工作区授权由 file_tools 的 __PERMISSION_NEEDED__ 流程负责；
#   若在此再叠一层路径判定，两套授权语义会打架，升级路径见 file_tools 统一入口。
_PERMISSION_DENY_RULES = [
    # 破坏性/不可逆 shell 命令（与主 agent shell_tools._HIGH_RISK_PATTERNS 对齐的子集）
    "Bash(rm:*)", "Bash(rmdir:*)", "Bash(dd:*)", "Bash(mkfs:*)",
    "Bash(shutdown:*)", "Bash(reboot:*)", "Bash(halt:*)", "Bash(poweroff:*)",
    # 只拦强推（覆盖远程历史，不可逆）；普通 git push 放行，对齐主 agent
    # shell_tools._HIGH_RISK_PATTERNS（只 deny --force / -f 变体）。
    "Bash(chmod:*)", "Bash(chown:*)",
    "Bash(git push --force:*)", "Bash(git push -f:*)",
    "Bash(git reset:*)", "Bash(git clean:*)",
]

# 显式放行的工具（不写进 allow 时，dontAsk 模式下会被无提示拒绝 → 只读退化）。
_PERMISSION_ALLOW_RULES = [
    "Read", "Write", "Edit", "NotebookEdit",
    "Glob", "Grep", "WebFetch", "WebSearch",
    "Bash",  # 常规 shell；破坏性命令已被上面的 deny 规则先拦下
]


def _runtime_settings(base_url: str = "", api_key: str = "", model: str = "") -> dict:
    """运行时 settings 内容。base_url/api_key 为空时走 WorkBuddy shim 默认值。

    直连模式不写 ANTHROPIC_API_KEY（双头 401，见 _env 注释）。
    含 permissions.deny 结构化权限规则（见 _PERMISSION_DENY_RULES 注释）。
    """
    m = model or DEFAULT_MODEL
    env = {
        "ANTHROPIC_BASE_URL": base_url or SHIM_BASE_URL,
        "ANTHROPIC_AUTH_TOKEN": api_key or SHIM_TOKEN,
        "ANTHROPIC_MODEL": m,
        "ANTHROPIC_SMALL_FAST_MODEL": m,
        "ANTHROPIC_CUSTOM_MODEL_OPTION": m,
        "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME": "Desktop Agent Model",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": m,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": m,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": m,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "API_TIMEOUT_MS": "600000",
    }
    if not base_url:
        # shim 模式才写 ANTHROPIC_API_KEY；直连模式双头 401（见 _env 注释）
        env["ANTHROPIC_API_KEY"] = api_key or SHIM_TOKEN
    return {
        "env": env,
        # WebFetch 默认先向 api.anthropic.com/api/web/domain_info 做域名安全预检；
        # 本机走第三方 provider（无 Anthropic 凭据/被 Cloudflare 403）→ 所有抓取都报
        # "Unable to verify if domain X is safe to fetch"。关掉预检后由 CLI 直接抓取
        # 并由小模型总结（已实测：example.com 正常返回）。
        "skipWebFetchPreflight": True,
        "permissions": {
            "deny": list(_PERMISSION_DENY_RULES),
            "allow": list(_PERMISSION_ALLOW_RULES),
        },
    }


_SETTINGS_PATH = os.path.join(
    os.path.expanduser("~"), ".desktop_agent", "claude-agent-settings.json")


def _settings_file(base_url: str = "", api_key: str = "", model: str = "") -> str:
    os.makedirs(os.path.dirname(_SETTINGS_PATH), exist_ok=True)
    # 环境变量可能改（WB_SHIM_PORT/BASE_URL/请求级 provider），每次调用前重写保持一致
    with open(_SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(_runtime_settings(base_url, api_key, model), f, ensure_ascii=False, indent=2)
    return _SETTINGS_PATH


# ---------- stream-json 事件解析（纯函数，便于自检） ----------

def _block_events(blocks: list, step_counter: list, thinking_sent: set = None) -> list:
    """把一个 assistant message 的 content 块数组解析成统一事件流。

    step_counter 是单元素列表（模拟可变计数器），跨块递增保证 tool_start/tool_result
    的 step 编号与前端 tool-card 对齐。
    thinking_sent：已发过 thought 的块签名集合。CLI 的 assistant 事件是累积快照，
    同一 message 会随生成多次出现（只裁剪了最后一个块），不按块去重会把同一段
    思考重复发给前端。content_index 严格递增，有它直接去重；旧版本没有则不登记。
    """
    events = []
    for blk in blocks or []:
        btype = blk.get("type")
        if btype == "text":
            # CLI 每次快照都会重发这条消息「已完成」的 text 块，它们只属于过程输出，
            # 不是最终回答（最终回答走 result 事件），故 kind 用 narration 而非 text。
            txt = (blk.get("text") or "").strip()
            if txt:
                events.append({"kind": "narration", "text": txt,
                               "id": blk.get("content_index")})
        elif btype == "thinking":
            txt = (blk.get("thinking") or "").strip()
            if not txt:
                continue
            ci = blk.get("content_index")
            if isinstance(ci, int):
                if thinking_sent is not None and ci in thinking_sent:
                    continue
                if thinking_sent is not None:
                    thinking_sent.add(ci)
            events.append({"kind": "thought", "text": txt})
        elif btype == "tool_use":
            step = step_counter[0]
            step_counter[0] += 1
            events.append({
                "kind": "tool_start", "step": step,
                "tool": blk.get("name") or "unknown",
                "args": blk.get("input") if isinstance(blk.get("input"), dict) else {},
                "tool_use_id": blk.get("id") or "",
            })
        else:
            pass  # 未知块类型忽略（如 server_tool_use）
    return events


def _tool_result_events(content: list, step_counter: list, tool_names: dict) -> list:
    """把 user message 里的 tool_result 块解析成 tool_result 事件。

    tool_result.content 可能是 str 或块数组（[{type:text,text:...}]），统一取文本。
    step 用 tool_use_id 反查 tool_start 时登记的编号（前端卡片配对的关键）；
    反查不到时用计数器兜底递增（异常流不丢事件）。
    """
    events = []
    for blk in content or []:
        if blk.get("type") != "tool_result":
            continue
        rc = blk.get("content")
        if isinstance(rc, list):
            rc = "\n".join(
                b.get("text", "") for b in rc if isinstance(b, dict) and b.get("type") == "text")
        elif not isinstance(rc, str):
            rc = str(rc or "")
        tid = blk.get("tool_use_id", "")
        hit = tool_names.get(tid)
        step = hit[0] if hit else step_counter[0]
        if not hit:
            step_counter[0] += 1
        events.append({
            "kind": "tool_result", "step": step,
            "tool": hit[1] if hit else (tid or "unknown"),
            "tool_use_id": tid,
            "result": rc[:4000],  # ponytail: 截断防止单个结果撑爆 SSE/落盘
            "error": blk.get("is_error", False),
        })
    return events


def _parse_stream_line(line: str, step_counter: list, tool_names: dict,
                       thinking_sent: set = None) -> list:
    """解析 stream-json 的一行，返回统一事件列表。tool_names 记录 tool_use_id→工具名。"""
    line = line.strip()
    if not line.startswith("{"):
        return []
    try:
        data = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return []
    etype = data.get("type")
    if etype == "system" and data.get("subtype") == "init":
        sid = data.get("session_id") or ""
        return [{"kind": "init", "session_id": sid}] if sid else []
    if etype == "stream_event":
        # --include-partial-messages 下的增量事件：thinking 逐 token 产出
        # content_block_delta(thinking_delta)，否则 CLI 只在整段思考完成后发一条 assistant
        # 事件，前端只能整块渲染（无打字机效果）。text/tool 仍以 assistant 完整块为准。
        ev = data.get("event") or {}
        if ev.get("type") == "content_block_delta":
            delta = ev.get("delta") or {}
            if delta.get("type") == "thinking_delta" and delta.get("thinking"):
                return [{"kind": "thought_delta", "text": delta["thinking"]}]
        return []
    if etype == "assistant":
        msg = data.get("message") or {}
        events = _block_events(msg.get("content") or [], step_counter, thinking_sent)
        for ev in events:
            if ev["kind"] == "tool_start" and ev.get("tool_use_id"):
                tool_names[ev["tool_use_id"]] = (ev["step"], ev["tool"])
        return events
    if etype == "user":
        msg = data.get("message") or {}
        return _tool_result_events(msg.get("content") or [], step_counter, tool_names)
    if etype == "result":
        # 终态：is_error 标记失败；result 是最终文本
        return [{
            "kind": "result", "text": str(data.get("result") or ""),
            "is_error": bool(data.get("is_error", False)),
            "session_id": data.get("session_id") or "",
        }]
    return []  # 其他控制事件忽略


def _mcp_flags(workdir: str) -> list:
    """把 desktop-agent 的 MCP 配置翻译成 claude 的 --mcp-config 参数。

    复用 tools.mcp_tools.build_effective_config（全局 config.mcp_servers + 项目
    .mcp.json 合并），与 desktop-agent 分支同一份工具来源；claude 侧用
    --strict-mcp-config 只认这里给的 server，不加载用户全局 ~/.claude.json 的，
    保证服务端行为确定。任何失败都降级为不挂载（聊天不因 MCP 配置问题中断）。
    """
    try:
        # ponytail: 惰性导入——langchain_core 较重，纯解析/自检场景不付这笔开销
        from tools.mcp_tools import build_effective_config
        servers = build_effective_config(workdir or "")
        mcp_servers = {}
        for s in servers or []:
            name = s.get("name", "")
            transport = (s.get("transport") or "stdio").lower()
            if not name:
                continue
            if transport in ("http", "https", "streamable",
                             "streamable_http", "streamable-http"):
                # HTTP 型（如 WeKnora MCP Server）：claude CLI 原生支持
                if not s.get("url"):
                    continue
                mcp_servers[name] = {
                    "type": "http", "url": s["url"],
                    "headers": {str(k): str(v)
                                for k, v in (s.get("headers") or {}).items()},
                }
            elif transport == "sse":
                if not s.get("url"):
                    continue
                mcp_servers[name] = {
                    "type": "sse", "url": s["url"],
                    "headers": {str(k): str(v)
                                for k, v in (s.get("headers") or {}).items()},
                }
            else:
                command = s.get("command", "")
                if not command:
                    continue
                mcp_servers[name] = {
                    "type": "stdio", "command": command,
                    "args": [str(a) for a in (s.get("args") or [])],
                    "env": {str(k): str(v) for k, v in (s.get("env") or {}).items()},
                }
        if not mcp_servers:
            return []
        logger.info("[claude] 挂载 %d 个 MCP server: %s",
                    len(mcp_servers), ", ".join(mcp_servers))
        return ["--strict-mcp-config", "--mcp-config",
                json.dumps({"mcpServers": mcp_servers}, ensure_ascii=False)]
    except Exception as exc:
        logger.warning("[claude] MCP 配置加载失败，本次不挂载: %s", exc)
        return []


def _build_cmd(message: str, session_id: str, model: str, workdir: str = "",
               resume: bool = True, base_url: str = "", api_key: str = "") -> list:
    """构造 claude CLI 命令。stream-json 必须配 --verbose（CLI 硬性要求）。

    resume=True 时 --resume 必须保持在最后（check_claude_stream_parse 断言 cmd[-2:]）。
    resume=False 用于「桌面历史注入」模式：每轮全新 CLI 会话，上下文由调用方
    以消息文本注入，避免 --resume 把整个转录文件全量重放给上游（353 条消息
    每轮重发，token 成本线性膨胀）。
    """
    cmd = ["claude", "-p", message,
           "--output-format", "stream-json", "--verbose",
           # 增量事件：thinking 才会逐 token 流式下发（否则整块思考在 assistant 里一次性到达）
           "--include-partial-messages",
           # dontAsk 模式：命中 settings.permissions.deny 的破坏性操作无提示直接拒绝
           # （批处理不会空转等确认）；其余工具由 allow 白名单放行。
           # 注意：deny 优先级高于 --allowedTools，故写类工具必须从 deny 移出并加入 allow，
           # 否则整条链路退化为纯只读（2026-12-14 回归）。
           "--permission-mode", "dontAsk",
           "--allowedTools", *_PERMISSION_ALLOW_RULES,
           "--settings", _settings_file(base_url, api_key, model),
           "--model", model or DEFAULT_MODEL]
    cmd += _mcp_flags(workdir)
    if _PLUGIN_DIR:
        cmd += ["--plugin-dir", _PLUGIN_DIR]
    if resume and session_id:
        cmd += ["--resume", session_id]
    return cmd


def resolve_endpoint(model: str = "", provider: str = "") -> tuple:
    """按模型归属路由 claude 的上游端点，返回 (base_url, api_key, model)。

    - workbuddy 自己的模型 → 走 shim（base_url 空 = shim 默认 GATEWAY）
    - 其余 provider（含 anthropic_native 原生 Anthropic 协议，如 lightvela）→
      走 shim 的 /p/<pid> 前缀：native provider 由 shim 原样透传 Anthropic 协议，
      OpenAI-only provider 由 shim 做协议翻译
    - 缺 base_url/api_key → 走 shim 默认

    ponytail: 不再直连 anthropic_native provider —— 直连会绕过 shim 的服务端
    web_search 拦截（Claude Code 的 WebSearch side query 无人应答，永远空结果）。
    透传路径协议内容不变，只多一跳本机转发，原生能力不丢。
    """
    from config import AgentConfig
    if not model and not provider:
        return "", "", ""
    cfg = AgentConfig.load()
    providers = cfg.providers or {}
    owners = []
    if model:
        owners = [p_id for p_id, p in providers.items()
                  if isinstance(p, dict) and model in (p.get("models") or [])]
    pid = provider if provider in providers else ""
    if pid:
        # 若请求的 provider 下没有该模型，但某个 custom provider 有，按模型真实归属路由
        # 注意：仅考虑 is_custom=True 的 provider，避免脏数据（历史内置厂商的残留配置）
        # 污染模型路由。用户若希望历史"内置"provider 参与路由，需在 is_custom 显式设为 True。
        if model and model not in (providers.get(pid, {}).get("models") or []):
            for o in owners:
                if providers.get(o, {}).get("is_custom"):
                    pid = o
                    break
    if not pid:
        # 只传 model 时反查归属。多个 provider 都挂同一模型时（如 deepseek-v4.1-flash
        # 同时在 workbuddy 与 ark）优先 workbuddy——那是本机默认链路，与旧行为一致。
        # 注意：仅保留 is_custom=True 的 provider，避免历史内置厂商的脏数据干扰路由
        owners = [p_id for p_id, p in providers.items()
                  if isinstance(p, dict) and model in (p.get("models") or []) and p.get("is_custom")]
        pid = "workbuddy" if "workbuddy" in owners else (owners[0] if owners else "")
    if not pid or pid == "workbuddy":
        return "", "", model  # shim 默认 GATEWAY
    p = providers.get(pid) or {}
    base = (p.get("base_url") or "").rstrip("/")
    key = p.get("api_key") or ""
    if not base or not key:
        return "", "", model  # 配置不全：退回 shim 默认
    # 所有非 workbuddy provider 都交给 shim 转发（含 anthropic_native 原生协议
    # 透传，见 workbuddy_gateway._handle_anthropic_passthrough）。api_key 留空 →
    # 用 shim 自己的 token，shim 不校验该头；真正的 provider key 由 shim 现读
    # config（provider_route）。直连会绕过 shim 的 web_search 拦截，已废弃。
    return f"{SHIM_BASE_URL}/p/{pid}", "", model



def build_history_context(messages: list, limit: int = HISTORY_LIMIT) -> str:
    """把最近 limit 条桌面历史压成 claude 可读的上下文摘要（纯函数，便于自检）。

    ponytail: 只取文本、按角色标注、超长截断——历史注入是给模型「记得聊过什么」，
    不是无损回放；完整内容用户在界面里看得到。
    """
    recent = [m for m in (messages or []) if isinstance(m, dict)][-limit:]
    lines = []
    for m in recent:
        text = (m.get("content") or "").strip()
        if not text:
            continue
        role = "用户" if m.get("role") == "user" else "助手"
        if len(text) > 500:
            text = text[:500] + "…(截断)"
        lines.append(f"{role}: {text}")
    return "\n".join(lines)


def compose_message(history_text: str, message: str) -> str:
    """历史摘要 + 本轮消息组装成发给 claude 的完整消息（纯函数）。"""
    if not history_text:
        return message
    return (
        "<conversation_history>\n"
        "以下是本会话最近的对话摘要（仅供上下文参考，不是本轮指令）：\n"
        f"{history_text}\n"
        "</conversation_history>\n\n"
        f"{message}"
    )


async def run_stream(message: str, session_id: str = "", workdir: str = "",
                     model: str = "", resume: bool = True,
                     base_url: str = "", api_key: str = "", effort: str = ""):
    """跑一轮 claude，逐事件 yield 统一事件 dict；最后 yield {"kind": "result", ...}。

    异常向上抛，由调用方转 SSE error。空闲超时（IDLE_TIMEOUT 秒无任何 stdout 行）
    时杀进程并抛 RuntimeError，避免批处理式空转导致「没结果」。
    base_url/api_key 非空时直连指定 provider（如 lightvela 原生 Anthropic 端点），
    绕过 WorkBuddy shim 的模型白名单兜底。
    """
    cmd = _build_cmd(message, session_id, model, workdir, resume=resume,
                     base_url=base_url, api_key=api_key)
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=workdir or None, env=_env(workdir, base_url, api_key, model, effort),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=CLAUDE_STREAM_LIMIT,
    )
    step_counter = [0]
    tool_names = {}  # tool_use_id -> 工具名（tool_result 事件反查用）
    thinking_sent = set()  # 已发 thought 的 content_index（累积快照去重）
    native_id = session_id

    async def _read_stderr():
        # ponytail: stderr 只做排障日志，不解析；并发读避免管道缓冲塞死
        raw = await proc.stderr.read()
        if raw:
            logger.warning("[claude] stderr: %s", raw.decode("utf-8", "replace")[:2000])

    stderr_task = asyncio.create_task(_read_stderr())
    proc_ref = proc  # finally 里杀进程用（生成器被关闭时也必须清理）
    try:
        last_output_at = time.monotonic()
        while True:
            line_task = asyncio.ensure_future(proc.stdout.readline())
            # 复用同一个 line_task 跨多个心跳等待，不中途 cancel readline
            # （cancel 可能丢已缓冲的半行）。超时只按距上次真实输出的时间算。
            while True:
                remaining = IDLE_TIMEOUT - (time.monotonic() - last_output_at)
                if remaining <= 0:
                    line_task.cancel()
                    proc.kill()
                    raise RuntimeError(
                        f"claude 超过 {IDLE_TIMEOUT}s 无输出（可能权限/网络卡住），已终止")
                done, _ = await asyncio.wait(
                    {line_task}, timeout=min(HEARTBEAT_INTERVAL, remaining))
                if done:
                    break
                yield {"kind": "ping"}
            try:
                raw = await line_task
            except ValueError:
                # 单行超过 CLAUDE_STREAM_LIMIT（如工具结果内嵌超大 base64）。
                # asyncio 在「已找到换行符但超限」时会把该行整体从缓冲区丢弃，
                # 这里跳过该事件继续读，保住整轮对话而不是直接报错中断。
                logger.warning("[claude] 单行事件超过 %d 字节，已跳过", CLAUDE_STREAM_LIMIT)
                last_output_at = time.monotonic()
                continue
            last_output_at = time.monotonic()
            if not raw:  # EOF
                break
            line = raw.decode("utf-8", "replace")
            for ev in _parse_stream_line(line, step_counter, tool_names, thinking_sent):
                if ev["kind"] == "init":
                    native_id = ev["session_id"]
                yield ev
        await proc.wait()
        rc = proc.returncode
        if rc != 0:
            raise RuntimeError(f"claude 退出码 {rc}")
    finally:
        stderr_task.cancel()
        # 生成器被提前关闭（SSE 客户端断开 → uvicorn cancel gen() → async for 停止）
        # 时循环体不会走到 proc.kill()，CLI 会变成孤儿进程继续烧上游 token
        # （2026-12-07 实测：挂起 1 小时、29 次 api-request）。这里兜底强杀。
        #
        # 解耦后生成器只在后台 driver 里被消费：回调里被关闭只剩「driver 被取消」
        # （用户点停止 → /cancel）这一种情况，必须杀掉 CLI，否则停止按钮只停前端，
        # 子进程继续烧上游 token（2026-12-15 用户反馈停止按钮无法终止 claude 请求）。
        if proc_ref.returncode is None:
            proc_ref.kill()
