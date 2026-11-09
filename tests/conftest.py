"""pytest 全局数据隔离

把整个测试过程的 HOME 重定向到一次性临时目录，使所有会话 / 记忆 / 认证 /
工作区数据落到临时 HOME 下的 ~/.desktop_agent，绝不触碰真实用户数据
（如 /root/.desktop_agent/users/admin/...）。

必须在本文件顶层、任何 agent_core / user_manager / session_store 导入
之前设置：这些模块在 import 时就用 Path.home() 固化数据目录常量。
pytest 收集测试时会先导入 conftest.py 再导入测试模块，因此时机成立。

测试结束后临时目录由 atexit 钩子清理（不残留 test_xxx 会话 / 用户目录）。
"""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

_TMP_HOME = Path(tempfile.mkdtemp(prefix="desktop_agent_pytest_home_"))
os.environ["HOME"] = str(_TMP_HOME)
os.environ["USERPROFILE"] = str(_TMP_HOME)  # Windows 兼容（Path.home 走 USERPROFILE）

# 外部服务隔离：测试进程继承的 Jev key 会让 loop_guard / 验证码校验等接入点
# 在单测里发起真实 HTTP 调用（慢且不稳定）。测试一律走 fake client，弹掉该 key。
os.environ.pop("TYPESAFE_API_KEY", None)

# 配置隔离：设置页保存时会把这两项写进服务进程的 os.environ，从 agent 内跑 pytest
# 会继承它们，导致压缩阈值被抬到 128000×0.85 → 压缩类用例「阈值未触发」假失败。
# 需要这些值的用例自己用 monkeypatch 设置。
os.environ.pop("AGENT_CONTEXT_WINDOW_TOKENS", None)
os.environ.pop("AGENT_COMPACTION_RATIO", None)

# pytest 不会自动清理 mkdtemp 目录，注册进程退出钩子确保测试完删掉临时数据
atexit.register(shutil.rmtree, _TMP_HOME, ignore_errors=True)
