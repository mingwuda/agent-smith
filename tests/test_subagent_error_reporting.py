"""回归测试：子代理错误如实上报（2026-11-29 事故）。

事故现象：3 个 searcher 子代理 0.4s 全失败，却显示「3/3 成功」，
每个错误都误报成「长时间无新日志（0s）判定为卡死」，真实异常（模型 404）完全丢失。

三个 bug：
1. run_sync 的 except 用 item.status=="running" 猜异常来源，_run_agent 自身异常时
   status 也是 running → 误报成 idle 卡死，真实异常丢失。
2. delegate_tasks_parallel 成功数用 len(results)（含 error 项）→ 全失败显示成「3/3 成功」。
3. configure 预构建 graph 失败被静默吞掉，无日志，排查困难。
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent_core"))

import subagents as subagents_mod  # noqa: E402
from subagents import (  # noqa: E402
    SubagentManager, SubagentTask, _run_all_parallel, delegate_tasks_parallel,
)


def _make_manager():
    m = SubagentManager()
    m._config = object()  # 绕过 configure 检查（不真跑 LLM）
    return m


# ---------- bug 1：_run_agent 自身异常不再误报成「卡死」 ----------

def test_run_sync_reports_real_exception_not_idle(monkeypatch):
    """_run_agent 抛异常时，error 保留原始类型和信息，不再说「长时间无新日志」。"""
    boom = RuntimeError("Error code: 404 - model_not_found: deepseek-v4.1-flash")

    async def _fake_run_agent(self, item):
        item.append_log("开始执行 searcher 子代理任务...")
        raise boom

    monkeypatch.setattr(SubagentManager, "_run_agent", _fake_run_agent)
    m = _make_manager()
    item = SubagentTask(id="subagent-err", agent_type="searcher", task="t")
    out = asyncio.run(m.run_sync(task="t", agent_type="searcher", item=item))

    assert out.status == "error"
    assert "RuntimeError" in out.error
    assert "404" in out.error
    assert "model_not_found" in out.error
    # 关键：不能再出现误导性的「卡死 / 无新日志」
    assert "卡死" not in out.result
    assert "无新日志" not in out.result
    assert "无活动" not in out.error
    assert "执行失败" in out.result
    # 异常详情也写进日志（原来只有内存里一句「执行出错:」然后被上游覆盖）
    assert any("404" in ln["text"] for ln in item._log_lines)


def test_run_sync_external_cancel_not_mislabeled_stall(monkeypatch):
    """非 idle 的 CancelledError（如上游断开）不套用「卡死」话术。"""
    async def _fake_run_agent(self, item):
        raise asyncio.CancelledError("parent disconnected")

    monkeypatch.setattr(SubagentManager, "_run_agent", _fake_run_agent)
    m = _make_manager()
    item = SubagentTask(id="subagent-cancel", agent_type="coder", task="t")
    out = asyncio.run(m.run_sync(task="t", agent_type="coder", item=item))
    assert out.status == "error"
    assert "取消" in out.result
    assert "卡死" not in out.result


# ---------- bug 2：成功计数按真实 done ----------

def test_parallel_all_failed_reports_zero_success(monkeypatch):
    """3 个子代理全 error 时，头部显示「0/3 成功」，不能是「3/3 成功」。"""
    async def _fake_run_sync(self, task, agent_type="coder", context="", wall_timeout=180.0, idle_timeout=60.0, item=None):
        item.status = "error"
        item.error = "model_not_found"
        item.result = "❌ 子代理执行失败：model_not_found"
        return item

    monkeypatch.setattr(SubagentManager, "run_sync", _fake_run_sync)
    monkeypatch.setattr(subagents_mod, "_run_coro_in_thread",
                        lambda coro, timeout=60.0: asyncio.run(coro))

    tasks = [{"task": f"t{i}", "agent_type": "searcher"} for i in range(3)]
    out = delegate_tasks_parallel.func(json.dumps(tasks))
    assert "0/3 成功" in out
    assert "3/3 成功" not in out


def test_parallel_partial_success_counts_done_only(monkeypatch):
    """2 成功 1 失败 → 显示「2/3 成功」。"""
    async def _fake_run_sync(self, task, agent_type="coder", context="", wall_timeout=180.0, idle_timeout=60.0, item=None):
        if item.task == "bad":
            item.status = "error"
            item.result = "❌ failed"
        else:
            item.status = "done"
            item.result = "ok"
        return item

    monkeypatch.setattr(SubagentManager, "run_sync", _fake_run_sync)
    monkeypatch.setattr(subagents_mod, "_run_coro_in_thread",
                        lambda coro, timeout=60.0: asyncio.run(coro))

    tasks = [{"task": "good1"}, {"task": "bad"}, {"task": "good2"}]
    out = delegate_tasks_parallel.func(json.dumps(tasks))
    assert "2/3 成功" in out


# ---------- bug 3：configure 建图失败记录 warning ----------

def test_configure_logs_graph_build_failure(caplog):
    """预构建 graph 失败时记录 warning（含 agent_type 与异常），不再是静默。"""
    import logging
    m = SubagentManager()

    def _boom(agent_type):
        raise RuntimeError("model_not_found")

    m._build_subagent_graph = _boom
    with caplog.at_level(logging.WARNING, logger="subagents"):
        m.configure(type("C", (), {"base_url": "", "api_host_ips": [], "model": "x",
                                   "api_key": "", "api_max_retries": 0, "api_timeout_seconds": 1})(), [])

    assert any("预构建" in rec.message and "model_not_found" in rec.message
               for rec in caplog.records)
