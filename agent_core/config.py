"""配置管理"""
import json
import os
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


CONFIG_FILE = Path.home() / ".desktop_agent" / "config.json"


# 国内/本地 LLM 端点：靠 httpx 原生 NO_PROXY（域名后缀）直连，不走 env 代理（Clash 一关也不断）。
# 一处覆盖所有 httpx/OpenAI 客户端构造点（主模型 / 子代理 / 视觉 / 巡检 / commit message）。
_NO_PROXY_EXTRA = ("127.0.0.1", "localhost", "::1", ".cn", "deepseek.com", "volces.com", "opencode.ai")


def _sanitize_no_proxy():
    """归一 `[::1]` 并补全直连域名（模块导入即执行）。

    - `[::1]` → `::1`：httpx 0.28 把 `all://*[::1]` 当带端口的 URL → `Invalid port ':1]'`
      → ChatOpenAI 构造即抛异常 → agent=None → 每次对话 503「连接中断」。
    - 补全 `_NO_PROXY_EXTRA`：2026-12-21 Clash 一关（7890 无人监听），ark/deepseek/workbuddy
      全报 Connection error。httpx 原生支持 NO_PROXY 域名后缀，比在每个 ChatOpenAI 构造点
      注入 http_async_client 覆盖更全、改动更小。

    放在 config 而不是只改 ~/.zshrc：拉起 agent 的路径有 shell / 守护进程 /
    launchd 多种，旧环境变量会绕过新 shell 的配置；main / agent_init / subagents
    都早早导入 config，这里一次性覆盖所有来源，也避免把 main.py 撑过行数上限。
    """
    # 大小写两份归一化后写回同一个值，避免 NO_PROXY/no_proxy 不一致时 httpx
    # （urllib.getproxies 优先小写）选到缺条目的那一份。
    raw = ",".join(v for v in (os.environ.get("NO_PROXY"), os.environ.get("no_proxy")) if v)
    parts = []
    for tok in raw.split(","):
        tok = tok.strip().replace("[::1]", "::1")
        if tok and tok not in parts:
            parts.append(tok)
    for tok in _NO_PROXY_EXTRA:
        if tok not in parts:
            parts.append(tok)
    val = ",".join(parts)
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = val


_sanitize_no_proxy()


def _bundled_samples_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "agent_core" / "samples"
    return Path(__file__).parent / "samples"


def _split_path_list(raw: str) -> list[Path]:
    return [Path(p).expanduser() for p in raw.split(os.pathsep) if p.strip()]


def _env_bool(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def _env_list(value: str) -> list[str]:
    """逗号/分号分隔的环境变量 → 列表（用于 enabled_plugins 等列表型配置）。"""
    return [p.strip() for p in str(value).replace(";", ",").split(",") if p.strip()]


REASONING_EFFORT_VALUES = ("", "none", "minimal", "low", "medium", "high", "xhigh", "max")


def normalize_reasoning_effort(value: Any) -> str:
    """归一思考档位；白名单外统一回落空串（跟随默认）。"""
    effort = str(value or "").strip().lower()
    return effort if effort in REASONING_EFFORT_VALUES else ""


DEFAULT_PROVIDERS: dict[str, dict[str, Any]] = {}


_PROMPT_FILE = Path(__file__).parent.parent / "prompts" / "system.md"


def _default_system_prompt() -> str:
    """从 prompts/system.md 加载默认系统提示词（含 {{WORKSPACE}} 占位符替换）。

    资源化的动机：提示词主体原先是一个 2.4KB 的 Python 字符串字面量，改一个字要动
    代码且 dump 文件易与代码漂移。改为资源文件后可直接编辑；PyInstaller 打包时该
    文件随 agent_core 目录分发。文件缺失/读取失败时回退到内置最小提示，不影响启动。
    """
    ws = str(Path.home() / "agent_workspace")
    fallback = (
        "你是一个桌面 AI 智能体，可以自主完成用户交给你的任务。"
        "你的工作区目录是：" + ws + "，读写文件时使用相对于工作区的路径。"
        "修改已有文件时优先使用文件工具（write_file / edit_file 等），不要用 run_python / run_shell 改写文件。"
    )
    try:
        text = _PROMPT_FILE.read_text(encoding="utf-8").strip()
        if not text:
            return fallback
        return text.replace("{{WORKSPACE}}", ws)
    except Exception:
        return fallback



@dataclass
class AgentConfig:
    """Agent 配置"""
    
    # 模型配置
    model: str = "gpt-4o"
    api_key: str = ""
    base_url: str = ""
    active_provider: str = "openai"
    providers: dict[str, dict[str, Any]] = field(default_factory=lambda: deepcopy(DEFAULT_PROVIDERS))
    
    # 审核模型（从已有 providers 中选择）
    review_provider_id: str = ""
    review_model: str = ""
    
    # 工作区
    workspace: str = str(Path.home() / "agent_workspace")
    
    # Skills 目录
    skills_dir: str = ""
    
    # 服务器
    host: str = "127.0.0.1"
    port: int = 8899
    
    # 用量限制
    max_cost_per_day: float = 5.0
    recursion_limit: int = 60
    enable_loop_guard: bool = True  # 防循环检测（关闭后交由用户手动终止任务）
    enable_todo_guard: bool = True  # 任务清单收尾守卫（未收尾时提醒模型再走一轮）
    enable_self_evolution: bool = False  # 自进化（反馈捕获+失败反思+负向注入），默认关
    enable_self_healing: bool = False  # 守护进程运行时巡检自愈（控制面），默认关
    self_healing_interval_seconds: int = 600  # 巡检周期，默认 10min
    api_max_retries: int = 3
    api_timeout_seconds: float = 120.0
    # LLM 空闲看门狗：模型调用开始后，超过这么多秒没有产出「有效进展」chunk
    # （真实正文 / 工具调用 / 推理 token）即判超时。「空 keepalive chunk」不算进展——
    # 否则上游只发空心跳、真实首 token 永远不来时，看门狗会被空包一直重置而永不触发重试。
    llm_idle_timeout_seconds: float = 60.0
    # 空闲超时后的重试次数（仅就地重发 LLM 调用，不重启图/重跑工具；0 表示不重试）
    llm_idle_max_retries: int = 3
    # 单次 LLM 调用的硬墙钟上限（秒）：即便是有效进展也会刷新，作为兜底，
    # 必须明显大于 idle 重试总预算（idle × (retries+1) + 退避），否则会抢在重试序列结束前杀掉调用。
    llm_hard_timeout_seconds: float = 600.0
    # 外层空闲看门狗阈值（秒）：图/工具之外「完全无事件」超过该值即熔断整轮（此层无重试）。
    # 0 或未配置 = 自动按「内层 idle 重试总预算 + 余量」推导（agent_helpers.resolve_outer_idle_timeout）。
    # ⚠️ 该值必须 ≥ 内层总预算，否则会抢在内层重试序列跑完前熔断，使空闲重试实际失效。
    llm_timeout_seconds: float = 0.0
    # 限流(429)重试：上游回 rate limit 时不立即抛异常，固定等待该秒数后就地重试本次 LLM 调用
    llm_rate_limit_wait_seconds: float = 30.0
    # 限流重试的最大次数（0 表示不重试、直接抛）
    llm_rate_limit_max_retries: int = 3
    api_host_ips: str = ""
    context_window_tokens: int = 0
    # 单轮模型输出 token 上限（0 = 不限，沿用各 SDK 默认）。实测长上下文下模型会无限输出，
    # 单轮 chunk 破万、耗时 300s+，而超时看门狗因「一直有数据」永不触发，用户侧表现为卡死。
    llm_max_output_tokens: int = 8192
    # 全局压缩触发阈值比例（占上下文窗口比例）。0 = 自动（回落 context_manager.COMPACTION_RATIO 或 per-model 策略）。
    # per-model 策略（context_manager.MODEL_COMPACTION_POLICIES）优先于该全局值。
    compaction_ratio: float = 0.0

    # 主模型 reasoning.effort：空 = 不下发（跟随上游默认）。Ark Responses API
    # 支持 none/minimal/low/medium/high/xhigh/max；是否实际生效取决于模型。
    reasoning_effort: str = ""

    # claude 桥接（CLI 子进程）调参：仅 claude 会话生效。
    # claude_thinking_budget：注入 MAX_THINKING_TOKENS。0 = 不注入（CLI 自适应思考）；
    #   >0 = 限制思考 token 预算（2026-12-10 实测 glm-5.3-flash 同题：4100→2000 思考字符、35s→23s）。
    # claude_effort_level：注入 CLAUDE_CODE_EFFORT_LEVEL。"" = 跟随 CLI 默认，
    #   可选 low/medium/high/xhigh/max，下发 output_config.effort（上游是否感知取决于模型）。
    claude_thinking_budget: int = 0
    claude_effort_level: str = ""

    tavily_search_enabled: bool = False
    tavily_api_key: str = ""
    tavily_search_url: str = "https://api.tavily.com/search"
    anysearch_api_key: str = ""
    typesafe_api_key: str = ""
    # Jev 判别式上下文压缩：默认关闭，需先在设置页配置 TypeSafe API Key 再开启。
    # 开启后 context_manager 压缩时先让 Jev 判定旧工具组是否可删，再走既有分层。
    jev_compaction_enabled: bool = False

    # 插件：enabled_plugins = 已启用的插件 id 列表；plugin_dirs = 自定义插件目录
    # （os.pathsep 分隔，可叠加多个，等同 deepseek-harness 的 profile 层插件目录）。
    # 多个自定义目录与内置目录会做 id 去重（自定义目录优先于内置同名插件）。
    enabled_plugins: list[str] = field(default_factory=list)
    plugin_dirs: str = ""
    
    # 更新
    update_server: str = ""
    
    # MCP Server 配置
    mcp_servers: list[dict[str, Any]] = field(default_factory=list)
    # 默认系统提示词放在 prompts/system.md（资源文件），改提示词不再需要动代码。
    # {{WORKSPACE}} 占位符在 AgentConfig.__post_init__ / _load 时替换为实际工作区。
    # 文件缺失时回退到内置最小提示，保证 agent 仍可启动。
    system_prompt: str = field(default_factory=_default_system_prompt)
    
    @classmethod
    def load(cls) -> "AgentConfig":
        """从文件 + 环境变量加载配置（环境变量优先级更高）"""
        config = cls()
        file_data: dict[str, Any] = {}
        
        # 1. 从文件加载
        if CONFIG_FILE.exists():
            try:
                file_data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                for key, value in file_data.items():
                    if hasattr(config, key) and value is not None:
                        setattr(config, key, value)
            except (json.JSONDecodeError, OSError):
                pass
        
        # 2. 环境变量覆盖（优先级最高）
        env_map = {
            "LLM_MODEL": ("model", str),
            "LLM_API_KEY": ("api_key", str),
            "OPENAI_API_KEY": ("api_key", str),  # 兼容
            "LLM_BASE_URL": ("base_url", str),
            "OPENAI_BASE_URL": ("base_url", str),  # 兼容
            "LLM_PROVIDER": ("active_provider", str),
            "AGENT_WORKSPACE": ("workspace", str),
            "AGENT_SKILLS_DIR": ("skills_dir", str),
            "AGENT_HOST": ("host", str),
            "AGENT_PORT": ("port", int),
            "MAX_COST_PER_DAY": ("max_cost_per_day", float),
            "AGENT_RECURSION_LIMIT": ("recursion_limit", int),
            "AGENT_ENABLE_LOOP_GUARD": ("enable_loop_guard", _env_bool),
            "AGENT_SELF_EVOLUTION": ("enable_self_evolution", _env_bool),
            "AGENT_SELF_HEALING": ("enable_self_healing", _env_bool),
            "AGENT_SELF_HEALING_INTERVAL": ("self_healing_interval_seconds", int),
            "AGENT_JEV_COMPACTION_ENABLED": ("jev_compaction_enabled", _env_bool),
            "AGENT_ENABLED_PLUGINS": ("enabled_plugins", _env_list),
            "AGENT_PLUGIN_DIRS": ("plugin_dirs", str),
            "AGENT_API_MAX_RETRIES": ("api_max_retries", int),
            "AGENT_API_TIMEOUT_SECONDS": ("api_timeout_seconds", float),
            "AGENT_LLM_IDLE_TIMEOUT_SECONDS": ("llm_idle_timeout_seconds", float),
            "AGENT_LLM_IDLE_MAX_RETRIES": ("llm_idle_max_retries", int),
            "AGENT_LLM_HARD_TIMEOUT_SECONDS": ("llm_hard_timeout_seconds", float),
            "AGENT_LLM_TIMEOUT_SECONDS": ("llm_timeout_seconds", float),
            "AGENT_LLM_RATE_LIMIT_WAIT_SECONDS": ("llm_rate_limit_wait_seconds", float),
            "AGENT_LLM_RATE_LIMIT_MAX_RETRIES": ("llm_rate_limit_max_retries", int),
            "AGENT_API_HOST_IPS": ("api_host_ips", str),
            "AGENT_CONTEXT_WINDOW_TOKENS": ("context_window_tokens", int),
            "AGENT_LLM_MAX_OUTPUT_TOKENS": ("llm_max_output_tokens", int),
            "AGENT_COMPACTION_RATIO": ("compaction_ratio", float),
            "AGENT_REASONING_EFFORT": ("reasoning_effort", str),
            "TAVILY_SEARCH_ENABLED": ("tavily_search_enabled", _env_bool),
            "TAVILY_API_KEY": ("tavily_api_key", str),
            "TAVILY_SEARCH_URL": ("tavily_search_url", str),
            "ANYSEARCH_API_KEY": ("anysearch_api_key", str),
            "TYPESAFE_API_KEY": ("typesafe_api_key", str),
            "AGENT_UPDATE_SERVER": ("update_server", str),
            "ANTHROPIC_API_KEY": ("api_key", str),  # 兼容
            "ANTHROPIC_BASE_URL": ("base_url", str),  # 兼容
        }
        env_overrides = set()
        for env_key, (attr_name, cast_fn) in env_map.items():
            val = os.getenv(env_key)
            if val is not None:
                try:
                    setattr(config, attr_name, cast_fn(val))
                    env_overrides.add(attr_name)
                except (ValueError, TypeError):
                    pass

        legacy_keys = {"api_key", "model", "base_url"}
        apply_legacy = bool(legacy_keys.intersection(file_data) or legacy_keys.intersection(env_overrides))
        config._normalize_providers(apply_legacy=apply_legacy)
        config.recursion_limit = max(1, int(config.recursion_limit or 60))
        config.api_max_retries = max(0, int(config.api_max_retries or 0))
        config.api_timeout_seconds = max(60.0, float(config.api_timeout_seconds or 120.0))
        config.context_window_tokens = max(0, int(config.context_window_tokens or 0))
        # 压缩阈值比例：0=自动；合法区间 (0, 0.95]，越界则回落 0（自动）
        try:
            cr = float(config.compaction_ratio or 0)
            config.compaction_ratio = cr if 0 < cr <= 0.95 else 0.0
        except (ValueError, TypeError):
            config.compaction_ratio = 0.0

        config.reasoning_effort = normalize_reasoning_effort(config.reasoning_effort)

        # claude 桥接调参：思考预算非负（负数视为不注入）；effort 档位白名单外回落空（跟随 CLI 默认）
        try:
            config.claude_thinking_budget = max(0, int(config.claude_thinking_budget or 0))
        except (ValueError, TypeError):
            config.claude_thinking_budget = 0
        if (config.claude_effort_level or "").strip().lower() not in (
                "", "low", "medium", "high", "xhigh", "max"):
            config.claude_effort_level = ""
        
        # 3. 填充默认值
        if not config.skills_dir:
            config.skills_dir = str(_bundled_samples_dir())
        
        # 4. 初始化目录
        Path(config.workspace).mkdir(parents=True, exist_ok=True)
        for skills_dir in _split_path_list(config.skills_dir):
            skills_dir.mkdir(parents=True, exist_ok=True)
        
        return config

    def skills_root(self) -> Path:
        """技能根目录（唯一解析入口，供加载 / 审批 / 蒸馏写入共用）。

        ⚠️ 不要写成 `Path(self.skills_dir)` 再判真值：`Path("") == Path(".")`，它恒为真、
        且 `.exists()` 也恒为真 → 空配置会被当成进程 CWD（蒸馏产物会写进运行时工作目录），
        而"兜底"分支永远不会执行。必须**先判断原始字符串**。
        另：skills_dir 支持 os.pathsep 分隔的多路径（见 _split_path_list），
        写入目标取第一个（加载仍会遍历全部）。
        """
        raw = (self.skills_dir or "").strip()
        if raw:
            first = next((p for p in raw.split(os.pathsep) if p.strip()), "")
            if first:
                return Path(first).expanduser()
        return _bundled_samples_dir()

    def _normalize_providers(self, apply_legacy: bool = False):
        providers = deepcopy(DEFAULT_PROVIDERS)
        if isinstance(self.providers, dict):
            for provider_id, values in self.providers.items():
                if not isinstance(values, dict):
                    # 保留 __provider_order__ 等非 provider 条目（否则每次归一化都会丢排序）
                    providers[provider_id] = values
                    continue
                current = providers.setdefault(provider_id, {
                    "name": provider_id,
                    "api_key": "",
                    "model": "",
                    "base_url": "",
                    "models": [],
                    "is_custom": True,
                })
                current.update({k: v for k, v in values.items() if v is not None})
                current.setdefault("models", [])
                current.setdefault("name", provider_id)
                current.setdefault("api_key", "")
                current.setdefault("model", "")
                current.setdefault("base_url", "")
                # 保留用户显式设置的 is_custom；未设置时默认 custom（DEFAULT_PROVIDERS 已清空）
                if "is_custom" not in values:
                    current["is_custom"] = provider_id not in DEFAULT_PROVIDERS
                current.setdefault("vision_models", [])
        self.providers = providers

        if self.active_provider not in self.providers:
            # ponytail: DEFAULT_PROVIDERS 已清空，无内置回退，取第一个 provider 或空
            self.active_provider = next(iter(self.providers)) if self.providers else ""

        # 兼容旧配置和环境变量：只有显式提供顶层字段时，才写入当前厂商。
        if apply_legacy:
            active = self.providers.get(self.active_provider, {})
            if self.api_key:
                active["api_key"] = self.api_key
            if self.model:
                active["model"] = self.model
            if self.base_url:
                active["base_url"] = self.base_url

        self._sync_effective_model()

    def _sync_effective_model(self):
        active = self.providers.get(self.active_provider, {})
        self.api_key = str(active.get("api_key", "") or "")
        self.model = str(active.get("model", "") or "")
        self.base_url = str(active.get("base_url", "") or "")

    def update_provider(
        self,
        provider_id: str,
        api_key: str = "",
        model: str = "",
        base_url: str = "",
        provider_name: str = "",
    ):
        self._normalize_providers()
        if provider_id not in self.providers:
            self.providers[provider_id] = {
                "name": provider_name or provider_id,
                "is_custom": True,
                "api_key": "",
                "model": "",
                "base_url": "",
                "models": [],
            }
        self.active_provider = provider_id
        provider = self.providers[provider_id]
        if provider.get("is_custom") and provider_name:
            provider["name"] = provider_name
        if api_key:
            provider["api_key"] = api_key
        if model:
            provider["model"] = model
            models = provider.setdefault("models", [])
            if provider.get("is_custom") and model not in models:
                models.append(model)
        provider["base_url"] = base_url
        self._sync_effective_model()

    def set_provider_order(self, order: list[str]):
        """保存 provider 的显示顺序（用于前端拖拽排序）"""
        self._normalize_providers()
        valid_ids = [pid for pid in order if pid in self.providers and pid != "__provider_order__"]
        self.providers["__provider_order__"] = valid_ids

    def set_model_order(self, provider_id: str, order: list[str] | None = None):
        """保存指定 provider 的模型显示顺序/完整模型列表。

        - order=None: 仅按当前真实 models 更新 model_order，不清空 models（安全排序）。
        - order=list: 作为该 provider 的权威完整模型列表，新增/删除/重排一次落库。
        """
        self._normalize_providers()
        if provider_id not in self.providers:
            return
        provider = self.providers[provider_id]
        current_models = [str(m) for m in provider.get("models", [])]
        if order is None or not order:
            # ponytail: 空列表 = 安全排序（只基于当前已有模型生成 model_order），
            # 不清空 models。删除模型仍走 deleteModelFromProvider / set_model_order(order=[保留项]) 路径。
            # 升级路径：若需要"显式清空该厂商所有模型"，应传 order=['__CLEAR__'] 或新增专用方法。
            valid = list(current_models)
        else:
            # order 是完整模型列表：自定义 provider 全量落库；内置 provider 仅更新 model_order，
            # 不修改 models（防止脏数据污染内置厂商的真实模型清单）。
            valid = [m for m in order if m in current_models]
            if provider.get("is_custom"):
                valid = list(order)
                removed = set(current_models) - set(valid)
                if removed:
                    provider["models"] = valid
                    provider["vision_models"] = [m for m in provider.get("vision_models", []) if m not in removed]
                    if provider.get("model", "") in removed:
                        provider["model"] = valid[0] if valid else ""
                    self._sync_effective_model()
                elif valid != current_models:
                    provider["models"] = valid
                    if not provider.get("model", ""):
                        provider["model"] = valid[0]
                    self._sync_effective_model()
            else:
                # 内置 provider：model_order 记录完整 order（含新模型），models 不动
                valid = list(order)
        provider["model_order"] = valid

    def set_vision_models(self, provider_id: str, models: list[str]):
        """标记该 provider 下哪些模型支持图片输入（来自设置页的显式勾选）。"""
        self._normalize_providers()
        if provider_id not in self.providers:
            return
        # 只保留该 provider 真实存在的模型，避免脏数据
        valid = [m for m in models if m in self.providers[provider_id].get("models", [])]
        self.providers[provider_id]["vision_models"] = valid

    def delete_provider(self, provider_id: str):
        """删除自定义 Provider"""
        self._normalize_providers()
        if provider_id not in self.providers:
            raise ValueError(f"Provider '{provider_id}' 不存在")
        provider = self.providers[provider_id]
        if not provider.get("is_custom"):
            raise ValueError(f"内置 Provider '{provider_id}' 不可删除")
        del self.providers[provider_id]
        # 同步移除 order 数组中的条目
        order = self.providers.get("__provider_order__", [])
        if provider_id in order:
            order.remove(provider_id)
            self.providers["__provider_order__"] = order
        # 如果删除的是当前激活的 provider，取第一个或清空
        if self.active_provider == provider_id:
            self.active_provider = next(iter(self.providers)) if self.providers else ""
        self._sync_effective_model()

    def save(self):
        """保存配置到文件"""
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "active_provider": self.active_provider,
            "providers": self.providers,
            "api_key": self.api_key,
            "model": self.model,
            "base_url": self.base_url,
            "workspace": self.workspace,
            "skills_dir": self.skills_dir,
            "host": self.host,
            "port": self.port,
            "max_cost_per_day": self.max_cost_per_day,
            "recursion_limit": self.recursion_limit,
            "enable_loop_guard": self.enable_loop_guard,
            "enable_self_evolution": self.enable_self_evolution,
            "enable_self_healing": self.enable_self_healing,
            "self_healing_interval_seconds": self.self_healing_interval_seconds,
            "api_max_retries": self.api_max_retries,
            "api_timeout_seconds": self.api_timeout_seconds,
            "llm_idle_timeout_seconds": self.llm_idle_timeout_seconds,
            "llm_idle_max_retries": self.llm_idle_max_retries,
            "llm_hard_timeout_seconds": self.llm_hard_timeout_seconds,
            "llm_timeout_seconds": self.llm_timeout_seconds,
            "llm_rate_limit_wait_seconds": self.llm_rate_limit_wait_seconds,
            "llm_rate_limit_max_retries": self.llm_rate_limit_max_retries,
            "api_host_ips": self.api_host_ips,
            "context_window_tokens": self.context_window_tokens,
            "llm_max_output_tokens": self.llm_max_output_tokens,
            "compaction_ratio": self.compaction_ratio,
            "reasoning_effort": self.reasoning_effort,
            "claude_thinking_budget": self.claude_thinking_budget,
            "claude_effort_level": self.claude_effort_level,
            "tavily_search_enabled": self.tavily_search_enabled,
            "tavily_api_key": self.tavily_api_key,
            "tavily_search_url": self.tavily_search_url,
            "anysearch_api_key": self.anysearch_api_key,
            "typesafe_api_key": self.typesafe_api_key,
            "jev_compaction_enabled": self.jev_compaction_enabled,
            "enabled_plugins": list(self.enabled_plugins or []),
            "plugin_dirs": self.plugin_dirs,
            "review_provider_id": self.review_provider_id,
            "review_model": self.review_model,
            "update_server": self.update_server,
            "mcp_servers": self.mcp_servers,
        }
        CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def to_api_dict(self) -> dict:
        """返回给前端展示的配置（脱敏 API Key）"""
        self._normalize_providers()
        # 按 provider_order 排序（若不存在则保持字典序）
        raw_order = self.providers.get("__provider_order__", []) or []
        # 过滤掉 __provider_order__ 等内部键，避免它们被当成 provider 返回给前端
        ordered_ids = [pid for pid in (raw_order or list(self.providers.keys())) if not str(pid).startswith("__")]
        providers = {}
        for provider_id, provider in self.providers.items():
            if provider_id == "__provider_order__":
                continue
            api_key = str(provider.get("api_key", "") or "")
            providers[provider_id] = {
                "name": provider.get("name", provider_id),
                "is_custom": bool(provider.get("is_custom", False)),
                "model": provider.get("model", ""),
                "base_url": provider.get("base_url", ""),
                "models": provider.get("models", []),
                "model_order": provider.get("model_order", []),
                "vision_models": provider.get("vision_models", []),
                "api_key_configured": bool(api_key),
                "api_key_preview": api_key[:8] + "..." if len(api_key) > 8 else ("已设置" if api_key else "未设置"),
            }
        tavily_key = str(self.tavily_api_key or "")
        return {
            "active_provider": self.active_provider,
            "provider_name": self.providers.get(self.active_provider, {}).get("name", self.active_provider),
            "providers": providers,
            "provider_order": ordered_ids,
            "model": self.model,
            "api_key_configured": bool(self.api_key),
            "api_key_preview": self.api_key[:8] + "..." if len(self.api_key) > 8 else ("已设置" if self.api_key else "未设置"),
            "base_url": self.base_url,
            "workspace": self.workspace,
            "skills_dir": self.skills_dir,
            "host": self.host,
            "port": self.port,
            "max_cost_per_day": self.max_cost_per_day,
            "recursion_limit": self.recursion_limit,
            "enable_loop_guard": self.enable_loop_guard,
            "enable_self_evolution": self.enable_self_evolution,
            "enable_self_healing": self.enable_self_healing,
            "self_healing_interval_seconds": self.self_healing_interval_seconds,
            "api_max_retries": self.api_max_retries,
            "api_timeout_seconds": self.api_timeout_seconds,
            "llm_idle_timeout_seconds": self.llm_idle_timeout_seconds,
            "llm_idle_max_retries": self.llm_idle_max_retries,
            "llm_hard_timeout_seconds": self.llm_hard_timeout_seconds,
            "llm_timeout_seconds": self.llm_timeout_seconds,
            "llm_rate_limit_wait_seconds": self.llm_rate_limit_wait_seconds,
            "llm_rate_limit_max_retries": self.llm_rate_limit_max_retries,
            "api_host_ips": self.api_host_ips,
            "context_window_tokens": self.context_window_tokens,
            "llm_max_output_tokens": self.llm_max_output_tokens,
            "compaction_ratio": self.compaction_ratio,
            "claude_thinking_budget": self.claude_thinking_budget,
            "claude_effort_level": self.claude_effort_level,
            "tavily_search_enabled": bool(self.tavily_search_enabled),
            "tavily_api_key_configured": bool(tavily_key),
            "tavily_api_key_preview": tavily_key[:8] + "..." if len(tavily_key) > 8 else ("已设置" if tavily_key else "未设置"),
            "tavily_search_url": self.tavily_search_url or "https://api.tavily.com/search",
            "anysearch_api_key_configured": bool(self.anysearch_api_key),
            "anysearch_api_key_preview": self.anysearch_api_key[:8] + "..." if len(self.anysearch_api_key) > 8 else ("已设置" if self.anysearch_api_key else "未设置"),
            "typesafe_api_key_configured": bool(self.typesafe_api_key),
            "typesafe_api_key_preview": self.typesafe_api_key[:8] + "..." if len(self.typesafe_api_key) > 8 else ("已设置" if self.typesafe_api_key else "未设置"),
            "jev_compaction_enabled": bool(self.jev_compaction_enabled),
            "enabled_plugins": list(self.enabled_plugins or []),
            "plugin_dirs": self.plugin_dirs,
            "review_provider_id": self.review_provider_id,
            "review_model": self.review_model,
            "update_server": self.update_server,
        }
