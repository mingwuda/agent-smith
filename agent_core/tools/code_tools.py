"""代码执行工具"""
import difflib
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
from io import StringIO
from pathlib import Path
from typing import Optional

from langchain_core.tools import tool

from tool_result import annotate_for_model
from tools.file_tools import resolve_workspace, check_write_permission, save_overflow, overflow_hint
from tools.resource_limits import inject_prologue, popen_kwargs
from tools.shell_tools import _snapshot_meta

MAX_PYTHON_OUTPUT_CHARS = 20000
PYTHON_OUTPUT_HEAD_CHARS = 8000
PYTHON_OUTPUT_TAIL_CHARS = 8000

# ── run_python 写权限静态检查（P0 安全边界）────────────────────
# run_python 子进程可写任意路径，此前完全绕过 file_tools 的授权体系。
# 这里用 AST 静态提取脚本里的「写目标路径」字面量，交给统一的
# check_write_permission 判定；命中未授权路径 → 返回 __PERMISSION_NEEDED__，
# 与 write_file/edit_file 同一条授权流（前端弹「授权写入」按钮）。
# ponytail: 声明式检查的天花板——只看 AST 字面量，不看运行时行为；
# open(w) 用变量拼路径、os.system 二次执行等间接写拦不住。
# 升级路径：OS 沙箱（bwrap/容器）或子进程内 hook open() 强制校验。
import ast as _ast


def _extract_write_targets(code: str) -> list[str]:
    """从 Python 代码静态提取疑似写目标的路径字面量。

    覆盖：open(path, "w"/"a"/"x"/"r+")、Path.write_text/write_bytes、
    Path.open("w")、shutil.copy/copyfile/move、os.replace/rename/makedirs。
    只取字符串常量与 / 字面量拼接（BinOp(Str / Str)），变量路径无法静态判定。
    """
    targets: list[str] = []

    def _lit(node) -> Optional[str]:
        if isinstance(node, _ast.Constant) and isinstance(node.value, str):
            return node.value
        if (isinstance(node, _ast.BinOp) and isinstance(node.op, _ast.Div)
                and isinstance(node.left, _ast.Constant) and isinstance(node.left.value, str)):
            right = node.right
            if isinstance(right, _ast.Constant) and isinstance(right.value, str):
                return node.left.value + "/" + right.value
        # Path("...") 构造调用：提取其字符串参数
        if (isinstance(node, _ast.Call) and isinstance(node.func, _ast.Name)
                and node.func.id == "Path" and node.args
                and isinstance(node.args[0], _ast.Constant) and isinstance(node.args[0].value, str)):
            return node.args[0].value
        return None

    try:
        tree = _ast.parse(code)
    except SyntaxError:
        return targets

    _WRITE_MODES = {"w", "a", "x", "r+", "w+", "a+"}
    for n in _ast.walk(tree):
        if isinstance(n, _ast.Call):
            f = n.func
            fname = f.id if isinstance(f, _ast.Name) else (f.attr if isinstance(f, _ast.Attribute) else "")
            if fname == "open":
                # 两种形态：内建 open(path, mode) 与 Path 实例的 p.open(mode)。
                # 后者路径在 func.value、mode 在 args[0]；此前按内建形态解析，
                # 结果 p.open("w") 被整条漏掉（mode 被误当成路径，docstring 名不副实）。
                if isinstance(f, _ast.Attribute):
                    path_node = f.value
                    mode_arg = n.args[0] if n.args else None
                else:
                    path_node = n.args[0] if n.args else None
                    mode_arg = n.args[1] if len(n.args) > 1 else None
                mode = None
                if isinstance(mode_arg, _ast.Constant) and isinstance(mode_arg.value, str):
                    mode = mode_arg.value
                for kw in n.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, _ast.Constant) and isinstance(kw.value.value, str):
                        mode = kw.value.value
                if mode and path_node is not None and any(m in mode for m in _WRITE_MODES):
                    p = _lit(path_node)
                    if p:
                        targets.append(p)
            elif fname in ("write_text", "write_bytes"):
                # Path("...").write_text("y")：路径在 func.value（Attribute 的宿主）上
                p = _lit(f.value) if isinstance(f, _ast.Attribute) else None
                if p:
                    targets.append(p)
            elif fname in ("copy", "copyfile", "copy2", "move") and len(n.args) >= 2:
                p = _lit(n.args[1])
                if p:
                    targets.append(p)
            elif fname in ("replace", "rename") and len(n.args) >= 2:
                # os.replace/rename(src, dst)：目标是第二个参数，此前取 args[0]
                # 只检查了源路径，重命名到工作区外不会被拦。
                p = _lit(n.args[1])
                if p:
                    targets.append(p)
            elif fname in ("makedirs", "mkdir") and n.args:
                p = _lit(n.args[0])
                if p:
                    targets.append(p)
    return targets


def _check_python_write_permissions(code: str) -> Optional[str]:
    """检查脚本中的写目标是否都在允许范围内。返回 None=放行；str=拒绝信息。"""
    ws = resolve_workspace()
    for raw in _extract_write_targets(code):
        p = Path(raw)
        # Windows 下 "C:/x" 的 is_absolute() 为 True，但盘符相对路径（"C:x"）为
        # False 且有 anchor；只看 is_absolute() 会把它拼到工作区下造成误放行。
        target = p if (p.is_absolute() or p.anchor) else (ws / p if ws else p)
        denial = check_write_permission(target)
        if denial:
            return (
                f"{denial}\n"
                f"（run_python 检测到脚本将写入工作区外路径: {raw}）\n"
                "请改用 write_file/edit_file 工具走授权流程，或让用户在界面授权该路径后重试。"
                "不要用 run_python/run_shell 绕过文件写授权。"
            )
    return None

DIFF_MARKER = "__DIFF__:"
DIFF_MAX_LINES = 500
DIFF_CONTEXT_LINES = 3  # 每个改动块前后的上下文行数

# ── 实时输出流 ──
_progress_lock = threading.Lock()
_progress_lines: list[str] = []
_progress_running = False


def get_progress_since(index: int) -> tuple[list[str], int]:
    """获取 index 之后的新增行，返回 (新行列表, 当前总行数)。供 SSE 端点调用。"""
    with _progress_lock:
        return list(_progress_lines[index:]), len(_progress_lines)


def is_progress_running() -> bool:
    return _progress_running


class _ProgressIO(StringIO):
    """写日志的同时推送到全局进度列表"""
    def write(self, s: str) -> int:
        n = super().write(s)
        if s:
            with _progress_lock:
                _progress_lines.append(s)
        return n


def _gen_diff_lines(old_content: str, new_content: str) -> Optional[list[dict]]:
    """对比新旧内容字符串，返回行级 diff 列表（以改动为中心，带上下文窗口）"""
    old_lines = old_content.splitlines()
    new_lines = new_content.splitlines()

    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    opcodes = sm.get_opcodes()

    total_added = 0
    total_removed = 0
    diff = []

    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            block_len = i2 - i1
            if block_len <= 2 * DIFF_CONTEXT_LINES + 2:
                for k in range(i1, i2):
                    diff.append({"t": " ", "c": old_lines[k]})
            else:
                for k in range(i1, min(i1 + DIFF_CONTEXT_LINES, i2)):
                    diff.append({"t": " ", "c": old_lines[k]})
                skipped = block_len - 2 * DIFF_CONTEXT_LINES
                if skipped > 0:
                    diff.append({"t": "…", "c": f"  ... (省略 {skipped} 行未变内容) ..."})
                for k in range(max(i1 + DIFF_CONTEXT_LINES, i2 - DIFF_CONTEXT_LINES), i2):
                    diff.append({"t": " ", "c": old_lines[k]})
        elif tag == "replace":
            total_removed += (i2 - i1)
            total_added += (j2 - j1)
            for k in range(i1, i2):
                diff.append({"t": "-", "c": old_lines[k]})
            for k in range(j1, j2):
                diff.append({"t": "+", "c": new_lines[k]})
        elif tag == "delete":
            total_removed += (i2 - i1)
            for k in range(i1, i2):
                diff.append({"t": "-", "c": old_lines[k]})
        elif tag == "insert":
            total_added += (j2 - j1)
            for k in range(j1, j2):
                diff.append({"t": "+", "c": new_lines[k]})

        if len(diff) >= DIFF_MAX_LINES:
            diff = diff[:DIFF_MAX_LINES]
            diff.append({"t": "…", "c": f"... 还有更多变更（仅展示了前 {DIFF_MAX_LINES} 行）"})
            break

    if total_added == 0 and total_removed == 0:
        return None
    return [{"t": d["t"], "c": d["c"]} for d in diff]


def _diff_to_json(lines: list[dict], added: int, removed: int) -> str:
    payload = json.dumps(
        {"added": added, "removed": removed, "diff": lines},
        ensure_ascii=False,
    )
    return f"\n{DIFF_MARKER}{payload}"


def _gen_file_diff(before_path: Path, after_content: str) -> Optional[str]:
    """对比旧文件和 new_content，返回 diff JSON 字符串或 None（供 file_tools 使用）"""
    old_content = ""
    try:
        if before_path.exists():
            old_content = before_path.read_text(encoding="utf-8")
    except Exception:
        return None
    diff_lines = _gen_diff_lines(old_content, after_content)
    if diff_lines is None:
        return None
    added = sum(1 for d in diff_lines if d["t"] == "+")
    removed = sum(1 for d in diff_lines if d["t"] == "-")
    return _diff_to_json(diff_lines, added, removed)


def _snapshot_files(workspace: Path) -> dict[str, tuple]:
    """扫描工作区文件，返回 {相对路径: (mtime, size)} 元数据快照。

    ponytail: 此前这里自己实现全量 read_text 内容快照（200 文件 × <2MB 全读入内存，
    每次调用前后各一遍 = O(workspace) 磁盘读 ×2）。shell_tools._snapshot_meta 已有
    更聪明的 mtime+size 方案（仅 stat，不读内容），语义上等价——mtime+size 变化
    才生成 diff，未变的文件内容不可能变。统一复用 shell 的实现，两套快照不再漂移。
    """
    return _snapshot_meta(workspace)


@tool
async def run_python(code: str) -> str:
    """执行 Python 代码并返回 stdout 输出。对于计算、数据分析、脚本测试非常有用。

    资源限制由 resource_limits 统一控制（见 README「子进程资源限制」），
    超限时进程被操作系统终止，表现为 MemoryError / 非零退出码 / ⌛ 超时。

    写权限协议：本工具与 write_file/edit_file 共用同一套工作区写权限策略。
    若脚本静态检测到将写入工作区外路径且未获授权，会返回以
    `__PERMISSION_NEEDED__:` 开头的拦截信息且**不会执行**——此时必须停止，
    改用 write_file/edit_file 走授权流程，或请用户在界面授权该路径。
    不要用 run_python/run_shell 绕过文件写授权。
    """
    global _progress_running, _progress_lines

    # ── 写权限检查（P0：与 file tools 同一策略层）──
    denial = _check_python_write_permissions(code)
    if denial:
        return denial

    # ── 重置进度记录 ──
    with _progress_lock:
        _progress_lines = []
        _progress_running = True

    # ── 执行前文件元数据快照（仅 stat 不读内容，走线程池避免阻塞事件循环）──
    workspace = resolve_workspace()
    before_snapshot = await asyncio.to_thread(_snapshot_files, workspace)

    # ── 执行代码（独立子进程，不阻塞事件循环，支持超时）──
    output = ""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".py", delete=False, encoding="utf-8", dir=workspace
        ) as f:
            # 资源限制：默认在脚本首部插 setrlimit 代码（评审 P1-7：不用 preexec_fn，
            # 避免多线程进程 fork 后 exec 前死锁）。
            # inject_prologue 会把这段插到 `from __future__` 之后——模型写现代 Python
            # 常带该导入，直接前置会 SyntaxError。
            f.write(inject_prologue(code))
            temp_path = f.name

        proc = await asyncio.create_subprocess_exec(
            sys.executable, temp_path,
            cwd=workspace,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            # 默认 {}；仅 MOSS_RLIMIT_MODE=preexec 时才有内容（排障回退路径）
            **popen_kwargs(),
        )

        async def _reader() -> None:
            nonlocal output
            assert proc.stdout is not None
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\n")
                output += line + "\n"
                with _progress_lock:
                    _progress_lines.append(line)

        # 设置超时，避免脚本无限阻塞（默认 300s = 5 分钟）
        PYTHON_TIMEOUT = int(os.environ.get("PYTHON_TIMEOUT", "300"))
        reader_task = asyncio.create_task(_reader())
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=PYTHON_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            # 超时分支原本直接 return，reader_task 会一直挂着读已关闭的管道，
            # 事件循环关闭时抛 "Task was destroyed but it is pending"。
            reader_task.cancel()
            return (
                f"⌛ 脚本执行超时（{PYTHON_TIMEOUT}s），已强制终止。\n"
                f"已输出 {len(output)} 字符:\n{output[-2000:] if output else '（无输出）'}"
            )
        try:
            await asyncio.wait_for(reader_task, timeout=5)
        except asyncio.TimeoutError:
            reader_task.cancel()

        if proc.returncode != 0:
            return f"❌ 执行出错 (exit {proc.returncode}): {output or '（无输出）'}"

    except Exception as e:
        return f"❌ 执行出错: {type(e).__name__}: {e}"
    finally:
        _progress_running = False
        if temp_path:
            try:
                os.unlink(temp_path)
            except Exception:
                pass

    # ── 执行后检测文件内容变化（同样走线程池）──
    # 快照只是 mtime+size 元组，用它筛出「疑似变更」的文件，只对这些文件读全文 diff；
    # 未变化的文件零读盘。before 内容已随快照丢弃——唯一的取舍是
    # 「已有文件被修改」时拿不到旧文本，退化为「当前内容 vs 空串」全量标 +（见下）。
    diffs = []
    after_snapshot = await asyncio.to_thread(_snapshot_files, workspace)
    for rel, before_meta in before_snapshot.items():
        after_meta = after_snapshot.get(rel)
        if after_meta is None or after_meta == before_meta:
            continue  # 未变化或已删除
        # mtime/size 变了 → 读当前全文做 diff。
        # ponytail: before 的内容没有留存（元数据快照不读正文），
        # 与空串对比会把全文标成新增——信息量有限但方向正确（该文件确实变了）；
        # 若日后需要精确的行级 -/+，升级路径是 before 阶段对「小文件」留存内容
        # （回到旧的读全文方案，仅对疑似热点文件），或从 git 工作区取 HEAD 版本。
        try:
            after_content = (workspace / rel).read_text(encoding="utf-8")
        except Exception:
            continue
        lines = _gen_diff_lines("", after_content)
        if lines:
            added = sum(1 for d in lines if d["t"] == "+")
            removed = sum(1 for d in lines if d["t"] == "-")
            diffs.append(_diff_to_json(lines, added, removed))
    # 检查新增文件
    for rel, after_meta in after_snapshot.items():
        if rel not in before_snapshot:
            try:
                after_content = (workspace / rel).read_text(encoding="utf-8")
            except Exception:
                continue
            if after_content.strip():
                lines = _gen_diff_lines("", after_content)
                if lines:
                    added = sum(1 for d in lines if d["t"] == "+")
                    removed = sum(1 for d in lines if d["t"] == "-")
                    diffs.append(_diff_to_json(lines, added, removed))

    # ── 组装输出 ──
    if not output:
        # 让模型知道「成功但无输出」不等于失败（文案统一由 tool_result 维护）
        output = annotate_for_model("", "empty")
    elif len(output) > MAX_PYTHON_OUTPUT_CHARS:
        spill = save_overflow(output, tag="python")
        hint = overflow_hint(spill, len(output))
        output = (
            "⚠️ Python 输出较大，未将完整日志放入模型上下文。\n"
            f"输出字符数: {len(output)}\n"
            "请将需要长期保存的日志写入工作区文件，或针对关键片段继续分析。\n\n"
            f"--- 输出开头 {PYTHON_OUTPUT_HEAD_CHARS} 字符 ---\n"
            f"{output[:PYTHON_OUTPUT_HEAD_CHARS]}\n\n"
            f"--- 输出结尾 {PYTHON_OUTPUT_TAIL_CHARS} 字符 ---\n"
            f"{output[-PYTHON_OUTPUT_TAIL_CHARS:]}"
        ) + hint

    result = output.rstrip()
    if diffs:
        all_diffs = []
        total_added = 0
        total_removed = 0
        for d in diffs:
            try:
                # d 格式: "\n__DIFF__:{json}"
                idx = d.index(DIFF_MARKER) + len(DIFF_MARKER)
                payload = json.loads(d[idx:])
                all_diffs.extend(payload.get("diff", []))
                total_added += payload.get("added", 0)
                total_removed += payload.get("removed", 0)
            except Exception:
                continue
        if all_diffs:
            combined = json.dumps(
                {"added": total_added, "removed": total_removed, "diff": all_diffs[:DIFF_MAX_LINES]},
                ensure_ascii=False,
            )
            result += f"\n{DIFF_MARKER}{combined}"
    return result


TOOLS = [run_python]
