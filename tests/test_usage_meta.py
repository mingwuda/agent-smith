"""逐条 token 用量展示 + 流式渲染节流 + 思考块折叠 的回归测试。

覆盖三处易被后续改动打破的契约：
1. 后端 done 事件携带本轮 usage（agent_run.py 累加 + _with_usage 挂载）
2. usage 落库（assistant 消息 payload）并能经 lite / detail 接口回传给前端
3. 前端 token 分支走 rAF 合并渲染、思考块有折叠样式
"""
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from agent_core.main import app
from agent_core import session_store
from agent_core.api.deps import _sign_session
from agent_core.services.agent_service import _save_assistant_result

client = TestClient(app)
ROOT = Path(__file__).resolve().parent.parent


def _auth_cookie():
    return {"desktop_agent_session": _sign_session("admin", int(time.time()) + 3600)}


def test_lite_and_detail_expose_usage():
    """usage 存在 payload 里 → lite 和 detail 都要带回，否则刷新后逐条用量消失。"""
    uid = "admin"
    sid = session_store.create_session(uid, title="用量回放测试")["id"]
    usage = {"input_tokens": 12345, "output_tokens": 678, "cached_tokens": 900}
    session_store.add_message(
        uid, sid, "assistant",
        json.dumps({"text": "最终答案", "usage": usage}, ensure_ascii=False),
    )

    r = client.get(f"/sessions/{sid}/messages/lite?source=web&include=lite", cookies=_auth_cookie())
    assert r.status_code == 200
    msg = r.json()["messages"][0]
    assert msg["usage"] == usage
    # 纯文本消息不因带 usage 而丢掉 content
    assert msg["content"] == "最终答案"

    r = client.get(f"/sessions/{sid}/messages/0?source=web", cookies=_auth_cookie())
    assert r.status_code == 200
    assert r.json()["message"]["usage"] == usage


def test_save_assistant_result_persists_usage():
    """_save_assistant_result 不传 steps/todo 时也要把 usage 存进 payload。"""
    uid = "admin"
    sid = session_store.create_session(uid, title="落库用量测试")["id"]
    usage = {"input_tokens": 10, "output_tokens": 2, "cached_tokens": 0}
    _save_assistant_result(uid, sid, "你好", "世界", usage=usage)

    session = session_store.get_session(uid, sid)
    assert session["messages"][-1]["content"] == "世界"
    assert session["messages"][-1]["usage"] == usage


def test_stream_run_accumulates_usage_into_done():
    """done 事件必须挂本轮累计 usage（4 个 done 出口统一走 _with_usage）。"""
    src = (ROOT / "agent_core" / "agent_run.py").read_text(encoding="utf-8")
    assert "turn_input_tokens += input_tok" in src
    assert "turn_output_tokens += output_tok" in src
    assert '"usage"' in src and "_with_usage(" in src
    # 主路径 done 必须经过 _with_usage，否则前端拿不到用量
    assert '_with_usage({"type": "done", "content": final_buffer})' in src
    assert 'yield _sse(_with_usage({"type": "done", "content": final_buffer}))' in src


def test_stream_token_render_is_raf_throttled():
    """token 分支不能每 chunk 直接 innerHTML 全量重渲染（O(n²) 卡顿根因）。"""
    src = (ROOT / "desktop" / "js" / "features" / "streaming.js").read_text(encoding="utf-8")
    assert "_scheduleFinalRender(currentBotMsgEl, container);" in src
    # done 分支必须先取消挂起渲染，否则会覆盖最终 HTML（复制按钮/元信息丢失）
    assert "_cancelFinalRender();" in src


def test_reasoning_block_is_collapsible():
    """思考块折叠依赖 CSS 折叠态 + 事件委托，两者缺一不可。"""
    css = (ROOT / "desktop" / "styles" / "base.css").read_text(encoding="utf-8")
    assert ".reasoning-block.collapsed .reasoning-content { display: none; }" in css

    src = (ROOT / "desktop" / "js" / "features" / "streaming.js").read_text(encoding="utf-8")
    assert "closest('.reasoning-header')" in src
    assert "classList.toggle('collapsed')" in src
