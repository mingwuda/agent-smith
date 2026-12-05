"""回归：agent 系统提示不得重复携带工具已自带的使用规则。

背景：原 _build_system_prompt 常驻「长任务异步」「ask_user 征询」两段（~696 tok/轮，实测 cl100k_base）。
但 run_shell 超时返回值已逐条列出跟进工具、ask_user docstring 已完整描述使用场景与参数。
Freehand 借鉴点：harness 少预设 —— 重复的规则是成本不是护栏。
"""
import ast
from pathlib import Path

INIT = Path(__file__).resolve().parents[1] / "agent_core" / "agent_init.py"
ASK_TOOL = Path(__file__).resolve().parents[1] / "agent_core" / "tools" / "ask_user_tools.py"
SHELL_TOOL = Path(__file__).resolve().parents[1] / "agent_core" / "tools" / "shell_tools.py"


def test_system_prompt_has_no_duplicated_tool_rules():
    tree = ast.parse(INIT.read_text(encoding="utf-8"))
    strings = [n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    joined = "\n".join(strings)
    assert "长任务异步处理" not in joined, "长任务规则已由 run_shell 动态反馈覆盖，不应常驻 prompt"
    assert "用户决策征询" not in joined, "ask_user 规则已由工具 docstring 覆盖，不应常驻 prompt"


def test_tool_descriptions_still_cover_the_rules():
    ask = ASK_TOOL.read_text(encoding="utf-8")
    shell = SHELL_TOOL.read_text(encoding="utf-8")
    assert "适用场景" in ask and "阻塞" in ask, "ask_user docstring 必须保留使用场景与阻塞语义"
    assert "get_async_task(task_id=" in shell, "run_shell 超时反馈必须列出跟进工具"
