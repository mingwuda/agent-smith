"""SSE 流事件持久化 —— 刷新浏览器后可从文件系统恢复实时画面。

背景：/run/stream 的 SSE 事件此前只推给当前 fetch 连接，不落盘。客户端刷新/断开后，
本轮实时输出（三段式卡片、工具步骤、最终回答）全部丢失，且后端断开即 aclose 杀掉
仍在跑的 agent。

本模块提供三块能力，供路由层与前端恢复 API 复用：
  1. 事件实时 append 到  ~/.desktop_agent/users/{uid}/streams/{session_id}/{message_id}.jsonl
     （一行一个 JSON 事件对象，终态事件带 finished 标记）
  2. 运行中登记  running.json  （该会话当前在跑的 message_id 列表，agent 后台续跑期间存在）
  3. 读取/回放  （列目录、读事件、判断 finished）

设计取舍（ponytail）：
  - 用 jsonl 而非 SQLite：事件是追加型、单写者（一个 run 一个消费者）、读取时整体回放，
    文件最直观、无锁、调试友好；单会话并发 run 数极少，目录列举足够。
  - 写入在路由层（已解析出 dict 的位置）调用，不重复解析原始 sse 文本。
  - 清理：finished 且超过保留期的文件由 cleanup() 定期删除，避免无限膨胀。
"""
import json
import logging
import re
import time
from pathlib import Path
from typing import Optional

import user_manager

logger = logging.getLogger(__name__)

_STREAMS_SUBDIR = "streams"
# 保留 finished 流日志的天数（之后清理，防磁盘无限膨胀）
KEEP_DAYS = 7
_RUNNING_FILE = "running.json"


def _streams_dir(user_id: str) -> Path:
    """用户级流日志根目录（每个 user 一个，session 一级子目录）。"""
    base = user_manager.session_dir(user_id) / _STREAMS_SUBDIR
    base.mkdir(parents=True, exist_ok=True)
    return base


def _session_dir(user_id: str, session_id: str) -> Path:
    d = _streams_dir(user_id) / re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "default")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _event_path(user_id: str, session_id: str, message_id: str) -> Path:
    return _session_dir(user_id, session_id) / f"{message_id}.jsonl"


# ---------- 写：实时追加事件 ----------

def append_event(user_id: str, session_id: str, message_id: str, event: dict) -> None:
    """把一条已解析的 SSE 事件追加落盘。

    event: 解析后的 dict（即 `data: {...}` 的 JSON 对象）。
    终态事件（type in {done, error}）会额外打上 finished 标记，供回放端判断本轮是否结束。
    任何 I/O 异常都自吞（流日志丢失不应影响主流程）。
    """
    try:
        rec = dict(event)
        if rec.get("type") in ("done", "error"):
            rec["finished"] = True
        with _event_path(user_id, session_id, message_id).open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass  # ponytail: 流日志是增强能力，写失败不能阻断 agent 主流程


def mark_running(user_id: str, session_id: str, message_id: str) -> None:
    """登记一个 run 正在后台执行（客户端断开后 agent 续跑期间存在）。"""
    try:
        p = _session_dir(user_id, session_id) / _RUNNING_FILE
        data = {}
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if message_id not in data:
            data[message_id] = {"started_at": time.time(), "finished": False}
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def clear_running(user_id: str, session_id: str, message_id: str, finished: bool = True) -> None:
    """run 结束（正常完成 / 出错 / 被取消）后从登记移除。"""
    try:
        p = _session_dir(user_id, session_id) / _RUNNING_FILE
        data = {}
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
        if message_id in data:
            del data[message_id]
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def clear_all_running_on_startup() -> int:
    """服务启动时把上个进程遗留的 running 登记清空，返回清理的会话数。

    跨进程的 run 必然已死（driver 随旧进程一起消失）。不清的话这些残留登记会让
    last_active_run 一直回报 running=True，前端据此无限轮询、UI 卡在"运行中"。

    **但在清理之前，先把每个未完成的 run 落成一条「中断」assistant 消息**：
    重启（尤其是 agent 自己执行 start.sh restart 那次事故）会静默吞掉本轮，
    用户只看到半截回复、不知道发生了什么。落一条消息后，会话历史里能看到
    「上一轮因服务重启中断」，用户回复「继续」即可接着做——todo 清单与消息历史
    本来就在磁盘上，agent 下一轮能自行接续。
    任何异常自吞：启动清理失败不应阻断服务。
    """
    removed = 0
    try:
        # 路径与 _streams_dir/_session_dir 一致：USERS_DIR/<uid>/sessions/streams/<session>/running.json
        for rf in user_manager.USERS_DIR.glob(f"*/sessions/{_STREAMS_SUBDIR}/*/{_RUNNING_FILE}"):
            try:
                _record_interrupts(rf)
            except Exception:
                logger.debug("[stream_log] 记录中断失败: %s", rf, exc_info=True)
            try:
                rf.unlink()
                removed += 1
            except OSError:
                continue
    except Exception:
        pass
    return removed


def _record_interrupts(running_file: Path) -> None:
    """把 running.json 里未完成的 run 各落一条 assistant 中断消息。

    消息落进 session store（而非只写流日志），这样刷新/重开页面都能看到，
    且不依赖前端新增 UI。
    """
    import session_store  # 延迟导入：会话存储依赖较重，启动清理不希望被它拖挂

    try:
        data = json.loads(running_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return  # 坏文件直接跳过：中断记录是尽力而为，不能阻断启动清理
    if not isinstance(data, dict) or not data:
        return
    # 路径：USERS_DIR/<uid>/sessions/streams/<session>/running.json
    # 用相对 USERS_DIR 解析，比逐级 parent 更耐目录层级变化。
    parts = running_file.relative_to(user_manager.USERS_DIR).parts
    if len(parts) < 5:
        return
    uid, session_id = parts[0], parts[3]
    for message_id in data:
        events = read_events(uid, session_id, message_id)
        if events and events[-1].get("finished") is True:
            continue  # 已正常结束，只是登记没清干净
        steps = sum(1 for e in events if e.get("type") == "tool_start")
        detail = f"（已执行 {steps} 步）" if steps else ""
        session_store.add_message(
            uid, session_id, "assistant",
            f"⚠️ 上一轮任务因服务重启中断{detail}，未生成最终回答。回复「继续」可接着完成。",
        )
        logger.info("[stream_log] 记录中断 run: uid=%s session=%s message=%s steps=%d",
                    uid, session_id, message_id, steps)


def get_active_runs(user_id: str, session_id: str) -> dict:
    """读取该会话当前在跑的 message_id 登记表（可能为空 dict）。"""
    try:
        p = _session_dir(user_id, session_id) / _RUNNING_FILE
        if not p.exists():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# ---------- 读：回放 ----------

def read_events(user_id: str, session_id: str, message_id: str) -> list[dict]:
    """读取一个 run 已落盘的全部事件（按时间顺序，已解析为 dict 列表）。"""
    p = _event_path(user_id, session_id, message_id)
    if not p.exists():
        return []
    events = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                # 半行（写入瞬间被读）丢弃，下次轮询/重载自然补全
                continue
    except Exception:
        pass
    return events


def last_active_run(user_id: str, session_id: str) -> Optional[dict]:
    """取该会话最近一个 run（优先在跑的，其次按文件 mtime 最新的 finished）。

    返回: {"message_id":..., "events":[...], "finished": bool, "running": bool} 或 None。
    前端刷新后调用：有 running 就实时续看，只有 finished 就回放定稿画面。
    """
    active = get_active_runs(user_id, session_id)
    # ponytail: stale 判定 —— 服务重启后 driver 没机会 clear_running，running.json 残留条目
    # 会永远误判为「还在跑」。started_at 超过 2 小时的视为进程已死，改判非 running（仅回放）。
    stale_cutoff = time.time() - 2 * 3600
    cand = []
    for mid, meta in active.items():
        started = meta.get("started_at", 0) if isinstance(meta, dict) else 0
        is_running = started > stale_cutoff
        cand.append((time.time() if is_running else 0, mid, is_running))
    sd = _session_dir(user_id, session_id)
    for f in sd.glob("*.jsonl"):
        try:
            cand.append((f.stat().st_mtime, f.stem, False))
        except OSError:
            continue
    if not cand:
        return None
    running_c = [c for c in cand if c[2]]
    if running_c:
        winner = running_c[0]
    else:
        winner = max(cand, key=lambda x: x[0])
    mid = winner[1]
    evs = read_events(user_id, session_id, mid)
    finished = bool(evs) and evs[-1].get("finished") is True
    # 该 run 是否真在跑：既要在 running 登记里，且选中候选的 is_running 标志为真。
    # 注意：stale 判定已在构造 cand 时用 started_at 完成；此处绝不能再拿新的 time.time()
    # 去和 cand 里的时间戳比较——两次 time.time() 永不相等，会让 running 恒为 False。
    is_running = (mid in active) and bool(winner[2])
    return {"message_id": mid, "events": evs, "finished": finished, "running": is_running}


# ---------- 清理 ----------

def cleanup(user_id: str, session_id: str, keep_days: int = KEEP_DAYS) -> int:
    """删除 finished 且超过保留期的 jsonl，返回删除个数。"""
    removed = 0
    sd = _session_dir(user_id, session_id)
    cutoff = time.time() - keep_days * 86400
    active = set(get_active_runs(user_id, session_id).keys())
    for f in sd.glob("*.jsonl"):
        if f.stem in active:
            continue
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        except OSError:
            continue
    return removed
