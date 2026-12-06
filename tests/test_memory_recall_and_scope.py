"""记忆三项优化回归测试：

1. 记忆版本号（version）：写入/删除/过期 bump，graph 缓存键据此当天重建。
2. 查询时自动召回（_memory_recall_block）：按当轮 query 检索记忆注入。
3. project scope 接通：remember 自动附带项目标记；recall/搜索按项目+全局召回。

均不依赖网络/真实 LLM。
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent_core"))

from agent_core.memory.local_memory import LocalMemory  # noqa: E402


def _make():
    tmp = tempfile.mkdtemp(prefix="mem_scope_")
    return LocalMemory(Path(tmp))


# ── 1. 记忆版本号 ──────────────────────────────────────────────

def test_version_bumps_on_write_and_delete():
    """set 新建/更新内容 bump version；相同值覆盖不 bump；delete bump。"""
    mem = _make()
    v0 = mem.version
    mem.set("k1", "内容甲")
    assert mem.version > v0, "新建记忆应 bump 版本号"
    v1 = mem.version
    mem.set("k1", "内容甲")  # 相同值覆盖
    assert mem.version == v1, "相同值覆盖只刷 meta，不应 bump"
    mem.set("k1", "内容乙")
    assert mem.version > v1, "内容变化应 bump"
    v2 = mem.version
    mem.delete("k1")
    assert mem.version > v2, "删除应 bump"


def test_version_bumps_on_expiry():
    """TTL 过期被 _purge_expired 清理时也应 bump（下游缓存据此重建）。"""
    mem = _make()
    mem.set("ephemeral", "短暂记忆", ttl=1)
    v0 = mem.version
    with_fresh = LocalMemory(mem.data_dir)
    assert with_fresh.version == 0, "新实例初始版本为 0"
    time.sleep(1.1)
    with_fresh.get("ephemeral")  # 触发惰性过期清理
    assert with_fresh.get("ephemeral") is None
    assert with_fresh.version > 0, "过期清理应 bump 版本号"


# ── 2. 查询时自动召回 ──────────────────────────────────────────

def _setup_recall_env(monkeypatch, tmp_path):
    """隔离 recall 的记忆实例与用户上下文。

    注意项目里存在双模块路径（agent_core.memory.local_memory 与 memory.local_memory
    同文件不同模块对象，取决于 sys.path 注入顺序），helpers/tools 运行时用的是
    memory.local_memory —— 两处都要 patch，否则 monkeypatch 只改了一边。
    """
    import agent_core.memory.local_memory as lm_a
    import memory.local_memory as lm_b
    mem = LocalMemory(tmp_path / "recall_mem")
    fake = lambda uid=None: mem
    monkeypatch.setattr(lm_a, "get_memory", fake)
    monkeypatch.setattr(lm_b, "get_memory", fake)
    return mem, lm_b


def test_recall_block_returns_hit(monkeypatch):
    """有相关记忆时返回注入块；无命中/过短消息返回 None。"""
    tmp = Path(tempfile.mkdtemp(prefix="recall_"))
    mem, lm = _setup_recall_env(monkeypatch, tmp)
    mem.set("exp.git", "git merge 冲突时先 rebase 再解冲突")

    import agent_core.agent_helpers as ah
    block = ah._memory_recall_block("帮我解决一下 git 冲突的问题", "u1")
    assert block is not None
    assert "exp.git" in block
    assert "相关长期记忆" in block

    # 无命中
    assert ah._memory_recall_block("今天天气怎么样啊朋友", "u1") is None
    # 过短消息直接跳过
    assert ah._memory_recall_block("hi", "u1") is None


def test_recall_block_respects_project_scope(monkeypatch):
    """项目上下文时只召回该项目+全局记忆，不串其他项目。"""
    tmp = Path(tempfile.mkdtemp(prefix="recall_proj_"))
    mem, lm = _setup_recall_env(monkeypatch, tmp)
    mem.set("proj_a_note", {"v": "项目A的部署脚本在 scripts/deploy.sh", "project": "projA"})
    mem.set("proj_b_note", {"v": "项目B的部署脚本在 bin/deploy.sh", "project": "projB"})
    mem.set("global_note", "全局：部署前先跑测试")

    import agent_core.agent_helpers as ah
    ctx = lm.ContextVar("t_proj2", default="")
    monkeypatch.setattr(lm, "_current_project", ctx)
    ctx.set("projA")

    block = ah._memory_recall_block("部署脚本", "u1")
    assert block is not None
    assert "proj_a_note" in block, "应召回当前项目的记忆"
    assert "global_note" not in block, "query 与全局记忆无字面重叠，不应命中"
    assert "proj_b_note" not in block, "不应串到其他项目"

    # 换一个与全局记忆有字面重叠的 query，验证全局记忆随项目上下文一并召回
    block2 = ah._memory_recall_block("部署前先跑", "u1")
    assert block2 is not None
    assert "global_note" in block2, "全局记忆应与项目记忆一并召回"
    assert "proj_b_note" not in block2, "不应串到其他项目"


# ── 3. project scope 接通 ──────────────────────────────────────

def test_search_scoped_project_includes_global():
    """project 过滤 = 项目专属记忆 + 无标记全局记忆（query 需与内容字面相关）。"""
    mem = _make()
    mem.set("a_note", {"v": "项目A专属配置：部署脚本在 scripts/", "project": "projA"})
    mem.set("b_note", {"v": "项目B专属配置：部署脚本在 bin/", "project": "projB"})
    mem.set("global_note", "全局约定：部署前先跑测试，部署流程见 docs")
    out = mem.search_scoped("部署", project="projA")
    assert "a_note" in out
    assert "global_note" in out, "无 project 标记的全局记忆应一并召回"
    assert "b_note" not in out


def test_remember_tool_attaches_project(monkeypatch):
    """remember 工具在项目上下文中写入时自动附带 project 标记；global: 前缀豁免。"""
    tmp = Path(tempfile.mkdtemp(prefix="remember_"))
    mem = LocalMemory(tmp / "mem")

    import agent_core.memory.local_memory as lm
    import agent_core.tools.memory_tools as mt
    monkeypatch.setattr(mt, "get_memory", lambda uid=None: mem)

    ctx = lm.ContextVar("t_proj3", default="")
    monkeypatch.setattr(mt, "get_current_project", lambda: ctx.get())

    ctx.set("projA")
    mt.remember.invoke({"key": "deploy-path", "value": "部署脚本在 scripts/"})
    val = mem.get("deploy-path")
    assert isinstance(val, dict) and val.get("project") == "projA"
    assert val.get("v") == "部署脚本在 scripts/"

    # global: 豁免 → 存为纯字符串全局记忆
    mt.remember.invoke({"key": "global:偏好", "value": "深色主题"})
    val = mem.get("偏好")
    assert val == "深色主题", "global: 前缀应存为全局记忆而非 dict"

    # 无项目上下文 → 全局记忆
    ctx.set("")
    mt.remember.invoke({"key": "plain", "value": "普通全局记忆"})
    assert mem.get("plain") == "普通全局记忆"


def test_recall_tool_defaults_to_current_project(monkeypatch):
    """recall_memory 未显式传 project 时默认用当前上下文项目（含全局记忆）。"""
    tmp = Path(tempfile.mkdtemp(prefix="recall_tool_"))
    mem = LocalMemory(tmp / "mem")
    mem.set("proj_only", {"v": "项目内事实", "project": "projA"})
    mem.set("global_fact", "全局事实")
    mem.set("other_proj", {"v": "别家项目事实", "project": "projB"})

    import agent_core.memory.local_memory as lm
    import agent_core.tools.memory_tools as mt
    monkeypatch.setattr(mt, "get_memory", lambda uid=None: mem)
    ctx = lm.ContextVar("t_proj4", default="")
    monkeypatch.setattr(mt, "get_current_project", lambda: ctx.get())

    ctx.set("projA")
    out = mt.recall_memory.invoke({"query": "事实"})
    assert "proj_only" in out
    assert "global_fact" in out
    assert "other_proj" not in out

    # 跨项目检索：project="*"
    out_all = mt.recall_memory.invoke({"query": "事实", "project": "*"})
    assert "other_proj" in out_all
