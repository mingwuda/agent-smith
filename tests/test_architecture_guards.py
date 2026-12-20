"""架构守卫：SSE 事件标准、前端脚本清单、用户 id 单一入口。"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent_core"))

from sse_schema import EVENT_TYPES, sse  # noqa: E402
from api.deps import _user_from_token, get_user_id  # noqa: E402


def test_sse_schema_matches_frontend_cases():
    """后端登记的事件类型必须与前端 handleStreamEvent 的 case 完全一致。"""
    src = (ROOT / "desktop/js/features/streaming.js").read_text(encoding="utf-8")
    start = src.index("function handleStreamEvent")
    end = src.index("function renderTodoPanel", start)
    cases = set(re.findall(r"case '([a-z_]+)':", src[start:end]))
    assert cases <= EVENT_TYPES, f"前端有未登记事件: {sorted(cases - EVENT_TYPES)}"
    # plugin_event 走 default 分支 dispatch，不属于 case
    assert EVENT_TYPES - cases == {"plugin_event"}

    frame = sse({"type": "done", "content": "ok"})
    assert frame == 'data: {"type": "done", "content": "ok"}\n\n'
    with pytest.raises(ValueError):
        sse({"type": "typo_event"})


def test_frontend_scripts_manifest_in_sync():
    """desktop/js 下每个脚本都必须且只能在 index.html 中按序加载一次。"""
    html = (ROOT / "desktop/index.html").read_text(encoding="utf-8")
    listed = re.findall(r'<script src="/static/js/([^"]+\.js)"', html)
    actual = sorted(
        p.relative_to(ROOT / "desktop/js").as_posix()
        for p in (ROOT / "desktop/js").rglob("*.js")
    )
    assert sorted(listed) == actual, f"index.html 与 desktop/js 不一致: {set(listed) ^ set(actual)}"
    assert len(listed) == len(set(listed)), "index.html 重复加载脚本"
    assert listed[0] == "core/state.js" and listed[-1] == "main.js"


def test_user_id_single_entry():
    """路由层只能经 get_user_id 取用户 id，不得各自解析 state/cookie/token。"""
    for path in (ROOT / "agent_core/api/routes").glob("*.py"):
        src = path.read_text(encoding="utf-8")
        assert 'getattr(request.state, "user_id"' not in src, path.name
        assert "_get_current_user(" not in src, path.name
        assert 'token.split(":")' not in src and 'token.split(":", 1)' not in src, path.name

    class _State:
        user_id = "alice"

    class _Req:
        state = _State()
        cookies = {"desktop_agent_session": "bob:1:sig"}

    assert get_user_id(_Req()) == "alice"          # 优先复用中间件写入的 state
    _Req.state = type("S", (), {})()
    assert get_user_id(_Req()) == "bob"            # 无 state 回退 cookie
    assert get_user_id(None) == "default"
    assert _user_from_token("") == "default"
    assert _user_from_token("carol:1:sig") == "carol"
