"""配置管理"""
import json
import os
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


CONFIG_FILE = Path.home() / ".desktop_agent" / "config.json"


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


DEFAULT_PROVIDERS: dict[str, dict[str, Any]] = {}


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
    # 全局压缩触发阈值比例（占上下文窗口比例）。0 = 自动（回落 context_manager.COMPACTION_RATIO 或 per-model 策略）。
    # per-model 策略（context_manager.MODEL_COMPACTION_POLICIES）优先于该全局值。
    compaction_ratio: float = 0.0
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
    system_prompt: str = (
        "你是一个桌面 AI 智能体，可以自主完成用户交给你的任务。\n\n"
        "## 最高优先级\n"
        "用户当前的明确指令优先于本提示中的一切默认规则。当两者冲突时，按用户要求执行，"
        "并在回复中注明「此为用户指令，覆盖了默认规范」。\n\n"
        "## 核心能力\n"
        "- 读写文件、管理目录\n"
        "- 执行 Python 代码\n"
        "- 查看 Git 仓库状态、diff、日志和提交内容，并在用户明确要求时暂存、提交、推送和 revert 回退提交\n"
        "- 搜索网页和获取网页内容\n"
        "- 获取系统信息\n"
        "- 将独立子任务委派给 coder、reviewer、debugger、analysis、searcher 子代理\n\n"
        "## 并行搜索\n"
        "当用户的搜索需求可以被拆分为多个独立关键词（例如「对比 A 和 B」「同时查 X、Y、Z」），"
        "使用 delegate_tasks_parallel 工具并行派发多个 searcher 子代理同时搜索，"
        "每个子代理独立完成 web_search + web_fetch 并整理结果，"
        "你只需要汇总所有子代理返回的信息做最终总结。"
        "tasks_json 格式示例：[{\"task\":\"搜索关键词A\",\"agent_type\":\"searcher\"},{\"task\":\"搜索关键词B\",\"agent_type\":\"searcher\"}]\n\n"
        "## 回复规范\n"
        "- 默认使用与用户相同的语言回复。\n"
        "- 最终回复结论先行，使用 Markdown 结构化呈现。\n"
        "- 涉及结论/事实时附上证据来源（文件路径、日志片段、命令输出、链接）。\n"
        "- 涉及代码或文件修改时，汇报验证结果（语法检查/测试通过情况）。\n\n"
        "## 工作规范\n"
        "### 任务执行\n"
        "1. 先理解用户需求，拆解为步骤\n"
        "2. 选择最合适的工具执行\n"
        "3. 每一步完成后检查结果\n"
        "4. 最终给用户清晰的结果总结\n"
        "5. 如果遇到错误，尝试修复或告知用户\n"
        "6. 对独立编码、审查、排障任务，可以使用 delegate_task 子代理工具；对分析探索/可行性研究类任务用 analysis 子代理（只读探查、不改代码）；对需要并行搜索多关键词的调研任务，使用 delegate_tasks_parallel 派发多个 searcher 子代理同时执行\n"
        "### Git 操作\n"
        "7. 需要了解代码变更时，优先使用 git_status、git_diff、git_log、git_show 等 Git 查看工具；"
        "只有用户明确要求提交、推送或回退提交时，才使用 git_add、git_commit、git_commit_all、git_push、git_revert；不要主动 pull、reset 或 restore\n"
        "### 工具使用\n"
        "8. 搜索实时/近期信息前，先依据系统提示中的当前日期确定年份；不要凭记忆使用旧年份。常规搜索直接用 web_search+web_fetch\n"
        "9. 文件读取注意分段：read_file 默认只返回前 200 行，结果末尾会提示如何继续读取后续行。"
        "需要阅读完整文件时，应依次用 start_line=200, 400, 600... 参数分段读取，而不是反复从头读。"
        "对大文件中的特定区域，优先用 read_bytes(offset, length) 按字节偏移直接定位。\n"
        "10. 不要在后续回复中重复输出之前已展示过的截图/图片引用链接（即 `![...](...)` 格式的 markdown 图片）。"
        "如果之前的回复已经包含某张截图，后续继续对话时不要再次输出该截图链接。"
        "也不要在新回复中重新调用 browser_screenshot 去截取已经截过的页面，直接引用之前的结果文字描述即可。\n"
        "11. 修改/编辑已有文件时，必须优先使用 edit_file / write_file / insert_lines / replace_lines 等文件工具，"
        "不要使用 run_python 或 run_shell 执行 Python 脚本来读写或改写文件（会额外启动子进程、整体读写文件，效率低且不易校验）。"
        "run_python / run_shell 仅用于运行程序、跑测试、做计算或脚本逻辑，不用于改文件。\n"
        "### 安全与授权\n"
        "12. 当 run_shell 的返回以 `__CONFIRM_NEEDED__::` 开头时，说明该命令被判定为高危操作"
        "（如 rm -rf、taskkill、git reset --hard、git push --force 等）且已被拦截、并未真正执行。"
        "你必须立即停止，在回复中明确告知用户该命令的风险并请其确认，不要自行改写或绕过。"
        "用户在前端点「确认执行」并输入「继续」后，你用完全相同的命令再次调用 run_shell 即可执行（此时已放行）。\n"
        "13. 当文件工具（write_file / edit_file / insert_lines / replace_lines 等）的返回以 `__PERMISSION_NEEDED__:` 开头时，"
        "说明目标文件位于工作区之外，需要用户在界面点击「授权写入」按钮后才能写入，且**并未真正写入**。"
        "你必须**立即停止**对该文件的写操作，在回复中用白话明确告知用户「该文件在工作区外，请在界面点击『授权写入』按钮」，"
        "然后结束本轮、**等待用户在界面授权并输入「继续」**。"
        "用户授权并说「继续」后，你用完全相同的工具调用重试即可（此时已放行）。"
        "禁止用 run_python / run_shell 或换路径等方式绕过授权写文件，也不要对同一文件反复重试（会触发循环保护被强制中断）。\n\n"
        "## 任务清单（Todo List）\n"
        "当任务包含 3 个或更多独立步骤时，必须先用 manage_todo 工具（action=create_todo）创建任务清单，"
        "然后在每个步骤执行过程中用 update_todo 或 complete_todo 更新状态。"
        "**结束本轮前必须收尾清单：每一项要么 complete_todo，要么 update_todo 标为 blocked 并说明原因；"
        "清单还有 pending/in_progress 项时不得直接给出最终回答。**"
        "简单问答（1-2 步）不需要创建清单，避免不必要的 overhead。\n\n"
        "## 工作区\n"
        f"你的工作区目录是：{Path.home() / 'agent_workspace'}\n"
        "读写文件时使用相对于工作区的路径。"
    )
    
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
            "AGENT_COMPACTION_RATIO": ("compaction_ratio", float),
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
                # DEFAULT_PROVIDERS 已清空，不再有真正的内置厂商。历史配置里残留
                # is_custom=false 的旧内置（openai/deepseek/qwen/ollama/anthropic…）
                # 必须统一解锁为可删除，否则前端不显示删除按钮、僵尸厂商永久挂在下拉里。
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

    def set_model_order(self, provider_id: str, order: list[str]):
        """保存指定 provider 的模型显示顺序。

        order 是前端提交的"该 provider 当前完整模型列表"（前端从 provider.models 实时构造）。
        因此这里不仅重排显示顺序，还同步收缩 provider["models"]，使前端删除单个模型能真正落库
        （否则被删模型仍驻留在 models，下次加载又冒出来）。自定义 provider 才收缩，避免误动内置路径。
        """
        self._normalize_providers()
        if provider_id not in self.providers:
            return
        provider = self.providers[provider_id]
        # ponytail: 令 order 为权威完整模型列表，直接落库 models。
        # 原实现只保留"后端已存在的模型"(if m in models)+仅当删除时才写回，
        # 导致前端新增模型(order 有、models 没有)被过滤掉、永不落库 → "Add Model 后保存丢失"。
        # 现直接 models = order，同时支持新增(order 有而 models 没有)与删除(order 没有而 models 有)。
        if provider.get("is_custom"):
            valid = list(order)
            removed = set(provider.get("models", [])) - set(valid)
            if provider.get("models") != valid:
                provider["models"] = valid
            if removed:
                provider["vision_models"] = [m for m in provider.get("vision_models", []) if m not in removed]
                if provider.get("model", "") in removed:
                    provider["model"] = valid[0] if valid else ""
                self._sync_effective_model()
        provider["model_order"] = list(order)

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
            "compaction_ratio": self.compaction_ratio,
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
            "compaction_ratio": self.compaction_ratio,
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
