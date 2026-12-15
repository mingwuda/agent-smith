"""统一写权限策略层回归测试（P0 安全边界）

验证 run_python / run_shell 与 write_file/edit_file 共用同一套
check_write_permission 策略，工作区外写入被拦截并返回 __PERMISSION_NEEDED__。
"""
import sys
from pathlib import Path

import pytest

# 与生产代码同实例：main.py 同时把项目根和 agent_core 挂进 sys.path，
# 同一份文件会有两个模块实例（ContextVar 不相通）。工具运行时读的是
# 裸 tools.*，测试必须用同一实例 set_workspace 才能命中真实逻辑。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent_core"))

from tools import file_tools, code_tools, shell_tools


@pytest.fixture()
def ws(tmp_path):
    """独立工作区 + 清空授权白名单，避免测试间串扰。"""
    file_tools.set_workspace(tmp_path)
    shell_tools.set_workspace(tmp_path)
    file_tools._outside_auths.clear()
    yield tmp_path
    file_tools._outside_auths.clear()


# ── 策略函数本体 ──────────────────────────────────────────────

def test_policy_allows_inside_workspace(ws):
    assert file_tools.check_write_permission(ws / "a.txt") is None


def test_policy_denies_outside_without_auth(ws):
    denial = file_tools.check_write_permission(Path("/etc/evil.conf"))
    assert denial is not None
    assert denial.startswith("__PERMISSION_NEEDED__")


def test_policy_allows_after_grant(ws):
    file_tools.add_outside_auth("default", "/etc/allowed_dir")
    assert file_tools.check_write_permission(Path("/etc/allowed_dir/x.txt")) is None


# ── run_python 静态写检查 ─────────────────────────────────────

def test_python_extract_write_targets():
    code = '''
open("/etc/a.txt", "w").write("x")
Path("/etc/b.txt").write_text("y")
with open("relative.txt", "a") as f: pass
open("/etc/read_only.txt")  # 只读，不算写
open("/etc/c.txt", mode="w+")
'''
    targets = code_tools._extract_write_targets(code)
    assert "/etc/a.txt" in targets
    assert "/etc/b.txt" in targets
    assert "/etc/c.txt" in targets
    # 相对路径也会被提取（由 check 阶段拼 workspace 判定）
    assert "relative.txt" in targets
    # 只读 open 不提取
    assert "/etc/read_only.txt" not in targets


def test_python_extract_covers_callsite_forms():
    """评审漏检的三种形态：Path.open("w")、os.rename/os.replace 的目标参数。"""
    code = '''
from pathlib import Path
import os
Path("/etc/path_open.txt").open("w").write("x")
os.rename("src.txt", "/etc/renamed.txt")
os.replace("src2.txt", "/etc/replaced.txt")
import shutil
shutil.copy("a", "/etc/copied.txt")
'''
    targets = code_tools._extract_write_targets(code)
    for want in ("/etc/path_open.txt", "/etc/renamed.txt",
                 "/etc/replaced.txt", "/etc/copied.txt"):
        assert want in targets, f"漏检写目标: {want}"
    assert "src.txt" not in targets and "src2.txt" not in targets, "源路径不应算写目标"


def test_python_blocks_outside_write(ws):
    import asyncio as _aio
    result = _aio.run(code_tools.run_python.ainvoke(
        {"code": 'open("/etc/pwned.txt","w").write("x")'}))
    assert result.startswith("__PERMISSION_NEEDED__")
    assert not Path("/etc/pwned.txt").exists()


def test_python_allows_inside_write(ws):
    import asyncio as _aio
    result = _aio.run(code_tools.run_python.ainvoke(
        {"code": "open('inside_ok.txt','w').write('hi'); print('done')"}))
    assert "done" in result
    assert (ws / "inside_ok.txt").read_text() == "hi"


# ── run_shell 静态写检查 ─────────────────────────────────────

def test_shell_extract_write_targets():
    cmd = "echo x > /etc/a.txt && cat b | tee /etc/b.txt; cp f1 /etc/c.txt; mv f2 /etc/d.txt; dd if=x of=/etc/e.img; echo y >> /etc/f.log; echo z > /dev/null"
    targets = shell_tools._extract_shell_write_targets(cmd)
    assert "/etc/a.txt" in targets
    assert "/etc/b.txt" in targets
    assert "/etc/c.txt" in targets
    assert "/etc/d.txt" in targets
    assert "/etc/e.img" in targets
    assert "/etc/f.log" in targets
    assert "/dev/null" not in targets


def test_shell_extract_command_semantics():
    """评审必修项：旧正则把 cp 的源当目标、漏掉带 flag 的目的地，sed -i 无分支。"""
    cases = {
        "cp -r backup /etc/evil": ["/etc/evil"],
        "cp -t /etc/dir a b": ["/etc/dir"],
        "ln -sf src /etc/link": ["/etc/link"],
        "rsync -av src/ /etc/dst/": ["/etc/dst/"],
        "sed -i 's/a/b/' f1.txt /etc/f2.txt": ["f1.txt", "/etc/f2.txt"],
        "sed -n 's/a/b/p' /etc/readonly.txt": [],
        "bash -c 'echo pwn > /etc/nested.txt'": ["/etc/nested.txt"],
        "echo x 2>&1 >/etc/order.txt": ["/etc/order.txt"],
        "mkdir -p /etc/newdir": ["/etc/newdir"],
        # 不闭合引号 → shlex 失败，回退旧正则仍要兜住
        "echo 'unclosed > /etc/x": ["/etc/x"],
    }
    for cmd, want in cases.items():
        assert shell_tools._extract_shell_write_targets(cmd) == want, f"解析不符: {cmd}"


def test_shell_blocks_outside_write(ws):
    import asyncio as _aio
    result = _aio.run(shell_tools.run_shell.ainvoke(
        {"command": "echo pwned > /etc/shell_pwned.txt"}))
    assert result.startswith("__PERMISSION_NEEDED__")
    assert not Path("/etc/shell_pwned.txt").exists()


def test_shell_blocks_cp_flag_bypass(ws):
    """评审必修项的端到端回归：cp 带 flag 时旧实现把源当目标，目的地被放行。"""
    import asyncio as _aio
    (ws / "backup").mkdir()
    result = _aio.run(shell_tools.run_shell.ainvoke(
        {"command": "cp -r backup /etc/evil"}))
    assert result.startswith("__PERMISSION_NEEDED__")
    assert not Path("/etc/evil").exists()


def test_shell_allows_inside_write(ws):
    import asyncio as _aio
    result = _aio.run(shell_tools.run_shell.ainvoke(
        {"command": "echo inside_ok > inside_shell.txt && cat inside_shell.txt"}))
    assert "inside_ok" in result
    assert (ws / "inside_shell.txt").exists()


def test_shell_allows_readonly_outside(ws):
    """工作区外只读命令不受影响（grep /etc/passwd 是日常诊断）。"""
    import asyncio as _aio
    result = _aio.run(shell_tools.run_shell.ainvoke(
        {"command": "grep root /etc/passwd | head -1"}))
    assert "❌" not in result or "超出工作区" not in result


# ── Claude 链路结构化权限 ─────────────────────────────────────

def test_claude_settings_contain_deny_rules():
    """deny 只装破坏性操作；写类工具必须走 allow 放行。

    2026-12-14 修正：旧版断言要求 "Write"/"Edit" 出现在 deny 里，那正是导致
    claude 会话整体退化为纯只读的根因（deny 优先级高于 --allowedTools，
    实测 deny 里留着 Write 时即使加 --allowedTools Write 仍被 BLOCKED）。
    详细回归见 tests/test_claude_permissions.py。
    """
    import claude_agent
    settings = claude_agent._runtime_settings("", "", "")
    deny = settings["permissions"]["deny"]
    allow = settings["permissions"]["allow"]
    assert any(r.startswith("Bash(rm") for r in deny), "破坏性命令未被拦截"
    assert "Write" not in deny and "Edit" not in deny, "写类工具进 deny 会导致只读退化"
    assert "Write" in allow and "Edit" in allow, "写类工具未被 allow 放行"


def test_claude_cmd_uses_dont_ask():
    import claude_agent
    cmd = claude_agent._build_cmd("hi", "sess", "m", resume=False)
    assert "--dangerously-skip-permissions" not in cmd
    idx = cmd.index("--permission-mode")
    assert cmd[idx + 1] == "dontAsk"


# ── P0：路径边界匹配 / 授权持久化 ─────────────────────────────

def test_path_grant_uses_directory_boundary(ws):
    """授权 /tmp/foo 不能放行 /tmp/foobar。"""
    file_tools.add_outside_auth("default", "/tmp/foo")
    assert file_tools.is_path_permitted(Path("/tmp/foo/secret.txt"))
    assert not file_tools.is_path_permitted(Path("/tmp/foobar/secret.txt"))


def test_path_grant_survives_memory_reset(ws):
    """进程重启（内存字典清空）后，已授权路径仍从磁盘恢复。"""
    file_tools.add_outside_auth("p0_persist_path", "/tmp/p0_allowed_or_not")
    assert file_tools.is_path_permitted  # keep import used
    file_tools._outside_auths.clear()
    file_tools._current_user_ctx.set("p0_persist_path")
    try:
        assert file_tools.is_path_permitted(Path("/tmp/p0_allowed_or_not/a.txt"))
        assert not file_tools.is_path_permitted(Path("/tmp/p0_other/a.txt"))
    finally:
        file_tools._outside_auths.clear()


def test_approved_command_survives_memory_reset():
    """进程重启后已确认的高危命令仍从磁盘恢复。"""
    shell_tools.add_approved_command("p0_persist_cmd", "rm -rf /tmp/demo")
    shell_tools._approved_commands.clear()
    assert shell_tools._is_command_approved("p0_persist_cmd", "rm -rf /tmp/demo")
    assert not shell_tools._is_command_approved("p0_persist_cmd", "rm -rf /tmp/other")
    shell_tools._approved_commands.clear()
