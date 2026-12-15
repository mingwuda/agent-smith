"""用户管理 —— 多用户工作空间隔离"""
import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Optional

# 数据根目录
DATA_DIR = Path.home() / ".desktop_agent"
USERS_DIR = DATA_DIR / "users"
USERS_JSON = USERS_DIR / "users.json"
WORKSPACE_BASE = Path.home() / "agent_workspace"


def _ensure():
    USERS_DIR.mkdir(parents=True, exist_ok=True)
    WORKSPACE_BASE.mkdir(parents=True, exist_ok=True)


def _all_users() -> dict:
    """读取 users.json: { "user_id": {"name": ..., "created_at": ...} }"""
    _ensure()
    if USERS_JSON.exists():
        try:
            return json.loads(USERS_JSON.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _write_users(users: dict):
    USERS_JSON.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")


def list_users() -> list[dict]:
    """列出所有用户"""
    return [{"id": uid, **info} for uid, info in _all_users().items()]


def get_user(user_id: str) -> Optional[dict]:
    users = _all_users()
    info = users.get(user_id)
    if not info:
        return None
    return {"id": user_id, **info}


def create_user(user_id: str, name: str = "", role: str = "") -> dict:
    """创建用户及其隔离目录"""
    _ensure()
    users = _all_users()
    if user_id in users:
        raise ValueError(f"用户 {user_id} 已存在")

    from datetime import datetime
    now = datetime.now().isoformat()
    info = {"name": name or user_id, "created_at": now, "role": role}
    users[user_id] = info
    _write_users(users)

    # 创建用户目录结构
    (USERS_DIR / user_id / "sessions").mkdir(parents=True, exist_ok=True)
    (USERS_DIR / user_id / "memory").mkdir(parents=True, exist_ok=True)
    (USERS_DIR / user_id / "usage").mkdir(parents=True, exist_ok=True)
    (WORKSPACE_BASE / user_id).mkdir(parents=True, exist_ok=True)

    return {"id": user_id, **info}


def delete_user(user_id: str) -> bool:
    """删除用户及其所有数据"""
    users = _all_users()
    if user_id not in users:
        return False
    del users[user_id]
    _write_users(users)
    # 删除用户目录
    user_dir = USERS_DIR / user_id
    if user_dir.exists():
        shutil.rmtree(user_dir)
    # 删除工作空间
    ws_dir = WORKSPACE_BASE / user_id
    if ws_dir.exists():
        shutil.rmtree(ws_dir)
    return True


# ── 路径工具 ──

def session_dir(user_id: str) -> Path:
    path = USERS_DIR / user_id / "sessions"
    path.mkdir(parents=True, exist_ok=True)
    return path


def usage_dir(user_id: str) -> Path:
    path = USERS_DIR / user_id / "usage"
    path.mkdir(parents=True, exist_ok=True)
    return path


def memory_dir(user_id: str) -> Path:
    path = USERS_DIR / user_id / "memory"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_workspace(user_id: str) -> str:
    ws = WORKSPACE_BASE / user_id
    ws.mkdir(parents=True, exist_ok=True)
    return str(ws)


# ── 用户级权限授权持久化（工作区外路径 / 已确认高危命令） ──
# ponytail: 单进程内用锁串行化读-改-写；permissions.json 按用户隔离。
# 已知边界：多进程同时改同一用户的权限不会合并（当前服务单进程运行）；
# 若未来多 worker，升级为文件锁或独立 SQLite。
_perms_lock = threading.Lock()


def _permissions_path(user_id: str) -> Path:
    return USERS_DIR / user_id / "permissions.json"


def _read_permission_state(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def load_permission_state(user_id: str) -> dict:
    """读取某用户的持久化授权状态（不存在/损坏时返回空字典）。"""
    with _perms_lock:
        return _read_permission_state(_permissions_path(user_id))


def update_permission_state(user_id: str, key: str, value: Any) -> None:
    """原子更新某用户 permissions.json 的单个键（保留其它键）。"""
    with _perms_lock:
        path = _permissions_path(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _read_permission_state(path)
        data[key] = value
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
