"""长期记忆工具"""
import json
from typing import Any

from langchain_core.tools import tool

from memory.local_memory import get_current_project, get_memory


def _value_to_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


# 技能约定的凭据 key：用户明确要求保存、供技能后续 recall 使用（如
# agnes-image-generator 的 agnes-image-api-key）。这些 key 绕过黑名单，
# 因为工作流依赖它们；其余凭据一律拒绝写入。
_ALLOWED_SECRET_KEYS = {"agnes-image-api-key"}


@tool
def remember(key: str, value: str, ttl: int = 0) -> str:
    """显式保存一条长期记忆。仅当用户明确要求“记住/以后记得/保存为偏好”时使用。不要保存密码、API Key、Cookie、Token 等敏感信息。ttl 为可选有效期（秒），0 表示永不过期。

    当前会话属于某个项目时，记忆会自动附带 project 标记（按项目隔离召回）；
    若这条记忆是全局通用的（与项目无关），可在 key 前加 "global:" 前缀豁免，如 key="global:用户偏好深色主题"。
    """
    if not key.strip():
        return "❌ 记忆 key 不能为空"
    if not value.strip():
        return "❌ 记忆内容不能为空"
    blocked = [
        "api key", "apikey", "password", "cookie", "token", "secret", "密码", "密钥", "令牌",
        "access_key", "access key", "bearer", "口令", "credential", "private key", "私钥",
    ]
    text = f"{key} {value}".lower()
    if key.strip().lower() not in _ALLOWED_SECRET_KEYS and any(word in text for word in blocked):
        return "❌ 这看起来像敏感凭据，不会写入长期记忆"
    key = key.strip()
    value = value.strip()
    ttl = ttl if ttl and ttl > 0 else None
    # 项目豁免：key 以 "global:" 开头 → 剥掉前缀，存为全局记忆（不带 project 标记）
    if key.lower().startswith("global:"):
        key = key[7:].strip() or key
        return get_memory().set(key, value, ttl=ttl)
    project = get_current_project()
    if project:
        # 附带 project 标记（dict 值），search_scoped 按它过滤实现「按项目精准命中」。
        # 存成 {"__value__"-free 的扁平 dict}：value 原文放 v 字段，检索打分对 dict 走 json.dumps，照常命中。
        payload = {"v": value, "project": project}
        return get_memory().set(key, payload, ttl=ttl)
    return get_memory().set(key, value, ttl=ttl)


@tool
def recall_memory(query: str, project: str = "", track: str = "", min_score: int = 0) -> str:
    """搜索长期记忆。需要查找用户偏好、长期约定、项目事实或常用环境信息时使用。

    项目维度：当前会话属于某个项目时，**默认只召回本项目 + 全局记忆**（project 字段
    匹配当前项目、或无 project 标记的全局记忆）。要跨项目检索传 project="*"；
    要查指定项目传对应 project_id。
    track: "user"（用户偏好/经验）或 "agent"（agent 完成任务沉淀的 Case/技能）；默认全部。
    min_score: 相关性阈值（>=0）。>0 时过滤掉仅因「子串偶然重合」命中的弱相关项。
      默认 0 表示不过滤。建议在有大量弱命中时调大（如 30）。

    本工具默认排除压缩归档（_ctx_old_）——那些是上下文压缩暂存的早期用户指令，
    不是经验/偏好/技能，避免模糊回忆时与真实记忆并列、淹没 agent 判断（P0-2）。
    """
    query = (query or "").strip()
    track = (track or "").strip().lower()
    proj = (project or "").strip()
    if proj == "*":
        # 显式跨项目：不带 project 过滤，走全局检索
        if track in ("user", "agent"):
            return get_memory().search_scoped(
                query, track=track, min_score=min_score, exclude_archive=True)
        return get_memory().search(query, min_score=min_score, exclude_archive=True)
    # 未显式指定项目时默认用当前请求上下文的项目（项目内 + 全局记忆）
    if not proj:
        proj = get_current_project()
    if not proj and track not in ("user", "agent"):
        return get_memory().search(query, min_score=min_score, exclude_archive=True)
    if not proj:
        return get_memory().search_scoped(
            query, track=track if track in ("user", "agent") else None,
            min_score=min_score, exclude_archive=True)
    return get_memory().search_scoped(
        query,
        track=track if track in ("user", "agent") else None,
        project=proj,
        min_score=min_score,
        exclude_archive=True,
    )


@tool
def forget_memory(key: str) -> str:
    """删除一条长期记忆。仅当用户明确要求忘记/删除某条记忆时使用。"""
    if not key.strip():
        return "❌ 记忆 key 不能为空"
    return get_memory().delete(key.strip())


@tool
def list_memories() -> str:
    """列出所有长期记忆 key。"""
    keys = get_memory().list_keys()
    return "\n".join(keys) if keys else "暂无长期记忆"


TOOLS = [remember, recall_memory, forget_memory, list_memories]
