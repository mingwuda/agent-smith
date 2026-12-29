"""WorkBuddy 凭据读取：兼容多种文件形态，按「最新有效者胜出」选取。

为什么需要这一层（真实故障，2026-12-07）
  WorkBuddy 桌面端登录态由 dsh-connect-workbuddy 插件解密并刷新，写进
  `~/.dsh/workbuddy-vault/{region}/{accountId}.json`（**明文、持续刷新**）。
  但 shim 历史上只读 `~/workbuddy-tokens/workbuddy-cn-tokens.json`——那是一份
  **一次性导出、不会自动更新** 的快照。结果：插件已刷到 2027-01-04 的新 token，
  shim 还在用 11-23 导出的旧 token，上游 401，而本地 JWT `exp` 明明没到，
  排障时会误判成「token 有效但上游拒绝」。

两种文件的结构不同，所以不能简单换路径：
  - 快照：{"accounts": [{"accessToken", "uid", "domain", ...}, ...]}
  - vault：{"auth": {"accessToken", "domain", ...}, "account": {"uid", ...}}

ponytail: 只做读取与形态适配，不做 token 刷新/写回——刷新是插件的职责，
本模块抄一份就是第二个真相源。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

HOME = os.path.expanduser("~")
# vault 目录（插件持续刷新），按区域分家：cn 面向国内网关 copilot.tencent.com，
# global 面向国际网关 www.workbuddy.ai。两个区账号不互通（token 不能跨区用），
# 所以 region 是显式参数：调用方按自己对接的网关选一个。
_VAULT_ROOT = Path(HOME) / ".dsh" / "workbuddy-vault"
_VAULT_DIR = _VAULT_ROOT / "cn"
# 一次性快照（历史路径，两种目录约定都被用过）
_SNAPSHOT_CANDIDATES = (
    Path(HOME) / "workbuddy-tokens" / "workbuddy-cn-tokens.json",
    Path(HOME) / ".workbuddy-tokens" / "workbuddy-cn-tokens.json",
)


def _vault_candidates() -> list[Path]:
    """vault 下所有 *.json。单个账号时通常只有一个；多账号时按 mtime 倒序取最新刷新的。"""
    try:
        return sorted(
            (p for p in _VAULT_DIR.glob("*.json") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []


def _vault_dir(region: str) -> Path:
    """区域的 vault 目录。cn 走默认常量，其余区域（global）走 _VAULT_ROOT/<region>。"""
    return _VAULT_DIR if region == "cn" else _VAULT_ROOT / region


def candidates(region: str = "cn") -> list[Path]:
    """候选文件列表，**vault 优先**（它会被插件持续刷新），其次是陈旧快照。"""
    if region == "cn":
        vault = _vault_candidates()
    else:
        vault = []
        try:
            vault = sorted(
                (p for p in _vault_dir(region).glob("*.json") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            pass
    return vault + [p for p in _SNAPSHOT_CANDIDATES if p.is_file()]


def _normalize(data: dict[str, Any]) -> dict[str, Any] | None:
    """把两种形态归一成 {accessToken, uid, domain}。取不到非空 accessToken 返回 None。"""
    # 形态 1：vault
    auth = data.get("auth")
    if isinstance(auth, dict) and isinstance(auth.get("accessToken"), str) and auth["accessToken"]:
        acct = data.get("account") or {}
        return {
            "accessToken": auth["accessToken"],
            "uid": acct.get("uid") or data.get("accountId") or "",
            "domain": auth.get("domain") or acct.get("domain") or "www.workbuddy.cn",
        }
    # 形态 2：快照
    accounts = data.get("accounts")
    if isinstance(accounts, list) and accounts and isinstance(accounts[0], dict):
        a = accounts[0]
        if isinstance(a.get("accessToken"), str) and a["accessToken"]:
            return {
                "accessToken": a["accessToken"],
                "uid": a.get("uid") or "",
                "domain": a.get("domain") or "www.workbuddy.cn",
            }
    return None


def load(region: str = "cn") -> tuple[dict[str, Any], Path]:
    """返回 (凭据, 来源文件)。

    WB_TOKEN_FILE 显式指定时不参与探测（尊重用户/运维的显式选择，且报错能指向真实路径）。
    按「最新有效者胜出」：vault（插件持续刷新）与快照按 exp 取最新；vault 文件过期时
    不再盲目返回它，而是让更新鲜的快照顶上。

    历史故障（2026-12-18）：11-04 插件登录后 vault 被刷到新 token，但 12-14
    宿主换 keyId 重新登录只更新加密 auth 文件，vault 停留陈旧——本端点
    仍取 vault（旧 token 上游 401，本地 exp 未到期）。此前 load() 是
    vault 目录里第一个文件命中即返回，导致陈旧 vault 永远压住新快照。
    ponytail: 仅按 exp 大小比较（同一账号同域名的 token 之间可直接比）；
    多账号/多域名场景下「最新」不一定「可用」，届时再按 uid+domain 分组。
    """
    env = os.getenv("WB_TOKEN_FILE")
    if env:
        p = Path(env)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        cred = _normalize(data) if data else None
        if cred:
            return cred, p
        raise FileNotFoundError(f"WB_TOKEN_FILE 指定的 {env} 无可用凭据")

    pool = []  # (path, cred)
    for p in candidates(region):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cred = _normalize(data)
        if cred:
            pool.append((p, cred))
    if not pool:
        tried = ", ".join(
            [str(_vault_dir(region) / "*.json")] + [str(p) for p in _SNAPSHOT_CANDIDATES]
        )
        raise FileNotFoundError(f"未找到可用的 WorkBuddy 凭据，已尝试: {tried}")
    pool.sort(key=lambda t: jwt_exp(t[1]["accessToken"]) or 0, reverse=True)
    p, cred = pool[0]
    return cred, p


def describe_source(region: str = "cn") -> str:
    """当前会选中的来源文件路径（供日志/同步提示展示，失败时返回首选候选）。"""
    env = os.getenv("WB_TOKEN_FILE")
    if env:
        return env
    c = candidates(region)
    return str(c[0]) if c else str(_SNAPSHOT_CANDIDATES[0])


def jwt_exp(token: str) -> int | None:
    """读 JWT 的 exp（秒）。不解密、不验签，只为判断本地有效期。"""
    import base64

    try:
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        return json.loads(base64.urlsafe_b64decode(seg)).get("exp")
    except Exception:
        return None
