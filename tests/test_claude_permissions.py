"""Claude 权限配置回归测试。

历史事故（2026-12-14）：上一版把 Write/Edit/NotebookEdit 放进 settings.permissions.deny，
配合 --permission-mode dontAsk，导致所有写操作被静默拒绝 —— claude 会话退化为
纯只读（用户实测：touch / printf> / cp / sed -i / python3 全被自动拒）。

关键事实（实测确认，勿"优化"掉）：
  - deny 优先级高于 --allowedTools：deny 里留着 "Write" 时，即使加
    --allowedTools Write 仍然 BLOCKED；去掉后立即 DONE 并真实落盘。
  - 因此写类工具不能出现在 deny 里，只能靠 allow 放行。

2026-12-27 口径调整：破坏性命令从「deny 硬拒」改为「ask 询问」——配合
--permission-mode manual + --permission-prompt-tool stdio，CLI 发
control_request(can_use_tool)，前端确认卡片放行（见 test_claude_permission_ask.py）。
allow 白名单保留：常规开发操作不该每次都弹确认。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent_core.main import app  # noqa: F401,E402  触发 sys.path 注入

from agent_core.claude_agent import (  # noqa: E402
    _build_cmd,
    _PERMISSION_ALLOW_RULES,
    _PERMISSION_ASK_RULES,
    _runtime_settings,
)

# 这些是"正常工作能力"，绝不能因 ask 而每次都要确认（进了 ask 就等于每步弹卡片）
_MUST_NOT_ASK = {"Write", "Edit", "NotebookEdit", "Read", "Glob", "Grep", "Bash"}


def test_write_tools_are_not_asked():
    """写类工具不得出现在 ask 里（整条工具级的 ask 会让每个写操作都弹确认卡片）。"""
    asked_top = {r for r in _PERMISSION_ASK_RULES if "(" not in r}
    overlap = asked_top & _MUST_NOT_ASK
    assert not overlap, f"这些工具被整条 ask 会导致每步都要确认: {overlap}"


def test_write_tools_are_allowed():
    """写类工具必须在 allow 白名单里（manual 下不在 allow 就要弹确认）。"""
    for tool in ("Write", "Edit", "Read", "Bash"):
        assert tool in _PERMISSION_ALLOW_RULES, f"{tool} 不在 allow 白名单，每步都会被询问"


def test_destructive_commands_require_confirm():
    """安全边界不能回退：破坏性命令仍必须命中 ask（弹确认，不会静默执行）。

    2026-12-16 口径调整：普通 `git push` 已放行（对齐主 agent 只拦强推），
    这里改断言"强推变体"被拦，而不是整条 git push。
    """
    for danger in ("rm", "mkfs", "shutdown", "git reset"):
        assert any(
            r == f"Bash({danger}:*)" for r in _PERMISSION_ASK_RULES
        ), f"破坏性命令 {danger} 未进入确认列表"

    force_rules = [
        r for r in _PERMISSION_ASK_RULES
        if r.startswith("Bash(git push --force") or r.startswith("Bash(git push -f")
    ]
    assert force_rules, "强推变体（--force / -f）必须进入确认列表"
    # 普通 git push（不带 --force/-f 前缀）不得被整条 ask，否则每推一次都要确认
    assert not any(r == "Bash(git push:*)" for r in _PERMISSION_ASK_RULES), \
        "普通 git push 被整条 ask，推送能力丢失"


def _bash_ask_prefixes():
    """提取所有 Bash(...) 型 ask 规则的前缀（去掉 Bash( 与 :*) 外壳）。"""
    out = []
    for r in _PERMISSION_ASK_RULES:
        if not r.startswith("Bash("):
            continue
        inner = r[len("Bash("):]
        if inner.endswith(":*)"):
            inner = inner[:-len(":*)")]
        out.append(inner)
    return out


def test_normal_git_push_allowed_force_variants_asked():
    """锁定 git push 权限口径：普通推送放行，强推（含 --force-with-lease）要确认。

    Claude Code 的 `Bash(prefix:*)` 是前缀匹配：命令串以 prefix 开头即命中。
    本测试验证"我们下发的规则前缀集合"对各类 push 命令的覆盖关系正确——
    即普通 push 不命中任何前缀，--force/-f/--force-with-lease 都命中。
    """
    prefixes = _bash_ask_prefixes()

    def hit(cmd: str) -> bool:
        return any(cmd == p or cmd.startswith(p) for p in prefixes)

    # 普通推送：必须放行
    assert not hit("git push origin multi-agent"), "普通 git push 被误拦"
    assert not hit("git push -u origin main"), "git push -u 被误拦"
    # 强推变体：必须命中确认
    assert hit("git push --force origin main"), "--force 未命中确认"
    assert hit("git push -f origin main"), "-f 未命中确认"
    assert hit("git push --force-with-lease origin main"), \
        "--force-with-lease 未被 --force 前缀规则覆盖"


def test_ask_and_allow_have_no_conflict():
    """同一条规则不能既在 allow 又在 ask（语义自相矛盾）。"""
    conflict = set(_PERMISSION_ASK_RULES) & set(_PERMISSION_ALLOW_RULES)
    assert not conflict, f"规则同时出现在 allow/ask: {conflict}"


def test_runtime_settings_carries_ask_and_allow():
    """生成的 settings 必须带 allow 与 ask（缺 allow 会每步弹确认，缺 ask 会静默放行）。"""
    perms = _runtime_settings()["permissions"]
    assert perms.get("allow"), "settings 缺 allow，会话会退化为每步询问"
    assert perms.get("ask"), "settings 缺 ask，破坏性操作不再确认"


def test_runtime_settings_skips_webfetch_preflight():
    """WebFetch 必须关闭 api.anthropic.com 域名预检，否则第三方 provider 下全部抓取失败。"""
    assert _runtime_settings().get("skipWebFetchPreflight") is True


def test_build_cmd_uses_manual_permission_protocol():
    """命令行必须下发 manual 模式 + stdio 权限询问（can_use_tool），写类工具在 allow 里。"""
    cmd = _build_cmd("sid", "m", resume=False)
    assert "--dangerously-skip-permissions" not in cmd
    assert "--allowedTools" in cmd, "命令行缺 --allowedTools"
    assert cmd[cmd.index("--permission-mode") + 1] == "manual"
    assert cmd[cmd.index("--permission-prompt-tool") + 1] == "stdio"
    # 消息走 stdin（--input-format stream-json），不是 -p 参数——只有 stdin 模式
    # CLI 才会读 control_response（实测 2.1.352）
    assert cmd[cmd.index("--input-format") + 1] == "stream-json"
    assert "-p" not in cmd
    idx = cmd.index("--allowedTools")
    # --allowedTools 后面紧跟的连续元素即白名单，直到下一个 -- 开头的参数
    tools = []
    for tok in cmd[idx + 1:]:
        if tok.startswith("--"):
            break
        tools.append(tok)
    assert "Write" in tools and "Read" in tools, f"--allowedTools 白名单不完整: {tools}"


if __name__ == "__main__":
    test_write_tools_are_not_asked()
    test_write_tools_are_allowed()
    test_destructive_commands_require_confirm()
    test_normal_git_push_allowed_force_variants_asked()
    test_ask_and_allow_have_no_conflict()
    test_runtime_settings_carries_ask_and_allow()
    test_runtime_settings_skips_webfetch_preflight()
    test_build_cmd_uses_manual_permission_protocol()
    print("✅ 全部断言通过")
