"""自重启防护测试：agent 不能在自己的 run 里重启自身进程。

背景（2026-12-07 16:46 事故）：agent 判断「后端没有热重载」，执行
``./start.sh restart``，把自己所在的 uvicorn 进程杀了，本轮任务连同
SSE 连接一起消失，用户只看到半截回复。

三层防护：
  1. shell 层：自重启命令归入「高危可确认」，命中返回 __CONFIRM_NEEDED__
  2. 退出层：重启前把在跑的 run 落一条中断消息（stream_log）
  3. 启动层：遗留 running.json 先落中断消息再清理
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "agent_core"
sys.path.insert(0, str(ROOT))

from tools import shell_tools


# ---------- 第 1 层：自重启识别 ----------

def test_blocks_start_sh_restart():
    """事故里的原命令必须被判为自重启。"""
    assert shell_tools._is_self_restart_command("cd /Users/x/y && ./start.sh restart")
    assert shell_tools._is_self_restart_command("./start.sh restart 2>&1 | tail -15")
    assert shell_tools._is_self_restart_command("./start.sh --restart")
    assert shell_tools._is_self_restart_command("bash start.sh --restart")


def test_blocks_bare_start_and_stop():
    """无参 start 会经 kill_stray_workers 杀掉自身；stop 直接杀进程。"""
    assert shell_tools._is_self_restart_command("./start.sh")
    assert shell_tools._is_self_restart_command("./start.sh stop")
    assert shell_tools._is_self_restart_command("./start.sh --stop")


def test_blocks_system_restart_endpoint():
    """POST /system/restart 端点内部 os._exit，同样会打断任务。"""
    assert shell_tools._is_self_restart_command(
        "curl -s -X POST http://127.0.0.1:8899/system/restart"
    )
    assert shell_tools._is_self_restart_command(
        'curl -s -m 20 -X POST http://127.0.0.1:8899/system/restart -w "\\n[HTTP %{http_code}]\\n"'
    )


def test_blocks_pkill_main_py():
    """直接杀工作进程也算自重启。"""
    assert shell_tools._is_self_restart_command("pkill -f main.py")
    assert shell_tools._is_self_restart_command("killall desktop-agent")


def test_allows_start_sh_status():
    """--status 只读，不能拦（排查时常用）。"""
    assert not shell_tools._is_self_restart_command("./start.sh --status")
    assert not shell_tools._is_self_restart_command("./start.sh status")


def test_allows_grep_for_the_string():
    """关键回归：搜这个字符串是诊断，不是执行。

    之前用纯正则时，`grep "start.sh restart" xxx` 会被误判为禁止操作，
    导致排查命令也跑不了。
    """
    assert not shell_tools._is_self_restart_command(
        'grep -rn "start.sh restart" --include=*.py .'
    )
    assert not shell_tools._is_self_restart_command(
        'grep -n "restart" desktop/js/features/settings.js | head -10'
    )
    assert not shell_tools._is_self_restart_command(
        'echo "==== start.sh 重启逻辑 ===="; sed -n "1,40p" start.sh'
    )


def test_allows_unrelated_restart():
    """别家服务的重启不能误伤。"""
    assert not shell_tools._is_self_restart_command("systemctl restart nginx")
    assert not shell_tools._is_self_restart_command("docker restart redis")


def test_high_risk_reports_confirm_needed():
    """归入高危清单后，run_shell 会返回 __CONFIRM_NEEDED__ 而不是执行。"""
    risky, reason = shell_tools._is_command_high_risk("./start.sh restart")
    assert risky
    assert "重启" in reason or "终止" in reason

    risky, reason = shell_tools._is_command_high_risk("systemctl restart nginx")
    assert not risky


# ---------- 第 3 层：启动时把遗留 run 落成中断消息 ----------

def test_record_interrupts_writes_message(tmp_path, monkeypatch):
    """遗留的未完成 run 应在会话里留下一条可读的中断消息。"""
    import json
    import stream_log

    # 构造与真实布局一致的目录：USERS_DIR/<uid>/sessions/streams/<sid>/
    users_dir = tmp_path / "users"
    monkeypatch.setattr(stream_log.user_manager, "USERS_DIR", users_dir)
    sess_dir = users_dir / "admin" / "sessions" / "streams" / "sid1"
    sess_dir.mkdir(parents=True)
    (sess_dir / "running.json").write_text(
        json.dumps({"mid1": {"started_at": 1.0, "finished": False}}), encoding="utf-8"
    )
    # 事件文件里有 2 个 tool_start，应体现在消息里
    (sess_dir / "mid1.jsonl").write_text(
        "\n".join([
            json.dumps({"type": "tool_start", "tool": "run_shell"}),
            json.dumps({"type": "tool_start", "tool": "read_file"}),
        ]) + "\n",
        encoding="utf-8",
    )

    recorded = []
    monkeypatch.setattr(
        "session_store.add_message",
        lambda uid, sid, role, content, model="": recorded.append((uid, sid, role, content)),
    )

    stream_log._record_interrupts(sess_dir / "running.json")

    assert len(recorded) == 1, f"应写一条中断消息，实际 {recorded}"
    uid, sid, role, content = recorded[0]
    assert (uid, sid, role) == ("admin", "sid1", "assistant")
    assert "中断" in content
    assert "2 步" in content, f"步数应体现在消息里，实际: {content}"


def test_record_interrupts_skips_finished(tmp_path, monkeypatch):
    """已正常结束（终态带 finished）的 run 不该被误报为中断。"""
    import json
    import stream_log

    users_dir = tmp_path / "users"
    monkeypatch.setattr(stream_log.user_manager, "USERS_DIR", users_dir)
    sess_dir = users_dir / "admin" / "sessions" / "streams" / "sid2"
    sess_dir.mkdir(parents=True)
    (sess_dir / "running.json").write_text(
        json.dumps({"mid2": {"started_at": 1.0, "finished": False}}), encoding="utf-8"
    )
    (sess_dir / "mid2.jsonl").write_text(
        json.dumps({"type": "done", "content": "ok", "finished": True}) + "\n",
        encoding="utf-8",
    )

    recorded = []
    monkeypatch.setattr(
        "session_store.add_message",
        lambda uid, sid, role, content, model="": recorded.append(content),
    )

    stream_log._record_interrupts(sess_dir / "running.json")
    assert recorded == [], f"已完成的不应写中断消息，实际 {recorded}"


def test_record_interrupts_tolerates_garbage(tmp_path, monkeypatch):
    """坏文件不能阻断启动清理。"""
    import stream_log

    users_dir = tmp_path / "users"
    monkeypatch.setattr(stream_log.user_manager, "USERS_DIR", users_dir)
    sess_dir = users_dir / "admin" / "sessions" / "streams" / "sid3"
    sess_dir.mkdir(parents=True)
    (sess_dir / "running.json").write_text("not json", encoding="utf-8")

    # 不应抛出
    stream_log._record_interrupts(sess_dir / "running.json")
