"""Claude 权限配置回归测试（2026-12-14 只读退化事故）。

事故经过：上一版把 Write/Edit/NotebookEdit 放进 settings.permissions.deny，
配合 --permission-mode dontAsk，导致所有写操作被静默拒绝 —— claude 会话退化为
纯只读（用户实测：touch / printf> / cp / sed -i / python3 全被自动拒）。

关键事实（实测确认，勿"优化"掉）：
  - deny 优先级高于 --allowedTools：deny 里留着 "Write" 时，即使加
    --allowedTools Write 仍然 BLOCKED；去掉后立即 DONE 并真实落盘。
  - 因此写类工具不能出现在 deny 里，只能靠 allow 放行。

本测试锁定：deny 只装破坏性操作，写/读工具必须可放行。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent_core.main import app  # noqa: F401,E402  触发 sys.path 注入

from agent_core.claude_agent import (  # noqa: E402
    _build_cmd,
    _PERMISSION_ALLOW_RULES,
    _PERMISSION_DENY_RULES,
    _runtime_settings,
)

# 这些是"正常工作能力"，绝不能进 deny（进了就等于把会话阉成只读）
_MUST_NOT_DENY = {"Write", "Edit", "NotebookEdit", "Read", "Glob", "Grep", "Bash"}


def test_write_tools_are_not_denied():
    """写类工具不得出现在 deny 里（deny 优先级高于 allow，会直接废掉写能力）。"""
    denied_top = {r for r in _PERMISSION_DENY_RULES if "(" not in r}
    overlap = denied_top & _MUST_NOT_DENY
    assert not overlap, f"这些工具被 deny 会导致只读退化: {overlap}"


def test_write_tools_are_allowed():
    """写类工具必须在 allow 白名单里（dontAsk 下不在 allow 即拒）。"""
    for tool in ("Write", "Edit", "Read", "Bash"):
        assert tool in _PERMISSION_ALLOW_RULES, f"{tool} 不在 allow 白名单，会被无提示拒绝"


def test_destructive_commands_still_denied():
    """安全边界不能回退：破坏性命令仍必须被 deny。

    2026-12-16 口径调整：普通 `git push` 已放行（对齐主 agent 只拦强推），
    这里改断言"强推变体"被拦，而不是整条 git push。
    """
    # 无参数前缀的破坏性命令：整条命令都该拦（rm/mkfs/shutdown 没有安全变体）
    for danger in ("rm", "mkfs", "shutdown", "git reset"):
        assert any(
            r == f"Bash({danger}:*)" for r in _PERMISSION_DENY_RULES
        ), f"破坏性命令 {danger} 未被整条拦截"

    # git push：只拦强推（覆盖远程历史，不可逆），普通 push 放行
    force_rules = [
        r for r in _PERMISSION_DENY_RULES
        if r.startswith("Bash(git push --force") or r.startswith("Bash(git push -f")
    ]
    assert force_rules, "强推变体（--force / -f）必须被 deny"
    # 普通 git push（不带 --force/-f 前缀）不得被整条 deny，否则会退化成"推不了代码"
    assert not any(r == "Bash(git push:*)" for r in _PERMISSION_DENY_RULES), \
        "普通 git push 被整条 deny，推送能力丢失"


def _bash_denied_prefixes():
    """提取所有 Bash(...) 型 deny 规则的前缀（去掉 Bash( 与 :*) 外壳）。"""
    out = []
    for r in _PERMISSION_DENY_RULES:
        if not r.startswith("Bash("):
            continue
        inner = r[len("Bash("):]
        if inner.endswith(":*)"):
            inner = inner[:-len(":*)")]
        out.append(inner)
    return out


def test_normal_git_push_allowed_force_variants_denied():
    """锁定 git push 权限口径：普通推送放行，强推（含 --force-with-lease）被拦。

    Claude Code 的 `Bash(prefix:*)` 是前缀匹配：命令串以 prefix 开头即命中。
    本测试验证"我们下发的规则前缀集合"对各类 push 命令的覆盖关系正确——
    即普通 push 不命中任何前缀，--force/-f/--force-with-lease 都命中。
    """
    prefixes = _bash_denied_prefixes()

    def hit(cmd: str) -> bool:
        return any(cmd == p or cmd.startswith(p) for p in prefixes)

    # 普通推送：必须放行
    assert not hit("git push origin multi-agent"), "普通 git push 被误拦"
    assert not hit("git push -u origin main"), "git push -u 被误拦"
    # 强推变体：必须被拦
    assert hit("git push --force origin main"), "--force 未被拦"
    assert hit("git push -f origin main"), "-f 未被拦"
    # 用户要求确认的变体：--force-with-lease 以 "git push --force" 为前缀 → 应被拦
    assert hit("git push --force-with-lease origin main"), \
        "--force-with-lease 未被 --force 前缀规则覆盖"


def test_deny_and_allow_have_no_conflict():
    """同一条规则不能既在 allow 又在 deny（语义自相矛盾）。"""
    conflict = set(_PERMISSION_DENY_RULES) & set(_PERMISSION_ALLOW_RULES)
    assert not conflict, f"规则同时出现在 allow/deny: {conflict}"


def test_runtime_settings_carries_both_lists():
    """生成的 settings 文件必须同时带 deny 与 allow（缺 allow 会只读退化）。"""
    perms = _runtime_settings()["permissions"]
    assert perms.get("deny"), "settings 缺 deny，安全边界丢失"
    assert perms.get("allow"), "settings 缺 allow，会话会退化为只读"


def test_runtime_settings_skips_webfetch_preflight():
    """WebFetch 必须关闭 api.anthropic.com 域名预检，否则第三方 provider 下全部抓取失败。"""
    assert _runtime_settings().get("skipWebFetchPreflight") is True


def test_build_cmd_passes_allowed_tools():
    """命令行必须显式下发 --allowedTools，否则 dontAsk 下工具全被拒。"""
    cmd = _build_cmd("hi", "sid", "m", resume=False)
    assert "--allowedTools" in cmd, "命令行缺 --allowedTools"
    assert "--permission-mode" in cmd and "dontAsk" in cmd
    idx = cmd.index("--allowedTools")
    # --allowedTools 后面紧跟的连续元素即白名单，直到下一个 -- 开头的参数
    tools = []
    for tok in cmd[idx + 1:]:
        if tok.startswith("--"):
            break
        tools.append(tok)
    assert "Write" in tools and "Read" in tools, f"--allowedTools 白名单不完整: {tools}"


if __name__ == "__main__":
    test_write_tools_are_not_denied()
    test_write_tools_are_allowed()
    test_destructive_commands_still_denied()
    test_normal_git_push_allowed_force_variants_denied()
    test_deny_and_allow_have_no_conflict()
    test_runtime_settings_carries_both_lists()
    test_runtime_settings_skips_webfetch_preflight()
    test_build_cmd_passes_allowed_tools()
    print("✅ 全部断言通过")
