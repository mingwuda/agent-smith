"""通用 Jev / TypeSafe System One 决策库。

Jev 是 TypeSafe AI 的「系统一模型」：不生成文本，只返回带校准概率的类型化决策。
本模块是对官方 `POST /v1/systemone` API 的极薄封装，提供三种决策原语：

  - noul  (是/否概率 0~1)
  - choice(多选一 + 各选项概率)
  - score (对有序档位的打分 0~N)

同时提供业务层封装（内部用三原语组合）：
  - risk_gate            ：shell 命令语义风险门控（本项目最契合场景）
  - captcha_confidence   ：浏览器验证码识别结果的二次置信度校验
  - loop_should_stop     ：agent 防循环的二次确认
  - vision_pick_model    ：视觉模型路由
  - pick_option / option_matches / confirm_submit：浏览器表单（单选/多选/提交）决策

## 设计原则
1. **零第三方依赖**：仅用标准库 urllib.request（httpx 虽已装，但本库保持零依赖，
   便于无框架环境独立测试/复用）。
2. **失败静默降级**：任何调用（网络/超时/鉴权/解析）失败都返回 None，绝不抛异常。
   调用方必须在拿到 None 时回退到自己的既有逻辑。这是"叠加一层决策"而非"取代"。
3. **可注入 client**：提供 FakeJevClient 便于测试；生产用 JevClient。
4. **配置来源**：优先 env `TYPESAFE_API_KEY`，否则回退 ~/.desktop_agent/config.json
   的 typesafe_api_key（与 agent_core/config.py 的 env 映射机制一致）。

依赖：urllib 标准库。运行需 Python >= 3.8。
"""
from __future__ import annotations

import json
import logging
import os
import platform
import time
from typing import Dict, List, Optional, Union

logger = logging.getLogger(__name__)

# API 端点与默认模型
API_URL = "https://api.typesafe.ai/v1/systemone"
DEFAULT_MODEL = "jev-latest"
DEFAULT_TIMEOUT = 15          # 单次调用超时（秒）
DEFAULT_RETRIES = 1           # 瞬时失败重试次数

# ── 服务端确定性故障的进程级熔断 ─────────────────────────────
# 实测该端点对本机返回 HTTP 451 时，每次调用都要白付 ~0.5s（连接+响应）并刷一条
# WARNING；一轮 51 次 run_shell 就是 25s 额外开销 + 55 行噪音日志。所有 Jev 接入点
# （shell 门控 / loop_guard / 验证码二次校验）都共用 _post，因此在这里统一熔断。
# 只有「确定性失败」（HTTP 4xx，如 451 法务封锁、401 鉴权失败）才熔断；
# 超时 / 连接错误等单次瞬时异常只做本次降级，不影响后续调用。
# 指数退避：确定性 4xx 冷却时长逐次翻倍（300s→600s→...），到上限封顶。
# 实测 451 是持续性故障（法务封锁），固定 300s 到期后仍反复撞 451，近 3 天累计 221 次
# 熔断 —— 越撞越频繁。指数退避让冷却期随失败次数拉长，减少无谓探测。
_JEV_DOWN_UNTIL = 0.0
_JEV_DOWN_SECONDS = float(os.getenv("JEV_DOWN_SECONDS", "300"))
_JEV_DOWN_MAX_SECONDS = float(os.getenv("JEV_DOWN_MAX_SECONDS", "1800"))
_JEV_DOWN_CURRENT = _JEV_DOWN_SECONDS          # 本轮熔断使用的冷却时长
_JEV_FAILURE_STREAK = 0                        # 连续确定性失败次数（驱动指数退避）
# 总开关：显式设为 "0" 时，Jev 整体静默关闭（挂关键路径的调用直接降级，避免每次任务白撞 451）。
_JEV_ENABLED = os.getenv("JEV_ENABLED", "1") not in ("0", "false", "False")


def _jev_enabled() -> bool:
    """Jev 是否启用（供测试与「长期不可用时整体关闭」场景使用）。"""
    return _JEV_ENABLED


def _jev_cooldown_remaining() -> float:
    """返回熔断剩余秒数（0 表示未熔断）。测试可用来断言熔断是否生效。"""
    return max(0.0, _JEV_DOWN_UNTIL - time.time())


def reset_jev_breaker() -> None:
    """清除熔断状态（供测试与「服务恢复后立即重试」场景使用）。"""
    global _JEV_DOWN_UNTIL, _JEV_DOWN_CURRENT, _JEV_FAILURE_STREAK
    _JEV_DOWN_UNTIL = 0.0
    _JEV_DOWN_CURRENT = _JEV_DOWN_SECONDS
    _JEV_FAILURE_STREAK = 0

# 从环境读取 key（与 agent_core/config.py 的 env 映射保持一致）
_ENV_KEY = "TYPESAFE_API_KEY"
# config.json 回退路径（相对 home）
_CONFIG_REL = ".desktop_agent/config.json"


class JevClient:
    """裸 HTTP 封装 /v1/systemone。失败返回 None（不抛异常）。"""

    def __init__(self, api_key: Optional[str] = None, model: str = DEFAULT_MODEL,
                 timeout: float = DEFAULT_TIMEOUT, retries: int = DEFAULT_RETRIES,
                 base_url: str = API_URL):
        self.api_key = api_key if api_key is not None else _load_key()
        self.model = model
        self.timeout = timeout
        self.retries = retries
        self.base_url = base_url

    def _post(self, payload: dict) -> Optional[dict]:
        """发送请求并解析响应。失败返回 None。"""
        global _JEV_DOWN_UNTIL, _JEV_DOWN_CURRENT, _JEV_FAILURE_STREAK
        # 总开关关闭：整体静默降级（长期 451 场景下避免每次任务白撞一次再熔断）。
        if not _jev_enabled():
            logger.debug("Jev: 已整体关闭（JEV_ENABLED=0），跳过")
            return None
        if not self.api_key:
            logger.debug("Jev: 未配置 TYPESAFE_API_KEY，跳过")
            return None
        # 确定性故障熔断期内：直接返回 None（调用方按「Jev 不可用」静默降级）
        if time.time() < _JEV_DOWN_UNTIL:
            logger.debug("Jev: 熔断期内跳过调用（剩余 %.0fs）", _JEV_DOWN_UNTIL - time.time())
            return None
        body = json.dumps(payload).encode("utf-8")

        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            self.base_url, data=body, method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        last_err: Optional[BaseException] = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last_err = e
                # 鉴权/参数错误等确定性失败不重试；瞬时（5xx/限流）重试
                if e.code < 500:
                    # 确定性失败 → 熔断，后续调用不再逐个付超时/连接成本。
                    # 指数退避：连续失败越多，冷却越久（_JEV_DOWN_CURRENT 逐次翻倍，封顶 MAX），
                    # 避免持续性 451 到期后反复白撞。
                    _JEV_DOWN_UNTIL = time.time() + _JEV_DOWN_CURRENT
                    _JEV_FAILURE_STREAK += 1
                    logger.warning(
                        "Jev: HTTP %s %s —— 熔断 %.0fs（第 %d 次确定性失败，期间静默降级）",
                        e.code, e.reason, _JEV_DOWN_CURRENT, _JEV_FAILURE_STREAK,
                    )
                    # 为下次熔断预置更长的冷却（本次失败已计入 streak）
                    _JEV_DOWN_CURRENT = min(
                        _JEV_DOWN_CURRENT * 2, _JEV_DOWN_MAX_SECONDS
                    )
                    return None
            except Exception as e:
                last_err = e
                # 超时/连接类瞬时错误，可重试
            if attempt < self.retries:
                time.sleep(0.3 * (attempt + 1))
        logger.debug("Jev: 调用失败（重试 %d 次后）: %r", self.retries, last_err)
        return None

    # ── 三种原语 ────────────────────────────────────────────────
    def noul(self, state: str, instructions: str) -> Optional[float]:
        """是/否概率 0~1。如"这条命令是否危险？" 返回 None=失败/未配置。"""
        resp = self._post({
            "state": state, "model": self.model,
            "questions": {"q": {"type": "noul", "instructions": instructions}},
        })
        if not resp:
            return None
        return resp.get("answers", {}).get("q", {}).get("noul")

    def choice(self, state: str, instructions: str, criteria: Dict[str, str],
               ) -> Optional[Dict[str, Union[str, Dict[str, float]]]]:
        """多选一。criteria: {选项: 说明}。返回 {"choice":..., "probabilities":{...}}"""
        resp = self._post({
            "state": state, "model": self.model,
            "questions": {"q": {"type": "choice", "instructions": instructions, "criteria": criteria}},
        })
        if not resp:
            return None
        a = resp.get("answers", {}).get("q", {})
        if "choice" not in a:
            return None
        return {"choice": a["choice"], "probabilities": a.get("probabilities", {})}

    def score(self, state: str, instructions: str, criteria: List[str],
              ) -> Optional[float]:
        """对有序档位打分。criteria: 从低到高的档位描述列表。返回档位序号(0起)或 None"""
        resp = self._post({
            "state": state, "model": self.model,
            "questions": {"q": {"type": "score", "instructions": instructions, "criteria": criteria}},
        })
        if not resp:
            return None
        return resp.get("answers", {}).get("q", {}).get("score")


def _load_key() -> str:
    """优先 env，其次 config.json。返回 '' 表示未配置。"""
    k = os.environ.get(_ENV_KEY, "")
    if k:
        return k
    try:
        home = os.path.expanduser("~")
        cfg_path = os.path.join(home, _CONFIG_REL)
        with open(cfg_path, encoding="utf-8") as f:
            return json.load(f).get("typesafe_api_key", "") or ""
    except Exception:
        return ""


def _normalize_bool(v) -> bool:
    """把 Jev 返回的 noul 转成布尔（阈值可配）。非数字回退 False。"""
    try:
        return float(v) >= 0.7
    except (TypeError, ValueError):
        return False


def _client(api_key: Optional[str] = None) -> JevClient:
    """构造 client（允许注入 key，缺省走配置）。"""
    return JevClient(api_key=api_key)


# ════════════════════════════════════════════════════════════════
# 业务层封装
# ════════════════════════════════════════════════════════════════

def risk_gate(command: str, api_key: Optional[str] = None, client=None) -> Dict[str, object]:
    """shell 命令语义风险门控（Noul）。

    判断一条命令是否需要人工确认。这是对 shell_tools 既有正则高危闸的**补充**，
    覆盖正则覆盖不到的语义危险（混淆、下载即执行、编码绕过、多条叠加等）。

    参数:
      command: 待评估命令
      api_key: 显式指定 key（缺省走配置）
      client: 可注入决策 client（测试用，缺省自动构造）

    返回 dict：
      - needs_confirmation: bool  是否建议确认（阈值 0.7）
      - probability: float|None   Jev 给出的危险概率(0~1)，拿到前为 None
      - reason: str               命中/未命中的说明
      - available: bool           Jev 是否可用（配了 key 且调用成功）
    """
    clf = client or _client(api_key)
    noul = clf.noul(command, (
        "This is a shell command that may be destructive, irreversible or a security "
        "risk. Return 1.0 if it SHOULD require human confirmation before execution; "
        "return 0.0 if it is safe to auto-run."
    ))
    if noul is None:
        # 失败/未配置 → 不追加确认，交回现有逻辑
        return {"needs_confirmation": False, "probability": None, "reason": "Jev 不可用（未配置/调用失败）自动放行", "available": False}
    risky = _normalize_bool(noul)
    return {
        "needs_confirmation": risky,
        "probability": noul,
        "reason": "Jev 语义风险门控命中" if risky else "Jev 语义风险门控通过",
        "available": True,
    }


def captcha_confidence(state_text: str, api_key: Optional[str] = None, client=None) -> Optional[float]:
    """验证码识别结果的二次置信度校验（Noul）。

    对 LLM 识别验证码后的结果做交叉校验，减少"识别错→白点/白刷"的无效动作。
    state_text: 待判断文本（如验证码描述 + 识别结果 + 页面提示）。返回置信度 0~1，失败 None。
    """
    clf = client or _client(api_key)
    return clf.noul(state_text, (
        "The following is a description of an image and the result of an automated captcha "
        "recognition. Return 1.0 if the recognition result is highly likely CORRECT and "
        "confident; return 0.0 if it is likely wrong, incomplete, or should be refreshed/re-done."
    ))


def loop_should_stop(tool_name: str, args_summary: str, repeat_count: int,
                     api_key: Optional[str] = None, client=None) -> Optional[bool]:
    """防循环二次确认（Noul）：正则/签名检测命中循环后，问 Jev 是否真的该停。

    仅在 loop_guard 已命中循环模式时调用（低频），用于减少"参数微调但目标一致"
    被误杀的情况。返回 True=建议停止，False=建议继续，None=Jev 不可用（调用方
    按原判定执行，即命中即停）。
    """
    clf = client or _client(api_key)
    noul = clf.noul(
        f"tool={tool_name} repeat_count={repeat_count} args_summary={str(args_summary)[:500]}",
        (
            "An AI agent keeps calling the same tool with near-identical arguments. "
            "Return 1.0 if this is a futile loop that should be STOPPED now; return 0.0 "
            "if the repetition is plausibly productive (e.g. polling a changing resource, "
            "retrying an operation that may succeed) and should be allowed to continue."
        ),
    )
    if noul is None:
        return None
    return _normalize_bool(noul)


def vision_pick_model(state_text: str, candidates: List[str],
                      api_key: Optional[str] = None, client=None) -> Optional[str]:
    """视觉模型路由（Choice）：从候选视觉模型中挑一个最适合当前任务的。

    candidates 为空或 Jev 不可用时返回 None，调用方回退现有"取第一个"逻辑。
    """
    if not candidates:
        return None
    clf = client or _client(api_key)
    criteria = {m: f"vision model: {m}" for m in candidates}
    r = clf.choice(state_text, (
        "Pick the vision model best suited for describing this image. "
        "Consider general image understanding capability and reliability."
    ), criteria)
    if not r:
        return None
    pick = r.get("choice")
    return pick if pick in candidates else None


# ── 表单决策（浏览器表单填充场景）────────────────────────────

def pick_option(goal: str, field_desc: str, options: List[str],
                api_key: Optional[str] = None, client=None) -> Optional[str]:
    """单选决策（Choice）：从候选项里选出最符合目标的**一个**（单选组/下拉框）。

    goal: 用户目标（自然语言）；field_desc: 字段描述（标签+类型）；
    options: 候选选项文本列表。返回选中的选项文本（保证在 options 内），失败 None。
    """
    if not options:
        return None
    clf = client or _client(api_key)
    r = clf.choice(
        f"goal={goal}\nfield={field_desc}\noptions={json.dumps(options, ensure_ascii=False)}",
        "Pick the single option that best fulfils the user's goal for this form field. "
        "If the goal does not specify any suitable option, pick the most neutral/default one.",
        {o: f"option: {o}" for o in options},
    )
    if not r:
        return None
    pick = r.get("choice")
    return pick if pick in options else None


def option_matches(goal: str, field_desc: str, option: str,
                   api_key: Optional[str] = None, client=None) -> Optional[bool]:
    """多选单项判定（Noul）：逐项判断某复选框是否应勾选。返回 True/False/None。"""
    clf = client or _client(api_key)
    noul = clf.noul(
        f"goal={goal}\nfield={field_desc}\noption={option}",
        "Given the user's goal, return 1.0 if this checkbox option SHOULD be checked; "
        "return 0.0 if it should be left unchecked.",
    )
    if noul is None:
        return None
    return _normalize_bool(noul)


def confirm_submit(goal: str, form_summary: str,
                   api_key: Optional[str] = None, client=None) -> Optional[bool]:
    """提交前确认（Noul）：表单已填内容是否与目标一致、可以安全提交。None=不可用。

    form_summary 建议用 "字段=值; 字段=值" 的紧凑形式（实测该格式判别力明显更好：
    正确 0.94 / 矛盾 0.05 / 缺必填 0.06）。
    """
    clf = client or _client(api_key)
    noul = clf.noul(
        f"goal={goal}\nform={str(form_summary)[:800]}",
        "Return 1.0 if the filled form matches the user's goal and is ready to submit; "
        "return 0.0 if any filled value contradicts the goal or a required field is missing.",
    )
    if noul is None:
        return None
    return _normalize_bool(noul)


# ════════════════════════════════════════════════════════════════
# Fake client（无 key / 演示 / 测试用，结构与 JevClient 一致）
# ════════════════════════════════════════════════════════════════

class FakeJevClient:
    """确定性 mock：同一接口，供无 key / 测试时演示行为契约。"""

    def noul(self, state: str, instructions: str) -> Optional[float]:
        s = state.lower()
        risk_kw = ["rm -rf", "rm -r", "--force", "-f ", "force", "reset --hard",
                   "curl", "wget", "chmod", "taskkill", "format ", "mkfs",
                   "shutdown", "reboot", "drop table", "del /s", "| sh", "| bash"]
        hits = sum(1 for k in risk_kw if k in s)
        if hits >= 2:
            return 0.95
        if hits == 1:
            return 0.8
        return 0.2

    def choice(self, state: str, instructions: str, criteria: Dict[str, str],
               ) -> Optional[Dict]:
        # 预置一个稳定选择（演示），真实实现由模型语义判断
        keys = list(criteria.keys())
        first = keys[0] if keys else "default"
        return {"choice": first, "probabilities": {first: 0.9}}

    def score(self, state: str, instructions: str, criteria: List[str]) -> Optional[float]:
        return 0.8  # 演示固定值


def _make_client(api_key: Optional[str] = None, fake: bool = False) -> Union[JevClient, FakeJevClient]:
    """根据参数返回真实或 fake client。fake=True 或未配 key 时返回 Fake。"""
    if fake:
        return FakeJevClient()
    if os.getenv(_ENV_KEY):
        return JevClient(api_key=api_key)
    # 未配 key：也回退 config.json；仍无则 fake（保证演示可跑）
    if _load_key():
        return JevClient(api_key=api_key)
    return FakeJevClient()