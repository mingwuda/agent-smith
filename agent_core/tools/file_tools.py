"""文件操作工具（高性能版）

支持：
- 按行区域读 / 按字节偏移随机读
- 多格式读取（对齐 Claude Read）：PDF / docx / xlsx / ipynb / json / csv / 图片
  ——图片在视觉模型可用时直接以 image_url 附带进工具结果，纯文本模型自动降级为视觉描述
- write_file：整体覆写 / 追加（append=True）
- edit_file：文本（或正则）替换 / 按行区间替换 / 按行插入（start_line 行模式）
- 所有写入操作自动生成行级 diff

写工具只有 2 个（write_file / edit_file），其余写场景全部由参数模式覆盖：
单工具哲学——一个工具多种模式，避免同类场景堆一堆近义工具干扰模型选择。
"""
import base64
import difflib
import functools
import json
import mmap
import os
import re
import secrets
import threading
import time
from collections import defaultdict
from contextvars import ContextVar
from pathlib import Path
from typing import Optional
from langchain_core.tools import tool

# 工作区由调用方注入（ContextVar：每个 async 请求/任务各自独立，避免并发串目录）
_workspace_ctx: ContextVar[Optional[Path]] = ContextVar("file_tools_workspace", default=None)

# ── 文件写互斥锁 ──────────────────────────────────────────
# 并行的子代理（delegate_tasks_parallel）在各自独立线程里执行文件写工具，
# ContextVar 无法跨线程共享锁，必须用真正的 threading.Lock 做进程内互斥，
# 避免多个子代理/主代理同时写同一文件相互覆盖。
#
# ponytail: 进程内全局写锁，串行化所有文件写（保证不互相覆盖，够用）；
# 已知边界：粒度是整个工作区的写，而非按文件，高并发写时吞吐会串行化。
# 若未来要提升并发写，可升级为「按 resolved 路径的 per-file 锁」。
_WRITE_LOCK = threading.RLock()


def _write_locked(fn):
    """装饰器：让文件写工具在读-改-写全程持有全局写锁。

    与 @tool 配合时写在 @tool 下方（先加锁，再被 @tool 包成 StructuredTool）：
        @tool
        @_write_locked
        def write_file(...): ...
    这样并发子代理线程执行 write_file 时会被 _WRITE_LOCK 互斥，
    避免 read-modify-write 之间被其他线程插队导致互相覆盖。
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _WRITE_LOCK:
            return fn(*args, **kwargs)

    return wrapper


MAX_FILE_RETURN_CHARS = 20000
FILE_HEAD_CHARS = 8000
FILE_TAIL_CHARS = 8000

# ── 截断溢出转存（大输出管理）────────────────────────────────
# 截断只保头尾时，中间内容不再丢失：完整原文转存到工作区 .agent_overflow/ 下，
# 返回文本给出文件路径 + 行号表，模型可用 read_file 的 start_line/max_lines 分段回查。
# ponytail: 目录固定为工作区下 .agent_overflow/，_snapshot_meta 不扫描点开头目录，
# 所以转存文件不会污染 run_shell/run_python 的工作区变更检测。
OVERFLOW_DIR_NAME = ".agent_overflow"
# 转存文件保留个数上限，超出时删最旧（防目录无限增长）
OVERFLOW_KEEP_MAX = 50

DIFF_MARKER = "__DIFF__:"
DIFF_MAX_LINES = 500   # 最多展示 500 行 diff（按显示行计算）
DIFF_CONTEXT_LINES = 3 # 每个改动块前后的上下文行数

# ── 多格式文件读取（对齐 Claude Code Read 的能力）──
# PDF 每页上限：pdfminer 抽出的文本每页封顶，防止整本 PDF 撑爆返回
_PDF_MAX_PAGE_CHARS = 6000
# 结构化/富文本格式整文件抽取的字符上限
_DOC_MAX_CHARS = 20000
# Jupyter notebook 整文件转换的字符上限
_NB_MAX_CHARS = 20000
# 图片直接进上下文的字节上限（超过则走视觉模型描述而不是塞 data URL）
_IMAGE_INLINE_MAX_BYTES = 400 * 1024

# 图片后缀 → MIME（与 ocr_tools._MIME_BY_SUFFIX 同表，读工具需要独立判定）
_IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
}

# ── 行缓存：避免同一文件反复读取 ──
_line_cache: dict[str, tuple[list[str], float]] = {}
LINE_CACHE_TTL = 2.0  # 秒

# ── 工作区外编辑权限（按用户隔离，持久化到用户 permissions.json） ──
_current_user_ctx: ContextVar[str] = ContextVar("file_tools_user", default="default")
_outside_auths: dict[str, list[str]] = defaultdict(list)
_OUTSIDE_AUTHS_KEY = "outside_auth_paths"


def set_current_user(uid: str) -> None:
    _current_user_ctx.set(uid)


def _load_outside_auths(uid: str) -> list[str]:
    """返回该用户的授权路径列表（内存未命中时从磁盘加载）。"""
    if uid not in _outside_auths or not _outside_auths[uid]:
        try:
            import user_manager
            saved = user_manager.load_permission_state(uid).get(_OUTSIDE_AUTHS_KEY, [])
            if isinstance(saved, list):
                _outside_auths[uid] = [str(p) for p in saved if isinstance(p, str) and p]
        except Exception:
            pass
    return _outside_auths[uid]


def list_outside_auths(uid: str) -> list[str]:
    """查看某用户已持久化的授权路径（供权限查询接口使用）。"""
    return list(_load_outside_auths(uid))


def add_outside_auth(uid: str, path_prefix: str) -> None:
    """授予某用户对指定路径前缀的编辑权限，并持久化（重启后仍有效）。"""
    normalized = Path(path_prefix).expanduser().resolve().as_posix()
    existing = _load_outside_auths(uid)
    normalized_path = Path(normalized)
    # 不重复添加：新路径已被某条已授权前缀包含时跳过
    for p in existing:
        if normalized_path.is_relative_to(Path(p)):
            return
    existing.append(normalized)
    try:
        import user_manager
        user_manager.update_permission_state(uid, _OUTSIDE_AUTHS_KEY, list(existing))
    except Exception:
        pass  # 持久化失败不丢本次进程内授权


def is_path_permitted(target: Path) -> bool:
    """检查目标路径是否在授权白名单中（按路径边界匹配，避免 /tmp/foo 放行 /tmp/foobar）。"""
    target_path = target.expanduser().resolve(strict=False)
    for prefix in _load_outside_auths(_current_user_ctx.get()):
        if target_path.is_relative_to(Path(prefix)):
            return True
    return False


PERMISSION_PREFIX = "__PERMISSION_NEEDED__"  # 前端据此识别"需要授权"


# ── 统一写权限策略层（P0 安全边界）─────────────────────────────
# 背景：此前只有 write_file/edit_file 走 _resolve 校验工作区边界，
# run_python / run_shell 子进程可以写任意路径（README「不做文件系统隔离」），
# 授权约定只写在 file tool 的 docstring 里，靠模型自觉。
# 现在把「路径是否允许写」抽成唯一策略函数，供所有写入路径共用：
#   - file_tools 的 write/edit（原有行为不变）
#   - code_tools.run_python：脚本执行前声明"将写工作区外路径"则拦截
#   - shell_tools.run_shell：命令含工作区外写目标且未授权则拦截
# 注意边界：这是**声明式**检查（静态分析代码/命令文本），不是 OS 级沙箱；
# 混淆/间接写（如 python 里再 exec 字符串）理论上可绕过——彻底隔离需
# bwrap/容器，见 README「不做文件系统隔离」一节。升级路径：接入
# resource_limits 的沙箱模式或容器化执行。
def check_write_permission(target: Path) -> Optional[str]:
    """统一写权限策略：返回 None=允许写；返回 str=拒绝原因（含 __PERMISSION_NEEDED__ 前缀）。

    策略只留一份：直接复用 _resolve，不重写判定顺序。目标已解析成绝对路径，
    故以绝对路径字符串传入（相对路径会被 _resolve 拼到工作区下，语义不同）。
    """
    try:
        _resolve(str(target))
    except ValueError as exc:
        return str(exc)
    return None


def _invalidate_line_cache(path: str):
    # 保留为空实现、兼容旧调用方；read_file 已改为每次真实读盘，无需清缓存
    _line_cache.pop(str(path), None)


def _get_lines_cached(path: Path) -> list[str]:
    """直接读磁盘获取所有行（不缓存）。

    ponytail: 取消 linecache 缓存。原实现用 linecache.getlines 会因 mtime 粒度
    不足或写操作只清私有 _line_cache 而返回陈旧内容，误导 LLM；改为每次真正读盘，
    保证与磁盘一致。文件不大时直接 read_text 性能足够。
    """
    return path.read_text(encoding="utf-8").splitlines(keepends=True)


def set_workspace(path: Path):
    _workspace_ctx.set(path.expanduser().resolve())
    _workspace_ctx.get().mkdir(parents=True, exist_ok=True)


def resolve_workspace() -> Path:
    """返回当前真实工作区路径（供其他模块引用）"""
    return _workspace_ctx.get() or Path.home() / "agent_workspace"


# ═══════════════════════════════════════════════════════════════
#  截断溢出转存（run_shell / read_file / run_python 共用）
# ═══════════════════════════════════════════════════════════════

def save_overflow(text: str, tag: str = "out") -> Optional[Path]:
    """把截断丢掉的完整内容转存到工作区 .agent_overflow/，返回文件路径。

    失败（无工作区/磁盘错误）返回 None，调用方按无转存处理——转存是增强，
    绝不阻断工具主返回。
    """
    try:
        ws = resolve_workspace()
        d = ws / OVERFLOW_DIR_NAME
        d.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = d / f"{stamp}-{secrets.token_hex(3)}-{tag}.txt"
        path.write_text(text, encoding="utf-8")
        # FIFO 清理：只保留最近 OVERFLOW_KEEP_MAX 个，防止目录无限增长
        try:
            olds = sorted(p for p in d.iterdir() if p.is_file())
            for p in olds[:-OVERFLOW_KEEP_MAX] if len(olds) > OVERFLOW_KEEP_MAX else []:
                p.unlink(missing_ok=True)
        except OSError:
            pass
        return path
    except Exception:
        return None


def overflow_hint(path: Optional[Path], total_chars: int) -> str:
    """生成转存提示块。path 为 None 时返回空串（无提示）。"""
    if path is None:
        return ""
    try:
        lines = path.read_text(encoding="utf-8").count("\n") + 1
    except Exception:
        lines = 0
    return (
        f"\n\n💾 完整输出（共 {total_chars} 字符 / 约 {lines} 行）已保存: "
        f"{OVERFLOW_DIR_NAME}/{path.name}\n"
        f"需要查看被截掉的中间段时，用 read_file(\"{OVERFLOW_DIR_NAME}/{path.name}\", "
        f"start_line=N, max_lines=M) 按行分段读取。"
    )


def _generate_diff(file_path: Path, new_content: str, old_content_override: Optional[str] = None) -> str:
    """生成行级 diff JSON，通过 __DIFF__ 标记嵌入返回值尾。

    改进策略：以改动为中心，只展示实际变更行 + 上下文窗口，
    避免大文件（>500 行）因截断导致 +0/-0 的问题。
    """
    old_content = old_content_override
    if old_content is None and file_path.exists() and file_path.is_file():
        try:
            old_content = file_path.read_text(encoding="utf-8")
        except Exception:
            pass

    # 新文件：全部视为新增
    if old_content is None:
        new_lines = new_content.splitlines()
        added = len(new_lines)
        diff = [{"t": "+", "c": l} for l in new_lines[:DIFF_MAX_LINES]]
        if len(new_lines) > DIFF_MAX_LINES:
            diff.append({"t": "…", "c": f"... 还有 {len(new_lines) - DIFF_MAX_LINES} 行未显示"})
        return _diff_payload(added, 0, diff)

    old_lines = old_content.splitlines()
    new_lines = new_content.splitlines()

    # ── 使用 SequenceMatcher 精确定位变更块 ──
    sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    opcodes = sm.get_opcodes()  # [(tag, i1, i2, j1, j2), ...]

    total_added = 0
    total_removed = 0
    display_diff: list[dict] = []

    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            # 不变区域：只在接近上一个/下一个变动块时展示上下文
            block_len = i2 - i1
            if block_len <= 2 * DIFF_CONTEXT_LINES + 2:
                # 块太小，全量展示
                for k in range(i1, i2):
                    display_diff.append({"t": " ", "c": old_lines[k]})
            else:
                # 只展示头部上下文
                for k in range(i1, min(i1 + DIFF_CONTEXT_LINES, i2)):
                    display_diff.append({"t": " ", "c": old_lines[k]})
                # 中间省略
                skipped = block_len - 2 * DIFF_CONTEXT_LINES
                if skipped > 0:
                    display_diff.append({"t": "…", "c": f"  ... (省略 {skipped} 行未变内容) ..."})
                # 展示尾部上下文
                for k in range(max(i1 + DIFF_CONTEXT_LINES, i2 - DIFF_CONTEXT_LINES), i2):
                    display_diff.append({"t": " ", "c": old_lines[k]})
        elif tag == "replace":
            total_removed += (i2 - i1)
            total_added += (j2 - j1)
            for k in range(i1, i2):
                display_diff.append({"t": "-", "c": old_lines[k]})
            for k in range(j1, j2):
                display_diff.append({"t": "+", "c": new_lines[k]})
        elif tag == "delete":
            total_removed += (i2 - i1)
            for k in range(i1, i2):
                display_diff.append({"t": "-", "c": old_lines[k]})
        elif tag == "insert":
            total_added += (j2 - j1)
            for k in range(j1, j2):
                display_diff.append({"t": "+", "c": new_lines[k]})

        # 提前截断显示区，但保留完整的统计计数
        if len(display_diff) >= DIFF_MAX_LINES:
            remaining_ops = len([op for op in opcodes if op[0] != "equal"])  # 粗略估计
            display_diff = display_diff[:DIFF_MAX_LINES]
            display_diff.append({"t": "…",
                                 "c": f"... 还有更多变更（仅展示了前 {DIFF_MAX_LINES} 行）"})
            break

    return _diff_payload(total_added, total_removed, display_diff)


def _diff_payload(added: int, removed: int, diff: list[dict]) -> str:
    """将 diff 数据序列化为 __DIFF__ 标记字符串。"""
    payload = json.dumps(
        {"added": added, "removed": removed, "diff": diff},
        ensure_ascii=False,
    )
    return f"\n{DIFF_MARKER}{payload}"


def _resolve(path: str, allow_outside: bool = False) -> Path:
    _ws = _workspace_ctx.get()
    workspace = (_ws or Path.home() / "agent_workspace").expanduser().resolve()
    raw = Path(path or ".").expanduser()
    target = raw if raw.is_absolute() else workspace / raw
    target = target.resolve(strict=False)
    if allow_outside:
        return target
    # 检查是否在工作区内
    try:
        target.relative_to(workspace)
    except ValueError:
        pass
    else:
        return target
    # 检查是否在允许写入的白名单路径中
    allowed_prefixes = []
    if _ws:
        project_root = _ws.parent
        if (project_root / "skills").is_dir():
            allowed_prefixes.append(project_root / "skills")
        if (project_root / "agent_core" / "samples").is_dir():
            allowed_prefixes.append(project_root / "agent_core" / "samples")
        if Path("/app/skills").is_dir():
            allowed_prefixes.append(Path("/app/skills"))
        if Path("/app/agent_core/samples").is_dir():
            allowed_prefixes.append(Path("/app/agent_core/samples"))
    for prefix in allowed_prefixes:
        try:
            target.relative_to(prefix)
        except ValueError:
            continue
        else:
            return target
    # 检查用户是否已授权此路径
    if is_path_permitted(target):
        return target
    raise ValueError(f"{PERMISSION_PREFIX}:{path} 路径超出工作区，需要用户授权。当前工作区: {workspace}")


def _path_error(exc: ValueError) -> str:
    return f"❌ {exc}"


def _display_path(path: Path, display_root: Optional[Path] = None) -> str:
    _ws = _workspace_ctx.get()
    workspace = (_ws or Path.home() / "agent_workspace").expanduser().resolve()
    base = (display_root or workspace).resolve(strict=False)
    try:
        return path.resolve(strict=False).relative_to(base).as_posix()
    except ValueError:
        return str(path)


def _fmt_size(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


# ═══════════════════════════════════════════════════════════════
#  读操作
# ═══════════════════════════════════════════════════════════════

def _fmt_page_text(pages: list[tuple[int, str]], start_page: int, total_pages: int, fmt_name: str, rel: str) -> str:
    """把 [(页码, 文本)] 渲染成带页码标注的统一返回（PDF / docx 共用）。"""
    if not pages:
        return (
            f"📄 {rel}\n"
            f"❌ 第 {start_page} 页起无可抽取的文本（扫描版 PDF 或纯图片页）。\n"
            f"可用 ocr_image(\"{rel}\") 调视觉模型识别，或用 run_python + PyMuPDF/pypdf 渲染页面。"
        )
    sep = f"\n{'─' * 60}\n"
    total_chars = sum(len(t) for _, t in pages)
    body = sep.join(f"---- 第 {p + 1} 页 ----\n{t}" for p, t in pages).rstrip("\n")
    if len(body) > MAX_FILE_RETURN_CHARS:
        body = (
            f"⚠️ 内容过长（共 {total_chars} 字符），仅保留前 {MAX_FILE_RETURN_CHARS} 字符，"
            f"请缩小页码范围分次读取。"
        )
    header = f"📄 {rel}\n{fmt_name}，共 {total_pages} 页\n{'─' * 60}\n"
    footer = ""
    if pages[-1][0] + 1 < total_pages:
        nxt = pages[-1][0] + 1
        footer = (
            f"\n{'─' * 60}\n"
            f"💡 仍有 {total_pages - pages[-1][0] - 1} 页未读，"
            f"可调用 read_file(\"{rel}\", page={nxt}) 继续"
        )
    return header + body + footer


def _read_pdf(full: Path, rel: str, start_page: int, max_pages: int) -> str:
    """PDF：pdfminer 抽文本（已装依赖），按页分段；扫描版无文本时提示走 ocr_image。"""
    try:
        from pdfminer.high_level import extract_text
        from pdfminer.pdfpage import PDFPage
    except ImportError:
        return f"❌ pdfminer 未安装，无法读取 PDF: {rel}"
    try:
        with open(full, "rb") as f:
            total_pages = sum(1 for _ in PDFPage.get_pages(f, check_extractable=False))
    except Exception as e:
        return f"❌ PDF 页数解析失败: {e}"
    if total_pages == 0:
        return f"❌ 空或损坏的 PDF: {rel}"
    start_page = max(0, min(start_page, total_pages - 1))
    end = min(start_page + max_pages, total_pages)
    try:
        text = extract_text(str(full), page_numbers=range(start_page, end))
    except Exception as e:
        return f"❌ PDF 文本抽取失败: {e}"
    # extract_text 以 \x0c 分页；末页多一个尾 \x0c
    chunks = text.split("\f")
    if chunks and chunks[-1] == "":
        chunks.pop()
    pages = [(start_page + i, c.strip()) for i, c in enumerate(chunks) if c.strip()]
    # 单页过长封顶（扫描版 OCR 残留 / 巨表格）
    pages = [(p, t if len(t) <= _PDF_MAX_PAGE_CHARS else t[:_PDF_MAX_PAGE_CHARS] + f"\n…(第 {p+1} 页超 {_PDF_MAX_PAGE_CHARS} 字符已截断)") for p, t in pages]
    return _fmt_page_text(pages, start_page, total_pages, "PDF", rel)


def _read_docx(full: Path, rel: str, start_page: int, max_pages: int) -> str:
    """docx：解压 zip 抽 word/document.xml 的 <w:t> 段落（stdlib，无需 python-docx）。"""
    import zipfile
    from xml.etree import ElementTree
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(full) as z:
            xml = z.read("word/document.xml")
    except Exception as e:
        return f"❌ docx 解析失败（不是合法 .docx？）: {e}"
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as e:
        return f"❌ docx XML 解析失败: {e}"
    paras = []
    for para in root.iter(f"{W}p"):
        text = "".join(t.text or "" for t in para.iter(f"{W}t"))
        if text.strip():
            paras.append(text)
    if not paras:
        return f"📄 {rel}\n❌ docx 中没有可抽取的文本段落。"
    # ponytail: docx 无"页"概念，把段落按每 40 段一"页"分段翻阅，page 语义与 PDF 对齐
    per_page = 40
    pages = [paras[i:i + per_page] for i in range(0, len(paras), per_page)]
    total_pages = len(pages)
    start_page = max(0, min(start_page, total_pages - 1))
    end = min(start_page + max_pages, total_pages)
    sel = [(start_page + i, "\n".join(pg)) for i, pg in enumerate(pages[start_page:end])]
    return _fmt_page_text(sel, start_page, total_pages, "docx（按段落分页）", rel)


def _read_xlsx(full: Path, rel: str) -> str:
    """xlsx：解压 zip 抽 sharedStrings + 每个 sheet 的单元格（stdlib，无需 openpyxl）。"""
    import zipfile
    from xml.etree import ElementTree
    MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        with zipfile.ZipFile(full) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                sroot = ElementTree.fromstring(z.read("xl/sharedStrings.xml"))
                for si in sroot.iter(f"{MAIN}si"):
                    shared.append("".join(t.text or "" for t in si.iter(f"{MAIN}t")))
            sheets = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))
            out = []
            for si_name, sheet in enumerate(sheets, 1):
                root = ElementTree.fromstring(z.read(sheet))
                rows = []
                for row in root.iter(f"{MAIN}row"):
                    cells = []
                    for c in row.iter(f"{MAIN}c"):
                        # 单元格三种存值方式：shared string (t="s")、内联字符串 (t="inlineStr")、原始值 <v>
                        if c.get("t") == "inlineStr":
                            is_el = c.find(f"{MAIN}is")
                            cells.append("".join(t.text or "" for t in is_el.iter(f"{MAIN}t")) if is_el is not None else "")
                            continue
                        v = c.find(f"{MAIN}v")
                        if v is None or v.text is None:
                            cells.append("")
                        elif c.get("t") == "s":
                            idx = int(v.text)
                            cells.append(shared[idx] if idx < len(shared) else "")
                        else:
                            cells.append(v.text)
                    if any(cells):
                        rows.append(" | ".join(cells))
                name = root.find(f"{MAIN}sheetPr/{MAIN}displayedName")
                out.append(f"---- Sheet {si_name}（{len(rows)} 行）----\n" + "\n".join(rows[:500]))
    except Exception as e:
        return f"❌ xlsx 解析失败（不是合法 .xlsx？）: {e}"
    body = "\n\n".join(out)
    if len(body) > _DOC_MAX_CHARS:
        body = body[:_DOC_MAX_CHARS] + f"\n…(超过 {_DOC_MAX_CHARS} 字符已截断，完整内容可用 run_python + openpyxl 读取)"
    return f"📄 {rel}\nxlsx\n{'─' * 60}\n{body}"


def _nb_render_text(full: Path) -> str:
    """ipynb 全文转 markdown-ish 纯文本（stdlib json，无需 nbformat），不含 header。"""
    data = json.loads(full.read_text(encoding="utf-8"))
    out = []
    for i, cell in enumerate(data.get("cells", []), 1):
        ctype = cell.get("cell_type", "?")
        src = "".join(cell.get("source", [])) if isinstance(cell.get("source"), list) else str(cell.get("source", ""))
        if ctype == "markdown":
            out.append(f"### cell {i} (markdown)\n{src}")
        elif ctype == "code":
            out.append(f"### cell {i} (code)\n{src}")
            for o in cell.get("outputs", []):
                if o.get("output_type") == "stream":
                    out.append(f"--- output(stream) ---\n{''.join(o.get('text', []))}")
                elif o.get("output_type") == "error":
                    out.append(f"--- output(error) ---\n{''.join(o.get('traceback', []))}")
    return "\n\n".join(out)


def _read_ipynb(full: Path, rel: str, start_line: int = 0, max_lines: int = 500) -> str:
    """ipynb 转 markdown-ish 纯文本，支持 start_line/max_lines 按行分段（与文本文件同参）。

    分段后单段仍超长（罕见：单 cell 巨大）时，完整原文转存 .agent_overflow/，中间不丢。
    """
    try:
        text = _nb_render_text(full)
    except Exception as e:
        return f"❌ ipynb 解析失败: {e}"
    lines = text.splitlines(keepends=True)
    total_lines = len(lines)
    start_line = max(0, int(start_line or 0))
    max_lines = max(1, min(int(max_lines or 500), 5000))
    if start_line >= total_lines:
        return f"❌ 起始行 {start_line} 超出 notebook 文本总行数 {total_lines}"
    end_line = min(start_line + max_lines, total_lines)
    body = "".join(lines[start_line:end_line]).rstrip("\n")

    # ponytail: 单段超长只截头并转存全文（与文本路径一致用 save_overflow），
    # 已知天花板：单 cell 巨大时头 8k 后内容需按行回查转存文件
    overflow = ""
    if len(body) > _NB_MAX_CHARS:
        spill = save_overflow(text, tag="ipynb")
        overflow = overflow_hint(spill, len(body))
        body = body[:_NB_MAX_CHARS] + f"\n…(超过 {_NB_MAX_CHARS} 字符已截断)"

    footer = ""
    if end_line < total_lines:
        footer = (
            f"\n{'─' * 60}\n💡 剩余 {total_lines - end_line} 行，"
            f"继续: read_file(\"{rel}\", start_line={end_line}, max_lines={max_lines})"
        )
    return (
        f"📄 {rel}\nJupyter notebook\n行范围: {start_line}–{end_line} / {total_lines} 行\n"
        f"{'─' * 60}\n{body}{overflow}{footer}"
    )


def _nb_cell_source(cell: dict) -> str:
    """ipynb cell 的 source 统一拼成字符串（nbformat 允许 str 或 str list）。"""
    src = cell.get("source", "")
    return "".join(src) if isinstance(src, list) else str(src)


def _nb_set_source(cell: dict, text: str) -> None:
    """把 source 写回 cell，保持 nbformat 惯例（多行 → 按行 list，行尾带 \\n）。"""
    lines = text.splitlines(keepends=True)
    cell["source"] = lines if len(lines) > 1 else [text]


@tool
@_write_locked
def edit_ipynb(path: str, cell: int = 0, new_source: str = "", cell_type: str = "",
               append_cell: bool = False) -> str:
    """编辑 Jupyter notebook (.ipynb) 单个 cell（stdlib json 实现，无需 nbformat）。

    cell 编号从 1 起，与 read_file 显示的 `### cell N` 编号一致。

    参数:
      - path: notebook 路径（工作区相对路径或绝对路径）
      - cell: 目标 cell 编号（1 起）
      - new_source: 新的 cell 源码（整体替换）
      - cell_type: 可选，改写 cell 类型（"code" / "markdown"）；省略则保持原类型
      - append_cell: True 时忽略 cell 编号，在 notebook 末尾追加一个新 cell
        （cell_type 默认 "code"）

    示例:
      - edit_ipynb("a.ipynb", cell=2, new_source="print(123)")
      - edit_ipynb("a.ipynb", cell=3, new_source="# 说明", cell_type="markdown")
      - edit_ipynb("a.ipynb", append_cell=True, new_source="import os")
    """
    try:
        full = _resolve(path)
    except ValueError as exc:
        return _path_error(exc)
    if not full.exists() or full.suffix.lower() != ".ipynb":
        return f"❌ 不是已存在的 .ipynb 文件: {path}"
    if cell_type and cell_type not in ("code", "markdown"):
        return f"⚠️ cell_type 只支持 code / markdown，收到: {cell_type}"

    try:
        data = json.loads(full.read_text(encoding="utf-8"))
    except Exception as e:
        return f"❌ ipynb 解析失败: {e}"
    cells = data.get("cells")
    if not isinstance(cells, list):
        return "❌ notebook 结构异常（无 cells 数组）"

    if append_cell:
        ctype = cell_type or "code"
        new_cell = {"cell_type": ctype, "metadata": {}, "source": []}
        if ctype == "code":
            new_cell["execution_count"] = None
            new_cell["outputs"] = []
        cells.append(new_cell)
        target = len(cells)
        action = "追加"
    else:
        cell_no = int(cell or 0)
        if cell_no < 1 or cell_no > len(cells):
            return f"❌ cell 编号 {cell_no} 超出范围（共 {len(cells)} 个 cell）"
        target = cell_no
        c = cells[cell_no - 1]
        old = _nb_cell_source(c)
        if cell_type and c.get("cell_type") != cell_type:
            c["cell_type"] = cell_type
            if cell_type == "code" and "outputs" not in c:
                c["outputs"] = []
                c["execution_count"] = None
        _nb_set_source(c, new_source)
        action = "替换"

    full.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = (
        f"✅ 已{action} {path} 的 cell {target}"
        + (f"（类型改为 {cell_type}）" if cell_type and not append_cell else "")
        + f"（{len(new_source)} 字符，现共 {len(cells)} 个 cell）"
    )
    if not append_cell:
        # old 在上面替换前已捕获（写入后再取会拿到新内容，diff 恒为空）
        summary += _generate_diff(full, new_source, old_content_override=old)
    return summary


def _read_structured(full: Path, rel: str) -> str:
    """json / csv：文件小直接读；json 美化打印便于模型定位行号。"""
    raw = full.read_text(encoding="utf-8", errors="replace")
    suffix = full.suffix.lower()
    if suffix == ".json" and len(raw) <= _DOC_MAX_CHARS:
        try:
            raw = json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
        except ValueError:
            pass  # 非法 JSON 按原文展示
    if len(raw) > _DOC_MAX_CHARS:
        lines = raw.splitlines()
        return (
            f"📄 {rel}\n{suffix[1:].upper()}，共 {len(lines)} 行\n{'─' * 60}\n"
            f"⚠️ 超过 {_DOC_MAX_CHARS} 字符已截断；请用 start_line/max_lines 分段读取。\n"
            f"{raw[:_DOC_MAX_CHARS]}"
        )
    return raw


def _model_allows_inline_image() -> bool:
    """当前模型是否支持图片输入（决定 read_file 读图时直传还是降级为文字描述）。

    与 _ensure_no_image_for_non_vision 同源判断（含 400 自适应缓存
    _model_image_unsupported）。任何异常兜底为 False——宁可多调一次视觉描述，
    也不让纯文本模型收到 image_url 而 400。
    """
    try:
        from app_state import get_agent_config
        from agent_helpers import _model_supports_vision
        cfg = get_agent_config()
        if cfg is None:
            return False
        return _model_supports_vision(cfg)
    except Exception:
        return False


def _read_image(full: Path, rel: str, suffix: str) -> "str | list":
    """图片：视觉模型可用时以 image_url 块直接进工具结果；否则降级为视觉模型文字描述。

    返回 content-block 列表时，langchain _format_output 会原样包装进 ToolMessage.content
    （实测验证），ChatOpenAI / ChatAnthropic 都能把 tool 消息里的 image_url 透传给模型。
    """
    size = full.stat().st_size
    mime = _IMAGE_MIME.get(suffix, "image/png")
    data_url = "data:" + mime + ";base64," + base64.b64encode(full.read_bytes()).decode("ascii")
    if _model_allows_inline_image():
        if size <= _IMAGE_INLINE_MAX_BYTES:
            note = f"[图片已附带在工具结果中，可直接查看。文件: {rel}，{_fmt_size(size)}]"
            return [
                {"type": "text", "text": note},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]
        # 大图：复用 vision_router 的压缩（降分辨率/转 JPEG）后仍直传
        try:
            from tools.vision_router import _compress_image_data_url
            data_url = _compress_image_data_url(data_url)
            note = f"[大图已压缩后附带在工具结果中。文件: {rel}，原始 {_fmt_size(size)}]"
            return [
                {"type": "text", "text": note},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]
        except Exception:
            pass  # 压缩不可用（缺 Pillow）→ 落到下面的描述降级
    from tools.vision_router import image_to_text
    desc = image_to_text(data_url)
    return f"📄 {rel}（{_fmt_size(size)}）\n视觉模型描述:\n{desc}"


@tool
def read_file(path: str, start_line: int = 0, max_lines: int = 500, page: int = 0) -> "str | list":
    """读取文件。支持文本/代码按行区段读取，以及 PDF、docx、xlsx、ipynb、图片等多格式。

    参数:
      - path: 文件路径（工作区相对路径或绝对路径）
      - start_line / max_lines: 文本文件按行读取（start_line 从 0 起；max_lines 上限 5000）
      - page: PDF / docx 起始页码（从 0 起，仅这两种格式生效）。PDF 每次最多读 10 页。

    自动按扩展名分派：
      - .pdf        → 抽取文本按页返回；扫描版无文本会提示改用 ocr_image
      - .docx       → 抽取全部段落（每 40 段一"页"，用 page 翻阅）
      - .xlsx       → 抽取各 sheet 单元格
      - .ipynb      → cell + 输出转纯文本（同样支持 start_line/max_lines 按行分段）
      - .json/.csv  → 直接读（json 自动美化便于行号定位）
      - .png/.jpg/.jpeg/.webp/.gif/.bmp → 图片直接附带进工具结果（视觉模型可看）；
        当前模型不支持视觉时自动降级为视觉模型生成的文字描述
      - 其余        → 当作 UTF-8 文本按行读

    一致性：每次都从磁盘真实读取，不缓存，与外部修改（git pull、编辑器等）无缓存不一致。

    示例:
      - read_file("app.py")                 → 读前 500 行
      - read_file("app.py", 200)            → 从第 200 行起读 500 行
      - read_file("report.pdf")             → 读 PDF 前 10 页
      - read_file("report.pdf", page=10)    → 读第 10 页起的 10 页
      - read_file("screenshot.png")         → 图片直接附带，视觉模型可看
    """
    try:
        full = _resolve(path, allow_outside=True)
    except ValueError as exc:
        return _path_error(exc)
    if not full.exists():
        return f"❌ 文件不存在: {path}"
    if not full.is_file():
        return f"❌ 不是文件: {path}"

    rel = _display_path(full)
    suffix = full.suffix.lower()

    # ── 多格式分派 ──
    if suffix == ".pdf":
        return _read_pdf(full, rel, int(page or 0), 10)
    if suffix == ".docx":
        return _read_docx(full, rel, int(page or 0), 10)
    if suffix == ".xlsx":
        return _read_xlsx(full, rel)
    if suffix == ".ipynb":
        return _read_ipynb(full, rel, int(start_line or 0), int(max_lines or 500))
    if suffix in (".json", ".csv"):
        return _read_structured(full, rel)
    if suffix in _IMAGE_MIME:
        return _read_image(full, rel, suffix)
    if suffix in (".doc", ".xls"):
        return (
            f"❌ {rel} 是旧版二进制 Office 格式，无法直接解析。\n"
            f"可用 run_shell 转换后读取，如: libreoffice --headless --convert-to docx \"{full}\""
        )

    # ── 纯文本（默认） ──
    try:
        all_lines = _get_lines_cached(full)
    except UnicodeDecodeError:
        return f"❌ {rel} 不是 UTF-8 文本（疑似二进制文件）。可用 read_bytes 按字节偏移读取。"
    except Exception as e:
        return f"❌ 读取失败: {e}"

    total_lines = len(all_lines)
    start_line = max(0, int(start_line or 0))
    max_lines = max(1, min(int(max_lines or 500), 5000))
    end_line = min(start_line + max_lines, total_lines)

    if start_line >= total_lines:
        return f"❌ 起始行 {start_line} 超出文件总行数 {total_lines}"

    lines = all_lines[start_line:end_line]
    body = "".join(lines).rstrip("\n")

    # ponytail: 截断过长的文件内容，保留头尾；完整原文转存 .agent_overflow/
    # 供模型按行回查中间段（防止截断丢失信息）
    total_chars = sum(len(l) for l in lines)
    overflow = ""
    if len(body) > MAX_FILE_RETURN_CHARS:
        head_chars = FILE_HEAD_CHARS
        tail_chars = FILE_TAIL_CHARS
        spill = save_overflow(body, tag="read")
        overflow = overflow_hint(spill, len(body))
        body = (
            f"⚠️ 文件内容过长（共 {total_chars} 字符），上下文仅保留头尾各 {head_chars} 字符。\n"
            f"关键信息（如错误堆栈末尾、退出码）通常位于结尾部分。\n\n"
            f"--- 开头 {head_chars} 字符 ---\n"
            f"{body[:head_chars]}\n\n"
            f"--- 结尾 {tail_chars} 字符 ---\n"
            f"{body[-tail_chars:]}"
        ) + overflow

    header = (
        f"📄 {rel}\n"
        f"行范围: {start_line}–{end_line} / {total_lines} 行 | "
        f"字符数: {total_chars} | 字节数: {full.stat().st_size}\n"
        f"{'─' * 60}\n"
    )

    footer = ""
    if end_line < total_lines:
        footer = (
            f"\n{'─' * 60}\n"
            f"💡 仍有 {total_lines - end_line} 行未读，"
            f"可调用 read_file(\"{path}\", start_line={end_line}, max_lines={max_lines}) 继续"
        )
    elif start_line > 0:
        footer = f"\n{'─' * 60}\n💡 已读至文件末尾"

    return header + body + footer


@tool
def read_bytes(path: str, offset: int = 0, length: int = 4096) -> str:
    """按字节偏移量随机读取文件内容（mmap 零拷贝）。适合大文件随机访问。

    参数:
      - offset: 起始字节偏移（从 0 开始）
      - length: 读取的字节数（默认 4096，最大 51200）

    示例:
      - read_bytes("data.bin", 1024, 512)  → 从第 1024 字节起读 512 字节
      - read_bytes("log.txt", 0, 10000)    → 读文件开头的 10000 字节
    """
    try:
        full = _resolve(path, allow_outside=True)
    except ValueError as exc:
        return _path_error(exc)
    if not full.exists():
        return f"❌ 文件不存在: {path}"
    if not full.is_file():
        return f"❌ 不是文件: {path}"

    rel = _display_path(full)
    file_size = full.stat().st_size
    offset = max(0, int(offset or 0))
    length = max(1, min(int(length or 4096), 51200))

    if offset >= file_size:
        return f"❌ 偏移量 {offset} 超出文件大小 {file_size}"

    try:
        with open(full, "rb") as f:
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                actual_len = min(length, file_size - offset)
                raw = m[offset:offset + actual_len]
                text = raw.decode("utf-8", errors="replace")
    except Exception as e:
        return f"❌ mmap 读取失败: {e}"

    header = (
        f"📄 {rel}\n"
        f"字节范围: {offset}–{offset + actual_len} / {file_size}\n"
        f"{'─' * 60}\n"
    )
    footer = ""
    if offset + actual_len < file_size:
        footer = (
            f"\n{'─' * 60}\n"
            f"💡 仍有 {file_size - offset - actual_len} 字节未读，"
            f"可调用 read_bytes(\"{path}\", offset={offset + actual_len}) 继续"
        )

    return header + text + footer


# ═══════════════════════════════════════════════════════════════
#  写操作
# ═══════════════════════════════════════════════════════════════

@tool
@_write_locked
def write_file(path: str, content: str, append: bool = False) -> str:
    """写入内容到文件（UTF-8）。path 相对于工作区目录。自动创建父目录。

    参数:
      - append: False（默认）=整体覆写；True=追加到文件末尾（文件不存在则创建）。

    工作区外授权协议：若返回以 `__PERMISSION_NEEDED__:` 开头，说明目标文件位于工作区之外，
    需要用户在界面点击「授权写入」按钮后才可写入，且**并未真正写入**。此时必须立即停止对该文件的写操作，
    在回复中用白话告知用户「该文件在工作区外，请在界面点击『授权写入』按钮」，然后结束本轮、等待用户授权并输入「继续」；
    用户授权后用**完全相同的工具调用**重试即可（此时已放行）。禁止用 run_python / run_shell 或换路径等方式绕过授权写文件，
    也不要对同一文件反复重试（会触发循环保护被强制中断）。
    """
    try:
        full = _resolve(path)
    except ValueError as exc:
        return _path_error(exc)
    full.parent.mkdir(parents=True, exist_ok=True)
    if append:
        old = ""
        if full.exists() and full.is_file():
            try:
                old = full.read_text(encoding="utf-8")
            except Exception:
                pass
        with open(full, "a", encoding="utf-8") as f:
            f.write(content)
        _invalidate_line_cache(str(full))
        diff = _generate_diff(full, old + content, old_content_override=old)
        return f"✅ 已追加到 {path}（{len(content)} 字符）{diff}"

    old_for_diff = None
    if full.exists() and full.is_file():
        try:
            old_for_diff = full.read_text(encoding="utf-8")
        except Exception:
            pass
    full.write_text(content, encoding="utf-8")
    _invalidate_line_cache(str(full))
    size = len(content)
    diff = _generate_diff(full, content, old_content_override=old_for_diff)
    return f"✅ 已写入 {path}（{size} 字符，{full.stat().st_size} 字节）{diff}"


@tool
@_write_locked
def edit_file(path: str, old_string: str = "", new_string: str = "", replace_all: bool = False,
              occurrence: int = 0, start_line: Optional[int] = None, end_line: Optional[int] = None) -> str:
    """编辑文件内容。修改代码/文本时优先使用本工具，不要改用 run_python 执行脚本去改写文件（更慢且不易校验）。

    两种模式二选一：

    【文本模式】（默认）按文本（或正则）查找替换。
      - old_string: 要查找并替换的旧文本。普通文本按字面匹配；以 re: 开头则按正则表达式匹配。
      - new_string: 替换后的新文本。
      - replace_all: True=替换全部匹配；False=只替换一处（默认）。
      - occurrence:  仅当 replace_all=False 时生效。指定替换第几处匹配（1=第一处，2=第二处…）。
                     为 0（默认）时要求 old_string 在文件中唯一：若出现多处会明确报错并提示匹配数量，
                     避免误改到非目标位置。此时可：① 补充上下文让 old_string 唯一；
                     ② 设 replace_all=True 替换全部；③ 设 occurrence=k 指定第 k 处（1–N）。

    【行模式】（传 start_line 时）替换或插入指定行区间，行号从 0 开始。
      - start_line: 起始行号（包含）。传 -1 表示在文件末尾追加新行（插入模式）。
      - end_line:   结束行号（不包含）。传 -1 表示替换到文件末尾；插入模式（start_line=-1）
                    或「在某行前插入」时传 start_line=k、end_line=k，即把新内容插到第 k 行前。
      - old_string 必须为空。

    提示：
      - 让 old_string 足够长且带上唯一上下文（前后各几行），可避免“不唯一”报错。
      - 跨多处的大段重构，可多次调用本工具，每次给出明确且唯一的 old_string。
      - old_string 与文件中空白/缩进/换行必须完全一致；不确定时先用 read_file 核对原文。

    工作区外授权协议：若返回以 `__PERMISSION_NEEDED__:` 开头，说明目标文件位于工作区之外，
    需要用户在界面点击「授权写入」按钮后才可写入，且**并未真正写入**。此时必须立即停止对该文件的写操作，
    在回复中用白话告知用户「该文件在工作区外，请在界面点击『授权写入』按钮」，然后结束本轮、等待用户授权并输入「继续」；
    用户授权后用**完全相同的工具调用**重试即可（此时已放行）。禁止用 run_python / run_shell 或换路径等方式绕过授权写文件，
    也不要对同一文件反复重试（会触发循环保护被强制中断）。
    """
    try:
        full = _resolve(path)
    except ValueError as exc:
        return _path_error(exc)

    # ── 行模式 ──
    if start_line is not None:
        if old_string:
            return "⚠️ 行模式（start_line）下 old_string 必须为空；请二选一：文本模式（只给 old_string/new_string）或行模式（只给 start_line/end_line/new_string）。"
        if not full.exists():
            if end_line is not None and int(end_line) not in (-1, 0):
                return f"❌ 文件不存在: {path}（新建文件请省略 end_line 或传 0）"
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(new_content_checked(new_string), encoding="utf-8")
            _invalidate_line_cache(str(full))
            return f"✅ 已创建文件并写入 {path}（{len(new_string)} 字符）{_generate_diff(full, new_string)}"
        try:
            old_content = full.read_text(encoding="utf-8")
        except Exception as e:
            return f"❌ 读取失败: {e}"

        all_lines = old_content.splitlines(keepends=True)
        total = len(all_lines)
        s = int(start_line)
        e = total if (end_line is None or int(end_line) < 0) else min(int(end_line), total)
        if s < 0:
            # 插入模式：追加到末尾
            s = e = total
        elif s > total:
            return f"❌ 起始行 {s} 超出文件总行数 {total}"
        if e < s:
            return f"❌ 结束行 {e} 小于起始行 {s}"

        new_content = "".join(all_lines[:s]) + new_string + "".join(all_lines[e:])
        if not new_content.endswith("\n"):
            new_content += "\n"
        full.write_text(new_content, encoding="utf-8")
        _invalidate_line_cache(str(full))
        if s == e:
            where = "文件末尾" if s == total else f"第 {s} 行前"
            return f"✅ 已在 {path} {where}插入 {len(new_string)} 字符 {diff_for(full, new_content, old_content)}"
        return f"✅ 已替换 {path} 的第 {s}–{e} 行 {diff_for(full, new_content, old_content)}"

    # ── 文本模式 ──
    if not old_string:
        return "⚠️ 缺少 old_string：文本模式需要 old_string/new_string；按行替换请传 start_line/end_line；新建文件请直接用 write_file。"
    if not full.exists():
        return f"❌ 文件不存在: {path}"

    try:
        old_content = full.read_text(encoding="utf-8")
    except Exception as e:
        return f"❌ 读取失败: {e}"

    is_regex = old_string.startswith("re:")
    raw_pattern = old_string[3:] if is_regex else old_string
    pattern = raw_pattern if is_regex else re.escape(raw_pattern)

    try:
        matches = list(re.finditer(pattern, old_content))
    except re.error as e:
        return f"❌ 正则错误: {e}"

    n = len(matches)
    if n == 0:
        return (
            f"⚠️ 未找到匹配: {raw_pattern[:80]!r}\n"
            f"请检查 old_string 的空白/缩进/换行是否与文件完全一致；或改用 re: 前缀走正则；"
            f"也可先用 read_file 核对原文。"
        )

    if replace_all:
        targets = matches
    elif occurrence == 0:
        if n > 1:
            preview = matches[0].group(0)[:60].replace("\n", "\\n")
            return (
                f"⚠️ old_string 在文件中出现了 {n} 处，不唯一，无法确认要改哪一处。\n"
                f"做法三选一：① 补充更多上下文让 old_string 唯一；② 设 replace_all=True 替换全部；"
                f"③ 设 occurrence=k 指定第 k 处（合法范围 1–{n}）。\n"
                f"首处匹配预览：{preview!r}"
            )
        targets = matches  # 唯一，直接替换
    else:
        if occurrence < 1 or occurrence > n:
            return f"⚠️ occurrence={occurrence} 超出范围，文件中共有 {n} 处匹配（合法范围 1–{n}）。"
        targets = [matches[occurrence - 1]]

    # 逐段拼接，仅替换目标匹配（精确替换指定位置，不改变其他内容/换行）
    # 正则模式下用 m.expand 展开反向引用（\1 等），与旧 re.sub 行为一致；普通模式按字面插入。
    parts: list[str] = []
    last = 0
    for m in targets:
        parts.append(old_content[last:m.start()])
        parts.append(m.expand(new_string) if is_regex else new_string)
        last = m.end()
    parts.append(old_content[last:])
    new_content = "".join(parts)

    if new_content == old_content:
        return f"⚠️ 替换成功但内容未变化（new_string 与匹配文本相同），共 {n} 处匹配未实际改动。"

    full.write_text(new_content, encoding="utf-8")
    _invalidate_line_cache(str(full))

    replaced = len(targets)
    first_start = targets[0].start()
    first_line = old_content.count("\n", 0, first_start) + 1  # 1-based 行号
    line_hint = f"，位于第 {first_line} 行" if replaced == 1 else f"，首处位于第 {first_line} 行"
    diff = _generate_diff(full, new_content, old_content_override=old_content)
    return f"✅ 已替换 {path}（替换了 {replaced} 处{line_hint}）{diff}"


def new_content_checked(content: str) -> str:
    """行模式新建文件时确保内容以换行结尾（与旧 replace_lines 行为一致）。"""
    return content if not content or content.endswith("\n") else content + "\n"


def diff_for(full: Path, new_content: str, old_content: str) -> str:
    """行模式下的 diff 快捷封装。"""
    return _generate_diff(full, new_content, old_content_override=old_content)


# ═══════════════════════════════════════════════════════════════
#  常规文件管理
# ═══════════════════════════════════════════════════════════════

@tool
def list_files(path: str = "") -> str:
    """列出文件和文件夹。path 为空则列工作区根目录；也支持绝对路径。"""
    try:
        target = _resolve(path, allow_outside=True)
    except ValueError as exc:
        return _path_error(exc)
    if not target.exists():
        return f"❌ 目录不存在: {path or '/'}"
    if not target.is_dir():
        return f"❌ 不是目录: {path}"

    items = []
    for f in sorted(target.iterdir()):
        icon = "📁" if f.is_dir() else "📄"
        size = f.stat().st_size if f.is_file() else 0
        if f.is_file():
            items.append(f"{icon} {f.name}  ({_fmt_size(size)})")
        else:
            items.append(f"{icon} {f.name}/")
    return "\n".join(items) if items else "（空目录）"


@tool
@_write_locked
def delete_file(path: str) -> str:
    """删除文件或空目录。path 相对于工作区目录。"""
    try:
        full = _resolve(path)
    except ValueError as exc:
        return _path_error(exc)
    if not full.exists():
        return f"❌ 不存在: {path}"
    if full.is_file():
        full.unlink()
        _invalidate_line_cache(str(full))
        return f"✅ 已删除文件: {path}"
    if full.is_dir():
        try:
            full.rmdir()
            return f"✅ 已删除空目录: {path}"
        except OSError:
            return f"❌ 目录非空，无法删除: {path}"


@tool
def search_files(pattern: str, path: str = "", content: bool = False,
                 glob_mode: bool = False, output_mode: str = "content",
                 context_lines: int = 0, glob: str = "", multiline: bool = False,
                 case_insensitive: bool = True, sort_by_mtime: bool = False,
                 head_limit: int = 0, offset: int = 0) -> str:
    """递归搜索文件名或文件内容。content=True 时等价于 ripgrep/grep 的代码搜索封装。

    参数:
      - pattern: 搜索模式。content=False 时按文件名 glob 匹配（如 *.py, *test*）；
        glob_mode=True 时按文件名 glob 匹配目录（如 **/*.py, *.ipynb），支持
        **/ 通配任意目录层级；content=True 时按正则表达式匹配文件内容
        （非法正则自动降级为字面量搜索）。
      - path: 搜索目录或单文件，默认为当前工作区。
      - content: 是否搜索文件内容而非文件名。
      - glob_mode: 按文件名 glob 匹配（不搜内容）。glob_mode=True 时 pattern 按
        glob 通配符解析（*.py、**/*.ipynb），忽略 content 参数，返回匹配文件
        路径列表。用于快速定位文件位置而不读内容。
      - output_mode: 仅 content=True 时生效。
        "content"（默认）=返回匹配行（可带上下文）；"files"=只返回命中的文件路径列表；
        "count"=返回每个文件的匹配行数统计。
      - context_lines: 每条匹配前后各附带多少行上下文（content 模式）。命中行以 `:` 分隔，
        上下文行以 `-` 分隔（行号后），便于区分真实匹配与上下文。
      - glob: 文件名过滤（content=True 目录搜索时生效），如 "*.py" 或 "*.{ts,tsx}"；
        以 ! 开头表示排除（如 "!*.min.js"）。
      - multiline: 跨行匹配（pattern 中可用 \\n 匹配换行）。需要 ripgrep；仅有 grep 时忽略并提示。
      - case_insensitive: 大小写不敏感（默认 True，对齐历史行为）；精确匹配符号时传 False。
      - sort_by_mtime: 结果按修改时间倒序（最近改动的排最前，对齐 Claude Glob）。
        仅文件名搜索（content=False 或 glob_mode=True）生效。
      - head_limit / offset: 只返回 offset 之后的前 head_limit 条结果（对齐 Claude
        Grep 分页）。0 表示不限。content=True 时作用于「原始匹配行」（分页发生在
        每文件截断之前，可翻页看更多命中）。

    返回: 匹配结果列表，包含文件路径和匹配行信息。
    """
    try:
        target = _resolve(path, allow_outside=True)
    except ValueError as exc:
        return _path_error(exc)

    # ── 单文件搜索 ──
    if target.is_file():
        if not (content and not glob_mode):
            # 文件名搜索：检查文件名是否匹配 pattern
            import fnmatch
            if fnmatch.fnmatch(target.name, pattern):
                size = _fmt_size(target.stat().st_size)
                return f"找到 1 个匹配:\n  {target.name}  {size}"
            return f"未找到匹配 '{pattern}' 的文件"

        # 内容搜索：直接在单文件上 grep
        return _content_search(pattern, [target], display_root=target.parent,
                               output_mode=output_mode, context_lines=context_lines,
                               glob=glob, multiline=multiline, case_insensitive=case_insensitive,
                               head_limit=head_limit, offset=offset)

    # ── 目录搜索 ──
    if not target.is_dir():
        return f"❌ 路径不存在或不是目录: {path or '/'}"

    display_root = target

    if not (content and not glob_mode):
        # ── 文件名搜索（原有行为 / glob_mode=True 强制走文件名 glob） ──
        cleaned_pattern = pattern
        for prefix in ["/", "./", "../"]:
            while cleaned_pattern.startswith(prefix):
                cleaned_pattern = cleaned_pattern[len(prefix):]
        matches = list(target.rglob(cleaned_pattern))
        if sort_by_mtime:
            # 最近改动的排最前（对齐 Claude Glob 的 mtime 排序）
            def _mtime(f: Path) -> float:
                try:
                    return f.stat().st_mtime
                except OSError:
                    return 0.0
            matches.sort(key=_mtime, reverse=True)
        if not matches:
            return f"未找到匹配 '{pattern}' 的文件"

        if offset > 0:
            matches = matches[offset:]
        if head_limit > 0:
            matches = matches[:head_limit]

        shown_total = len(matches)
        lines = []
        for f in matches[:50]:
            resolved = f.resolve(strict=False)
            try:
                rel = resolved.relative_to(display_root)
            except ValueError:
                rel = resolved
            size = _fmt_size(f.stat().st_size) if f.is_file() else ""
            lines.append(f"  {rel}  {size}")

        if shown_total > 50:
            lines.append(f"  ... 还有 {len(matches) - 50} 个匹配")

        return f"找到 {len(matches)} 个匹配:\n" + "\n".join(lines)

    # ── 内容搜索（目录） ──
    return _content_search(pattern, [target], display_root=display_root,
                           output_mode=output_mode, context_lines=context_lines,
                           glob=glob, multiline=multiline, case_insensitive=case_insensitive,
                           head_limit=head_limit, offset=offset)


# ── 内容搜索引擎：ripgrep 优先（快、支持 multiline），回退 GNU/BSD grep ──
# 每文件匹配行数上限（对齐旧行为：避免单文件刷屏）
_CONTENT_MATCHES_PER_FILE = 10
# 返回展示的原始行数上限
_CONTENT_DISPLAY_LINES = 120
# 历史遗留的排除目录（无 .gitignore 时 rg/grep 也会跳过它们）
# .agent_overflow：截断溢出转存目录，不排除的话内容搜索会命中转存副本（自我回声）
_CONTENT_EXCLUDE_DIRS = [".venv", "node_modules", "__pycache__", ".git", ".idea",
                         ".vscode", "dist", "build", ".egg-info", OVERFLOW_DIR_NAME]
# rg 排除 glob：以 **/ 开头才能匹配任意深度（target 为绝对路径时 glob 是相对 cwd 匹配的）
_CONTENT_EXCLUDE_GLOBS = [f"!**/{d}/**" for d in _CONTENT_EXCLUDE_DIRS]


def _rg_glob(glob: str) -> str:
    """把排除型目录 glob 规范为 rg 的任意深度形式：'!dir/**' / '!dir' → '!**/dir/**'。
    文件名排除（'!*.md'）与正排除原样返回。"""
    if not glob.startswith("!") or glob.startswith("!**/"):
        return glob
    body = glob[1:]
    if body.endswith("/**"):
        body = body[:-3]
    if body and "/" not in body and not any(c in body for c in "*?[{"):
        return f"!**/{body}/**"
    return glob


def _find_search_engine() -> tuple[str, str] | None:
    """定位可用的搜索引擎：优先 ripgrep，回退 grep。返回 (引擎名, 可执行文件路径) 或 None。"""
    import shutil
    rg = shutil.which("rg")
    if rg:
        return "rg", rg
    grep = shutil.which("grep")
    if grep:
        return "grep", grep
    return None


def _split_globs(glob: str) -> list[str]:
    """把 glob 参数拆成多个 glob：支持逗号分隔与花括号展开（grep 不认 {a,b}，统一在这里展开）。"""
    import fnmatch as _fnmatch
    out: list[str] = []
    for part in filter(None, (g.strip() for g in glob.split(","))):
        if _fnmatch.fnmatch(part, "*{*}*"):
            inner_start = part.index("{")
            inner_end = part.index("}")
            prefix, inner, suffix = part[:inner_start], part[inner_start + 1:inner_end], part[inner_end + 1:]
            out.extend(f"{prefix}{opt}{suffix}" for opt in inner.split("|") if opt)
        else:
            out.append(part)
    return out


def _build_search_cmd(engine: str, exe: str, pattern: str, targets: list[Path], *,
                      output_mode: str, context_lines: int, glob: str,
                      multiline: bool, case_insensitive: bool, literal: bool) -> list[str]:
    """构造搜索引擎命令行。multiline 仅 rg 支持（grep 下由调用方先行拦截并提示）。"""
    cmd: list[str] = [exe]
    if engine == "rg":
        cmd += ["--hidden", "--no-messages", "-H", "-n"]
        if literal:
            cmd.append("-F")
        if case_insensitive:
            cmd.append("-i")
        if multiline:
            cmd.append("-U")
        for g in _split_globs(glob):
            cmd += ["-g", _rg_glob(g)]
        for g in _CONTENT_EXCLUDE_GLOBS:
            cmd += ["-g", g]
        if output_mode == "files":
            cmd.append("--files-with-matches")
        elif output_mode == "count":
            cmd.append("--count")
        else:
            if context_lines > 0:
                cmd.append(f"-C{context_lines}")
            cmd += ["-m", str(_CONTENT_MATCHES_PER_FILE)]
    else:  # grep
        cmd += ["-rIHn"]
        if literal:
            cmd.append("-F")
        if case_insensitive:
            cmd.append("-i")
        if output_mode == "files":
            cmd.append("-l")
        elif output_mode == "count":
            cmd.append("-cH")
        else:
            if context_lines > 0:
                cmd += ["-C", str(context_lines)]
            cmd += ["-m", str(_CONTENT_MATCHES_PER_FILE)]
        for g in _split_globs(glob):
            if g.startswith("!"):
                body = g[1:]
                if body.endswith("/**") and "/" not in body[:-3]:
                    body = body[:-3]
                # grep 的 --exclude 只匹配文件名基名，目录排除要走 --exclude-dir
                if "/" not in body and not any(c in body for c in "*?[{"):
                    cmd += [f"--exclude-dir={body}"]
                else:
                    cmd += [f"--exclude={body}"]
            else:
                cmd += [f"--include={g}"]
        for d in _CONTENT_EXCLUDE_DIRS:
            cmd += [f"--exclude-dir={d}"]
    cmd.append(pattern)
    cmd.extend(str(t) for t in targets)
    return cmd


# rg/grep 内容行格式：<path>:<行号>:<文本>（匹配）与 <path>-<行号>-<文本>（上下文）
_CONTENT_LINE_RE = re.compile(r"^(.+?)([:\-])(\d+)([:\-])(.*)$")


def _render_content_output(stdout: str, output_mode: str, display_root: Path,
                           pattern: str, head_limit: int = 0, offset: int = 0) -> str:
    """把引擎原始输出规范化为按文件分组的展示文本（rg / grep 输出格式一致）。

    head_limit / offset 对原始匹配行分页（在每文件截断之前），0 表示不限。
    """
    raw = [ln for ln in stdout.splitlines() if ln and ln != "--"]
    if offset > 0 or head_limit > 0:
        raw_page = raw[offset:]
        if head_limit > 0:
            raw_page = raw_page[:head_limit]
    else:
        raw_page = raw
    if not raw_page:
        if raw:
            return (
                f"分页区间 [offset={offset}, head_limit={head_limit}] 内无结果"
                f"（原始共 {len(raw)} 行）。可调小 offset 重试。"
            )
        return f"未找到包含 '{pattern}' 的文件内容"

    rel = lambda p: _display_path(Path(p), display_root)

    if output_mode == "files":
        shown = raw_page[:50]
        out = [f"  {rel(p)}" for p in shown]
        if len(raw_page) > 50:
            out.append(f"  ... 还有 {len(raw_page) - 50} 个文件")
        return f"找到 {len(raw_page)} 个文件包含 '{pattern}':\n" + "\n".join(out)

    if output_mode == "count":
        counts = []
        for line in raw_page[:50]:
            # rg --count / grep -cH 输出统一为 path:count；rg 单文件输出可能只有数字。
            # grep 会列出所有扫过的文件（含 0 匹配），过滤掉 0 行避免噪音。
            if ":" in line:
                p, c = line.rsplit(":", 1)
                if c.strip() == "0":
                    continue
                counts.append(f"  {rel(p)}: {c}")
            else:
                counts.append(f"  {line}")
        if not counts:
            return f"未找到包含 '{pattern}' 的文件内容"
        return f"找到 {len(counts)} 个文件包含 '{pattern}':\n" + "\n".join(counts)

    # content 模式：按文件分组展示（rg / grep 均输出 path:行号:文本 与 path-行号-文本）
    per_file: dict[str, list[str]] = {}
    order: list[str] = []
    for line in raw_page[:_CONTENT_DISPLAY_LINES]:
        m = _CONTENT_LINE_RE.match(line)
        key = rel(Path(m.group(1))) if m else "(无法解析)"
        if key not in per_file:
            per_file[key] = []
            order.append(key)
        if len(per_file[key]) < _CONTENT_MATCHES_PER_FILE:
            per_file[key].append(f"  {line}")

    display = []
    for key in order:
        display.extend(per_file[key])
    page_info = f"，本页 {len(raw_page)} 行" if (offset > 0 or head_limit > 0) else ""
    header = (
        f"找到 {len(order)} 个文件包含 '{pattern}'（原始共 {len(raw)} 行{page_info}，"
        f"每文件最多展示 {_CONTENT_MATCHES_PER_FILE} 行）:\n"
    )
    return header + "\n".join(display)


def _content_search(pattern: str, targets: list[Path], display_root: Path, *,
                    output_mode: str, context_lines: int, glob: str,
                    multiline: bool, case_insensitive: bool,
                    head_limit: int = 0, offset: int = 0) -> str:
    """内容搜索统一入口（单文件与目录共用）。引擎：ripgrep 优先，回退 grep。

    head_limit / offset 在「每文件截断 + 总行数截断」之前分页原始匹配行，
    模型可翻页看全部命中（对齐 Claude Grep 的 head_limit 语义）。
    """
    if not pattern.strip():
        return "❌ 内容搜索需要提供非空关键词"
    if output_mode not in ("content", "files", "count"):
        return f"⚠️ output_mode 只支持 content / files / count，收到: {output_mode}"

    engine_info = _find_search_engine()
    if engine_info is None:
        return "❌ 当前环境缺少 rg / grep，无法执行内容搜索"
    engine, exe = engine_info

    # 非法正则自动降级为字面量搜索（对齐旧行为：关键词兜底）
    literal = False
    try:
        re.compile(pattern)
    except re.error:
        literal = True

    if multiline and engine == "grep":
        cmd = _build_search_cmd(engine, exe, pattern, targets, output_mode=output_mode,
                                context_lines=context_lines, glob=glob,
                                multiline=False, case_insensitive=case_insensitive, literal=literal)
        result = _run_content_search_cmd(cmd, output_mode, display_root, pattern,
                                         head_limit=head_limit, offset=offset)
        return result + "\n⚠️ multiline 需要 ripgrep（当前环境仅有 grep），已按单行模式执行。"

    cmd = _build_search_cmd(engine, exe, pattern, targets, output_mode=output_mode,
                            context_lines=context_lines, glob=glob,
                            multiline=multiline, case_insensitive=case_insensitive, literal=literal)
    return _run_content_search_cmd(cmd, output_mode, display_root, pattern,
                                   head_limit=head_limit, offset=offset)


def _run_content_search_cmd(cmd: list[str], output_mode: str, display_root: Path,
                            pattern: str, head_limit: int = 0, offset: int = 0) -> str:
    import subprocess

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return "❌ 内容搜索超时（30 秒）"
    except Exception as e:
        return f"❌ 内容搜索失败: {e}"

    # rg: 0=有匹配 1=无匹配 2=出错；grep 语义相同。无匹配时 stdout 为空，统一走下方提示。
    return _render_content_output(proc.stdout, output_mode, display_root, pattern,
                                  head_limit=head_limit, offset=offset)


@tool
def get_workspace_path() -> str:
    """返回当前工作区目录的绝对路径"""
    return str(_workspace_ctx.get() or Path.home() / "agent_workspace")


TOOLS = [
    # 读
    read_file,
    read_bytes,
    # 写（单工具哲学：write_file 覆写/追加，edit_file 文本替换/行区间替换/插入）
    write_file,
    edit_file,
    # notebook 编辑（.ipynb 按 cell 改写）
    edit_ipynb,
    # 管理
    list_files,
    delete_file,
    search_files,
    get_workspace_path,
]
