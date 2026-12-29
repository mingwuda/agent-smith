"""Agent 安装进度：npm silly 行解析 + 后台任务收尾/超时终止自检。

直接测 api.routes.agents 里的后台任务逻辑，不拉起整个 FastAPI app，
也不依赖真实 npm / 网络（用当前 python 解释器模拟子进程输出）。
"""
import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent_core"))

import api.routes.agents as agents  # noqa: E402


def _new_job():
    now = time.time()
    return {
        "agent": "codex", "action": "install", "state": "running",
        "stage": "prepare", "detail": "", "progress": agents._STAGE_PROGRESS["prepare"],
        "lines": [], "error": "", "started_at": now, "finished_at": 0.0, "last_line_at": now,
    }


def test_parse_npm_line_advances_through_stages():
    job = _new_job()
    samples = [
        ("13 silly idealTree buildDeps", "resolve", 10),
        ("18 silly placeDep ROOT is-odd@3.0.1 OK for:  want: 3.0.1", "resolve", 10),
        ("16 http fetch GET 200 https://registry.npmjs.org/is-odd 1408ms (cache miss)", "fetch", 20),
        ("27 silly tarball no local data for is-number@https://registry.npmjs.org/is-number/-/is-number-6.0.0.tgz. Extracting by manifest.", "download", 45),
        ("29 http fetch GET 200 https://registry.npmjs.org/is-odd/-/is-odd-3.0.1.tgz 442ms (cache miss)", "download", 45),
        ("31 silly ADD node_modules/is-odd", "extract", 80),
        ("34 verbose exit 0", "done", 100),
    ]
    for line, stage, progress in samples:
        agents._parse_npm_line(job, line)
        assert job["stage"] == stage
        assert job["progress"] == progress
    assert job["detail"] == "is-odd-3.0.1.tgz"
    assert job["lines"][-1] == "34 verbose exit 0"
    assert len(job["lines"]) <= 8


def test_stage_and_detail_do_not_regress_when_lines_interleave():
    job = _new_job()
    agents._parse_npm_line(job, "29 http fetch GET 200 https://registry.npmjs.org/x/-/x-1.0.0.tgz 10ms")
    agents._parse_npm_line(job, "21 http fetch GET 200 https://registry.npmjs.org/y 5ms")
    agents._parse_npm_line(job, "22 silly fetch manifest z@^1.0.0")
    assert job["stage"] == "download"
    assert job["progress"] == 45
    assert job["detail"] == "x-1.0.0.tgz"


def test_run_npm_job_success_streams_to_done():
    script = (
        "print('npm silly idealTree buildDeps', flush=True)\n"
        "print('npm silly placeDep ROOT is-odd@3.0.1 OK for: want: 3.0.1', flush=True)\n"
        "print('npm silly ADD node_modules/is-odd', flush=True)\n"
        "print('npm verbose exit 0', flush=True)\n"
    )
    job = _new_job()
    asyncio.run(agents._run_npm_job(job, [sys.executable, "-u", "-c", script]))
    assert job["state"] == "done"
    assert job["stage"] == "done"
    assert job["progress"] == 100
    assert job["finished_at"] > 0
    snap = agents._job_snapshot(job)
    assert snap["state"] == "done" and snap["progress"] == 100
    assert snap["idle"] == 0
    assert snap["elapsed"] >= 0


def test_run_npm_job_nonzero_exit_reports_error():
    script = "import sys\nprint('npm error code E404', flush=True)\nsys.exit(1)\n"
    job = _new_job()
    asyncio.run(agents._run_npm_job(job, [sys.executable, "-u", "-c", script]))
    assert job["state"] == "error"
    assert "E404" in job["error"]
    snap = agents._job_snapshot(job)
    assert snap["state"] == "error" and snap["error"]


def test_install_route_returns_immediately_and_progress_polls(monkeypatch):
    import shutil
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    async def fake_run(job, cmd):
        await asyncio.sleep(0.05)
        job.update(stage="done", progress=100, state="done", finished_at=time.time())

    monkeypatch.setattr(agents, "_run_npm_job", fake_run)
    monkeypatch.setattr(agents.shutil, "which", lambda name: "/usr/bin/npm" if name == "npm" else shutil.which(name))
    agents._npm_jobs.clear()
    app = FastAPI()
    app.include_router(agents.router)
    with TestClient(app) as client:
        assert client.get("/agents/install/progress", params={"agent": "codex"}).json() == {"state": "idle"}
        r = client.post("/agents/install", json={"agent": "codex", "action": "install"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] and body["running"] and body["progress"]["state"] == "running"
        # 运行中重复点击：复用同一任务，不重复启动
        assert client.post("/agents/update", json={"agent": "codex", "action": "update"}).json()["progress"]["state"] == "running"
        # 白名单外 400
        assert client.post("/agents/install", json={"agent": "hermes"}).status_code == 400
        for _ in range(50):
            snap = client.get("/agents/install/progress", params={"agent": "codex"}).json()
            if snap["state"] == "done":
                break
            time.sleep(0.02)
        assert snap["state"] == "done" and snap["progress"] == 100
    agents._npm_jobs.clear()


def test_run_npm_job_timeout_kills_process_group(tmp_path, monkeypatch):
    pid_file = tmp_path / "pid"
    script = (
        "import os, time\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "print('npm silly idealTree buildDeps', flush=True)\n"
        "time.sleep(30)\n"
    )
    monkeypatch.setattr(agents, "_NPM_TIMEOUT", 0.4)
    job = _new_job()
    started = time.time()
    asyncio.run(agents._run_npm_job(job, [sys.executable, "-u", "-c", script]))
    took = time.time() - started
    assert took < 8, f"timeout path 应尽快返回，实际 {took:.1f}s"
    assert job["state"] == "error"
    assert "超过" in job["error"]
    assert job["finished_at"] > 0
    # 子进程被整组终止并回收，不能再被 kill(pid, 0) 找到
    pid = int(pid_file.read_text())
    for _ in range(20):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    else:
        pytest.fail(f"超时后 npm 子进程 {pid} 仍存活")


def test_check_updates_route_forces_latest_and_attaches_update(monkeypatch):
    """POST /agents/check-updates 绕过缓存重查 latest，给卡片带 latestVersion/updateTo。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    agents._pkg_latest_cache.clear()
    monkeypatch.setattr(agents, "_detect_cli", lambda cmd: {
        "installed": True, "version": "1.0.0", "path": "/usr/bin/" + cmd, "error": "",
    })
    monkeypatch.setattr(agents, "_npm_latest_version", lambda pkg, force=False: "2.0.0")
    app = FastAPI()
    app.include_router(agents.router)
    with TestClient(app) as client:
        r = client.post("/agents/check-updates")
        assert r.status_code == 200
        data = {a["id"]: a for a in r.json()["agents"]}
    claude = data["claude"]
    assert claude["latestVersion"] == "2.0.0"
    assert claude["updateTo"] == "2.0.0"
    assert claude["version"] == "1.0.0"
    # builtin 不查 latest、不带 updateTo
    assert "updateTo" not in data["desktop-agent"]


def test_check_updates_force_bypasses_ttl(monkeypatch):
    """force=True 必须绕过 10 分钟缓存，force=False 命中缓存不重复请求。"""
    calls = {"n": 0}

    class FakeResp:
        status_code = 200

        def json(self):
            calls["n"] += 1
            return {"version": f"9.9.{calls['n']}"}

    agents._pkg_latest_cache.clear()
    monkeypatch.setattr(agents.requests, "get", lambda *a, **k: FakeResp())
    v1 = agents._npm_latest_version("pkg-x")
    v2 = agents._npm_latest_version("pkg-x")          # 命中缓存
    v3 = agents._npm_latest_version("pkg-x", True)    # 强制刷新
    assert v1 == v2 == "9.9.1"
    assert v3 == "9.9.2"


def test_scoped_package_latest_lookup_uses_rsplit(monkeypatch):
    """回归：@scope/name@latest 用 split('@')[0] 会切成空串 → 永远查不到 latest。"""
    calls = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {"version": "2.1.358"}

    monkeypatch.setattr(agents.requests, "get",
                        lambda url, **k: (calls.append(url), FakeResp())[1])
    agents._pkg_latest_cache.clear()
    d = {"id": "claude"}
    det = {"installed": True, "version": "2.1.352"}
    agents._attach_update(d, det, force=True)
    assert calls and calls[0].endswith("/@anthropic-ai/claude-code/latest"), calls
    assert d["latestVersion"] == "2.1.358"
    assert d["updateTo"] == "2.1.358"


def test_failed_latest_lookup_does_not_poison_cache(monkeypatch):
    """回归：一次网络失败不应把空值写进 10 分钟缓存。"""
    def boom(*a, **k):
        raise RuntimeError("net down")

    agents._pkg_latest_cache.clear()
    monkeypatch.setattr(agents.requests, "get", boom)
    assert agents._npm_latest_version("@anthropic-ai/claude-code", True) == ""
    assert agents._pkg_latest_cache["@anthropic-ai/claude-code"]["at"] == 0.0
