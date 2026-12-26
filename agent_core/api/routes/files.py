"""文件浏览器路由 — 安全浏览项目目录、读取文件内容、Git 变更查看"""
import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request, Body
from fastapi.responses import Response

from services.git import run_git as _git_run, parse_porcelain as _parse_porcelain
from api.deps import get_user_id

logger = logging.getLogger(__name__)

router = APIRouter(tags=["files"])

# 允许浏览的文件类型（白名单）
_BROWSABLE_EXTENSIONS = {
    # 文本/代码
    '.txt', '.md', '.json', '.yaml', '.yml', '.xml', '.toml', '.ini',
    '.cfg', '.conf', '.log', '.env', '.gitignore', '.dockerignore',
    '.html', '.css', '.js', '.ts', '.jsx', '.tsx', '.vue', '.svelte',
    '.py', '.java', '.c', '.cpp', '.h', '.hpp', '.go', '.rs', '.rb',
    '.php', '.sh', '.bash', '.zsh', '.ps1', '.bat', '.cmd', '.sql',
    '.csv', '.tsv', '.svg', '.graphql', '.proto', '.makefile', '.cmake',
    # 配置文件
    '.editorconfig', '.eslintrc', '.prettierrc', 'Dockerfile', 'Makefile',
}
# 最大读取文件大小（2MB）
_MAX_FILE_SIZE = 2 * 1024 * 1024

# 图片预览：扩展名 → MIME（/files/raw 用，浏览器 <img> 可直接渲染的格式）
_IMAGE_MIME = {
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
    '.gif': 'image/gif', '.webp': 'image/webp', '.bmp': 'image/bmp',
    '.svg': 'image/svg+xml',
}


def _resolve_base_path(request: Request) -> Path:
    """从请求中解析用户可访问的根目录（项目目录或工作目录）"""
    from services.workspace import _workspace_for_user
    uid = get_user_id(request)
    # 如果传了 project_id，优先用项目的 directory_path
    return _workspace_for_user(uid)


def _resolve_allowed_root(request: Request, path: Optional[str] = None, project_id: Optional[str] = None, allow_root_access: bool = False) -> Path:
    """
    解析允许访问的根目录。
    - path 为空：返回默认 workspace 或项目目录
    - path 为绝对/相对路径：强制限制在允许的根目录内
    - allow_root_access=True 时：允许浏览整个文件系统（用于创建项目时选择任意服务器目录）。
      此时 path 为空则从第 0 层根目录（/）开始浏览，path 给定则允许其下任意已存在的目录，
      便于向上导航到任意挂载点（/opt、/srv、/data、/Users...）。
    - 返回安全的根路径对象
    """
    uid = get_user_id(request)
    base = _resolve_base_path(request)

    # 如果传了 project_id 且项目有 directory_path，优先用项目目录作为根路径
    if project_id and project_id.strip():
        import session_store as _ss
        project = _ss.get_project(uid, project_id)
        if project and project.get("directory_path"):
            base = Path(project["directory_path"])

    if not base:
        base = Path.home()
    base = base.resolve()

    if allow_root_access:
        # 创建项目时选择目录：allow_root_access 即“允许访问根/全文件系统”
        # 不传 path 时从第 0 层根目录（/）开始，便于向上导航到任意挂载点
        if not path or not path.strip():
            return Path('/').resolve()
        target = Path(path).expanduser().resolve()
        if not target.exists():
            raise HTTPException(status_code=404, detail=f"路径不存在: {path}")
        return target

    if not path or not path.strip():
        return base

    target = Path(path).expanduser().resolve()
    # 安全检查：只允许访问允许根目录内的路径
    try:
        target.relative_to(base)
    except ValueError:
        raise HTTPException(status_code=403, detail="禁止访问项目目录外的路径")

    if not target.exists():
        raise HTTPException(status_code=404, detail=f"路径不存在: {path}")

    return target


def _assert_path_in_scope(request: Request, target: Path, project_id: str = "") -> None:
    """校验 target 在用户 workspace（或项目 directory_path）内，否则 403。

    read/write 共用同一套包含检查（均在 resolve 之后的路径上比对，防符号链接逃逸）。
    ponytail: base 也必须 resolve——macOS 上 /var 是 /private/var 的符号链接，
    base 不解析而 target 解析时，relative_to 会把域内路径误判成域外。
    """
    uid = get_user_id(request)
    base = _resolve_base_path(request)
    if project_id:
        import session_store as _ss
        project = _ss.get_project(uid, project_id)
        if project and project.get("directory_path"):
            base = Path(project["directory_path"])
    if base:
        base = Path(base).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            raise HTTPException(status_code=403, detail="禁止访问项目目录外的路径")


def _is_text_file(file_path: Path) -> bool:
    """判断是否为可预览的文本文件"""
    ext = file_path.suffix.lower()
    if ext in _BROWSABLE_EXTENSIONS:
        return True
    # 无扩展名但较小的文件也尝试以文本打开
    if file_path.is_file() and file_path.stat().st_size < _MAX_FILE_SIZE and ext == '':
        return True
    return False


@router.get("/files/browse")
async def browse_directory(
    request: Request,
    path: str = Query("", description="要浏览的目录路径（相对或绝对）"),
    project_id: str = Query("", description="项目 ID，用于确定根目录"),
    allow_root_access: bool = Query(False, description="是否允许浏览家目录（创建项目时选择目录用）"),
):
    """列出目录结构（树形数据），前端渲染为文件浏览器"""
    root = _resolve_allowed_root(request, path, project_id, allow_root_access)

    if not root.is_dir():
        raise HTTPException(status_code=400, detail="指定路径不是目录")

    entries = []
    try:
        items = root.iterdir()
    except (PermissionError, OSError):
        raise HTTPException(status_code=403, detail=f"无权限访问: {path}")

    # ponytail: 遍历中可能遇到无权限或已失效的条目（如 /proc、/sys、悬空链接 .VolumeIcon.icns），
    # stat/is_dir 会抛 OSError，须逐个跳过，否则整个浏览请求会 500。
    _skip_names = {'.git', '__pycache__', 'node_modules', '.idea', '.vscode',
                   '.next', '.nuxt', 'dist', 'build', '.venv', 'venv',
                   '.DS_Store', 'Thumbs.db'}

    def _safe_is_dir(p: Path) -> bool:
        try:
            return p.is_dir()
        except OSError:
            return False

    for item in sorted(items, key=lambda x: (not _safe_is_dir(x), x.name.lower())):
        if item.name in _skip_names:
            continue
        try:
            stat = item.stat()
        except OSError:
            continue  # 无权限或失效条目跳过，不阻断整个列表
        entry = {
            "name": item.name,
            "type": "directory" if _safe_is_dir(item) else "file",
            "size": stat.st_size,
            "modified": stat.st_mtime,
        }
        if entry["type"] == "file":
            entry["ext"] = item.suffix.lower()
            entry["previewable"] = _is_text_file(item)
        entries.append(entry)

    return {
        "path": str(root),
        "name": root.name,
        "entries": entries,
    }


# 编辑器单次返回的最大字节数（>此值只能分页读，且不允许编辑）
_MAX_EDITABLE_SIZE = 1 * 1024 * 1024  # 1MB
# 分页读取默认每页行数
_DEFAULT_PAGE_LINES = 100


@router.get("/files/read")
async def read_file(
    request: Request,
    path: str = Query(..., description="要读取的文件完整路径"),
    project_id: str = Query("", description="项目 ID"),
    offset: int = Query(0, description="起始行号（从 0 开始）"),
    limit: int = Query(0, description="本次读取的行数；0 表示不限制（兼容旧调用）"),
):
    """读取单个文件的内容（文本文件返回内容，二进制返回错误）。

    ponytail: 大文件分页读——offset 起始行 + limit 限定行数，避免把几 MB 文件
    一次性塞给前端 textarea。前端滚动到接近底部时再请求下一批。
    """
    target = Path(path).expanduser().resolve()

    # 权限：只允许读工作区（或项目 directory_path）内的文件——与 /files/write
    # 同一套包含检查。旧实现是「resolve 后系统目录前缀黑名单」，有两个洞：
    # ① macOS 上 /etc 解析成 /private/etc，绕过黑名单拿到 200 + 全文；
    # ② 黑名单对 /var/www 这类「域内但路径含黑名单前缀」的合法项目误报 403。
    # 包含检查严格更强（拦全部域外路径），黑名单已删。
    _assert_path_in_scope(request, target, project_id)

    if not target.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在: {path}")
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"不是文件: {path}")

    size = target.stat().st_size
    if size > _MAX_FILE_SIZE:
        raise HTTPException(status_code=413,
                            detail=f"文件过大 ({size} 字节)，最大支持 {_MAX_FILE_SIZE // 1024 // 1024}MB")

    if not _is_text_file(target):
        raise HTTPException(status_code=400, detail=f"不支持的文件类型: {target.suffix}")

    # 解码（一次性解码后切片，避免分页时多次 IO/解码）
    try:
        content = target.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        try:
            content = target.read_text(encoding='gbk')
        except UnicodeDecodeError:
            try:
                content = target.read_text(encoding='latin-1')
            except Exception:
                raise HTTPException(status_code=400, detail="无法解码文件内容")

    # 行级分页：拆出所有行（保留尾部空行语义：splitlines 不保留末尾空行，但实际不影响编辑）
    all_lines = content.splitlines(keepends=False)
    total_lines = len(all_lines)
    # ponytail: 末尾 \n 产生的"看起来多一行"在 splitlines 后被吞掉，
    # 但前端 textarea 渲染时若原文件以 \n 结尾会少一个换行——这里补一个统计字段让前端知道。
    trailing_newline = content.endswith('\n')

    if limit and limit > 0:
        start = max(0, offset)
        end = min(total_lines, start + limit)
        # ponytail: offset 超过总行数时 end < start，clamp 到 0
        page_lines = all_lines[start:end] if end > start else []
        has_more = end < total_lines
        page_content = "\n".join(page_lines)
        return {
            "path": str(target),
            "name": target.name,
            "content": page_content,
            "size": size,
            "lines": total_lines,
            "trailing_newline": trailing_newline,
            "offset": start,
            "limit": max(0, end - start),
            "has_more": has_more,
            "next_offset": end if has_more else None,
            "editable": size <= _MAX_EDITABLE_SIZE,
        }

    # 兼容旧调用：limit=0 时一次性返回全文
    return {
        "path": str(target),
        "name": target.name,
        "content": content,
        "size": size,
        "lines": total_lines,
        "trailing_newline": trailing_newline,
        "editable": size <= _MAX_EDITABLE_SIZE,
    }


@router.get("/files/raw")
async def read_file_raw(
    request: Request,
    path: str = Query(..., description="要读取的文件完整路径"),
    project_id: str = Query("", description="项目 ID"),
):
    """以原始字节返回文件（当前仅图片：png/jpg/jpeg/gif/webp/bmp/svg）。

    供工作台文件 tab / 左侧文件树预览图片用——/files/read 只回文本，
    二进制图片会 400。权限与 /files/read 同一套 _assert_path_in_scope。
    ponytail: 白名单只放浏览器 <img> 能直接渲染的格式，不放大文件（2MB 上限同 /files/read）。
    """
    target = Path(path).expanduser().resolve()
    _assert_path_in_scope(request, target, project_id)

    if not target.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在: {path}")
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"不是文件: {path}")

    size = target.stat().st_size
    if size > _MAX_FILE_SIZE:
        raise HTTPException(status_code=413,
                            detail=f"文件过大 ({size} 字节)，最大支持 {_MAX_FILE_SIZE // 1024 // 1024}MB")

    ext = target.suffix.lower()
    mime = _IMAGE_MIME.get(ext)
    if not mime:
        raise HTTPException(status_code=400, detail=f"不支持的文件类型: {target.suffix}")

    from fastapi.responses import FileResponse
    return FileResponse(target, media_type=mime)


@router.post("/files/write")
async def write_file(request: Request, payload: dict = Body(...)):
    """写入文件内容（直接覆盖）。仅允许工作区内、< 1MB 的文本文件。

    ponytail: 这是文件浏览器内联编辑的配套接口——
    - 路径必须在用户 workspace 内（不允许越权写）
    - 文件大小限制 1MB（前端 textarea 写大文件体验差）
    - 仅允许 _BROWSABLE_EXTENSIONS 白名单内的可预览文本类型
    - 不做 diff/备份——按你指定的"直接覆盖"语义
    """
    path = (payload or {}).get("path", "").strip()
    content = (payload or {}).get("content", "")
    if not path:
        raise HTTPException(status_code=400, detail="path 不能为空")

    target = Path(path).expanduser().resolve()

    # 权限：必须在用户 workspace 内（或项目 directory_path 内）——与 /files/read 共用
    project_id = (payload or {}).get("project_id", "").strip()
    _assert_path_in_scope(request, target, project_id)

    if not target.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在: {path}")
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"不是文件: {path}")

    if not _is_text_file(target):
        raise HTTPException(status_code=400, detail=f"不支持的文件类型: {target.suffix}")

    # 大小限制：与 _MAX_EDITABLE_SIZE 对齐
    encoded = content.encode('utf-8')
    if len(encoded) > _MAX_EDITABLE_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"内容过大 ({len(encoded)} 字节)，编辑模式最大支持 {_MAX_EDITABLE_SIZE // 1024 // 1024}MB",
        )

    # 写文件：原子性靠 tmp + rename，避免半写状态
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    try:
        tmp_path.write_text(content, encoding='utf-8')
        tmp_path.replace(target)
    except Exception as e:
        # 清理可能残留的 tmp
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass
        logger.exception("write_file 失败: %s", path)
        raise HTTPException(status_code=500, detail=f"写入失败: {e}")

    return {
        "success": True,
        "path": str(target),
        "size": len(encoded),
        "lines": content.count('\n') + (1 if content and not content.endswith('\n') else 0),
    }


@router.get("/files/changes")
async def get_changed_files(
    request: Request,
    project_id: str = Query("", description="项目 ID"),
):
    """
    获取当前工作区相对于最近一次提交的变更文件列表。
    返回每个文件的变更状态（M/A/D/R/U 等）和路径。
    """
    from services.workspace import _workspace_for_user
    uid = get_user_id(request)
    base = _workspace_for_user(uid)

    # 如果传了 project_id 且项目有 directory_path，优先用项目目录
    if project_id and project_id.strip():
        import session_store as _ss
        project = _ss.get_project(uid, project_id)
        if project and project.get("directory_path"):
            base = Path(project["directory_path"])

    if not base or not base.is_dir():
        raise HTTPException(status_code=400, detail="无法确定项目根目录")

    # 确认是 Git 仓库。默认工作区（未指定项目时）常常不是 git 仓库，
    # 这里友好降级为空变更列表（角标预加载/变更面板都会调本接口，不该因非 git 报 400）。
    _, err, _ = _git_rc(str(base), "rev-parse", "--is-inside-work-tree")
    if err:
        return {"repo_root": str(base), "total_changes": 0, "changes": []}

    stdout, _, _ = _git_rc(str(base), "status", "--porcelain=v1")
    changes = _parse_porcelain(stdout)

    # 排序：已跟踪的在前，未跟踪在后；同组按路径排序
    def sort_key(c):
        is_untracked = c["status"] == "untracked"
        return (is_untracked, c["path"].lower())

    changes.sort(key=sort_key)

    return {
        "repo_root": str(base),
        "total_changes": len(changes),
        "changes": changes,
    }


@router.post("/files/stash")
async def stash_changes(request: Request, payload: dict = Body(...)):
    """将当前所有未提交的改动 stash（git stash push -u）。"""
    project_id = (payload or {}).get("project_id", "")
    base = _resolve_repo_root(request, project_id)
    # -u 同时暂存未跟踪文件
    stdout, err, code = _git_rc(str(base), "stash", "push", "-u", "-m", "wip: auto stash from agent", timeout=30)
    if code != 0:
        return {"success": False, "output": err or stdout or "git stash 失败"}
    # 空改动时 git stash 仍返回 0，但 stderr 提示 No local changes to save
    if "No local changes" in (err or ""):
        return {"success": True, "output": "没有可暂存的改动（工作区已干净）"}
    return {"success": True, "output": stdout or "已暂存（stash）当前改动"}


@router.get("/files/stash-list")
async def get_stash_list(request: Request, project_id: str = Query("", description="项目 ID")):
    """获取当前仓库的 stash 列表（git stash list）。"""
    base = _resolve_repo_root(request, project_id)
    # %gd 输出 stash@{N}（而非 %h 短哈希），保证与 /files/stash-pop 的 ref 校验一致
    stdout, _, _ = _git_rc(str(base), "stash", "list", "--pretty=format:%gd|%s|%cr")
    entries = []
    for line in (stdout or "").splitlines():
        if not line.strip():
            continue
        parts = line.split("|", 2)
        if len(parts) >= 2:
            msg = parts[1].strip()
            # git 会加 "On <branch>: " 前缀，去掉以保持显示干净
            if msg.startswith("On "):
                msg = msg.split(": ", 1)[-1] if ": " in msg else msg
            entries.append({
                "ref": parts[0].strip(),
                "message": msg,
                "relative_time": parts[2].strip() if len(parts) > 2 else "",
            })
    return {"repo_root": str(base), "stashes": entries}


@router.post("/files/stash-pop")
async def stash_pop(request: Request, payload: dict = Body(...)):
    """将指定 stash 恢复到工作区（git stash pop）。"""
    ref = (payload or {}).get("ref", "").strip()
    project_id = (payload or {}).get("project_id", "").strip()
    if not ref:
        raise HTTPException(status_code=400, detail="ref 不能为空")
    if not ref.startswith("stash@") or not ref.endswith("}"):
        raise HTTPException(status_code=400, detail="ref 格式错误，应为 stash@{N}")
    base = _resolve_repo_root(request, project_id)
    _, err, code = _git_rc(str(base), "stash", "pop", ref, timeout=30)
    if code != 0:
        return {"success": False, "output": err or "git stash pop 失败"}
    return {"success": True, "output": "已恢复到工作区"}


@router.get("/files/unpushed-count")
async def get_unpushed_count(
    request: Request,
    project_id: str = Query("", description="项目 ID"),
):
    """
    获取当前 Git 仓库未推送的提交数量。
    返回 {"unpushed_count": N}，N=0 表示没有未推送提交。
    """
    from services.workspace import _workspace_for_user
    uid = get_user_id(request)
    base = _workspace_for_user(uid)

    if project_id and project_id.strip():
        import session_store as _ss
        project = _ss.get_project(uid, project_id)
        if project and project.get("directory_path"):
            base = Path(project["directory_path"])

    if not base or not base.is_dir():
        raise HTTPException(status_code=400, detail="无法确定项目根目录")

    _, err, _ = _git_rc(str(base), "rev-parse", "--is-inside-work-tree")
    if err:
        raise HTTPException(status_code=400, detail="当前目录不是 Git 仓库")

    # 获取当前分支名
    branch, _, _ = _git_rc(str(base), "rev-parse", "--abbrev-ref", "HEAD")
    if not branch:
        return {"unpushed_count": 0}

    # 检查是否有 upstream
    upstream, _, _ = _git_rc(str(base), "rev-parse", "--abbrev-ref", "@{upstream}")
    if not upstream:
        # 没有 upstream，视为有未推送提交（需要先 push -u）
        return {"unpushed_count": -1}

    # 比较本地与远程的提交数
    count_out, _, _ = _git_rc(str(base), "rev-list", "--count", "HEAD", "--not", upstream)
    try:
        count = int(count_out.strip()) if count_out.strip() else 0
    except ValueError:
        count = 0

    return {"unpushed_count": count}


def _parse_status(status_out: str) -> str | None:
    """从 `git status --porcelain` 的输出推断单个文件的有效状态。

    返回 'added' | 'deleted' | 'renamed' | 'copied' | 'unmerged' | 'modified' | None
    未跟踪（??）也视为 added —— 整份内容对仓库而言都是新增。
    """
    for line in (status_out or "").splitlines():
        if len(line) < 4:
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        xy = parts[0].ljust(2)
        x, y = xy[0].strip(), xy[1].strip()
        if x == "A" or y == "A" or "?" in xy:
            return "added"
        if x == "D" or y == "D":
            return "deleted"
        if x == "R" or y == "R":
            return "renamed"
        if x == "C" or y == "C":
            return "copied"
        if x == "U" or y == "U":
            return "unmerged"
        if x or y:
            return "modified"
    return None


@router.get("/files/commits")
async def git_commits(
    request: Request,
    project_id: str = Query("", description="项目 ID"),
    limit: int = Query(30, description="返回提交条数上限"),
):
    """获取当前 Git 仓库近期的提交清单（倒序），每项含提交人/短哈希/提交信息/相对时间。
    ponytail: 仅按本地 upstream 判定 pushed，不做 fetch，远程实际状态可能滞后（升级路径：先 git fetch 再比较）。
    返回额外字段：
    - unpushed_count: 本地领先 upstream 的提交数；无 upstream 时为 -1
    - behind_count: 本地落后 upstream 的提交数；无 upstream 时为 0
    """
    base = _resolve_repo_root(request, project_id)
    limit = max(1, min(limit or 30, 100))
    fmt = r"%h|%an|%ae|%ar|%s"
    stdout, err, code = _git_rc(str(base), "log", f"-{limit}", f"--pretty=format:{fmt}")
    if code != 0:
        raise HTTPException(status_code=400, detail=err or "获取提交清单失败（可能仓库无提交）")

    # 未推送 / 落后统计：依赖本地 upstream 信息，无需网络请求
    unpushed_count, behind_count = 0, 0
    upstream, _, _ = _git_rc(str(base), "rev-parse", "--abbrev-ref", "@{upstream}")
    if not upstream:
        unpushed_count = -1  # 无 upstream，无法判定，视为未推送
    else:
        a, _, _ = _git_rc(str(base), "rev-list", "--count", "HEAD", "--not", upstream)
        b, _, _ = _git_rc(str(base), "rev-list", "--count", upstream, "--not", "HEAD")
        try:
            unpushed_count = int(a.strip()) if a.strip() else 0
        except ValueError:
            unpushed_count = 0
        try:
            behind_count = int(b.strip()) if b.strip() else 0
        except ValueError:
            behind_count = 0

    commits = []
    for idx, line in enumerate((stdout or "").splitlines()):
        if not line.strip():
            continue
        parts = line.split("|", 4)
        if len(parts) < 5:
            continue
        short_hash, author, email, rel_time, subject = [p.strip() for p in parts]
        # 前 unpushed_count 条（log 倒序）即本地领先的部分
        is_pushed = unpushed_count >= 0 and idx >= unpushed_count
        commits.append({
            "hash": short_hash,
            "full_hash": "",
            "author": author,
            "email": email,
            "time_relative": rel_time,
            "subject": subject,
            "pushed": is_pushed,
        })
    return {"repo_root": str(base), "commits": commits, "unpushed_count": unpushed_count, "behind_count": behind_count}


@router.get("/files/commit-diff")
async def get_commit_diff(
    request: Request,
    commit: str = Query(..., description="提交短哈希或完整哈希"),
    file_path: str = Query("", description="限定查看的单个文件路径（可选）；为空返回该提交的全部 diff"),
    project_id: str = Query("", description="项目 ID"),
):
    """获取指定提交的 diff。传 file_path 时只看该文件的 diff；否则返回该提交全部变更的 diff。"""
    base = _resolve_repo_root(request, project_id)
    # 校验提交存在
    _, err, code = _git_rc(str(base), "rev-parse", "--verify", f"{commit}^{{commit}}")
    if code != 0:
        raise HTTPException(status_code=400, detail=f"提交 {commit} 不存在")
    args = ["show", "--format=fuller", "--no-ext-diff", commit]
    if file_path and file_path.strip():
        args.append("--")
        args.append(file_path.strip())
    stdout, err, code = _git_rc(str(base), *args)
    if code != 0:
        raise HTTPException(status_code=400, detail=err or "获取提交 diff 失败")

    # 统计增删行
    stats = {"additions": 0, "deletions": 0}
    for line in (stdout or "").splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            stats["additions"] += 1
        elif line.startswith("-") and not line.startswith("---"):
            stats["deletions"] += 1

    return {
        "commit": commit,
        "file_path": file_path,
        "diff_text": stdout,
        "stats": stats,
        "line_count": len((stdout or "").splitlines()),
    }


@router.get("/files/commit-files")
async def get_commit_files(
    request: Request,
    commit: str = Query(..., description="提交短哈希或完整哈希"),
    project_id: str = Query("", description="项目 ID"),
):
    """获取指定提交变更的文件清单（含变更状态），供点击提交后展示。"""
    base = _resolve_repo_root(request, project_id)
    _, err, code = _git_rc(str(base), "rev-parse", "--verify", f"{commit}^{{commit}}")
    if code != 0:
        raise HTTPException(status_code=400, detail=f"提交 {commit} 不存在")
    # --name-status: 逐文件输出状态+路径（新增/删除/修改/重命名），排除空行和目录项
    stdout, err, code = _git_rc(str(base), "diff-tree", "-r", "--no-commit-id", "--name-status", commit)
    if code != 0:
        raise HTTPException(status_code=400, detail=err or "获取提交文件清单失败")

    files = []
    for line in (stdout or "").splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0][0] if parts else "M"
        path = parts[-1].strip() if parts else ""
        if not path:
            continue
        files.append({"path": path, "status": status})
    return {"commit": commit, "files": files}


@router.get("/files/diff")
async def get_file_diff(
    request: Request,
    file_path: str = Query(..., description="要查看 diff 的文件相对或绝对路径"),
    staged: bool = Query(False, description="是否查看暂存区的 diff"),
    project_id: str = Query("", description="项目 ID"),
):
    """
    获取单个文件的 diff 内容。
    返回格式化的 diff 文本，前端可高亮展示。
    对「新增 / 未跟踪」文件（git diff 无输出）自动合成全量 diff，按「新增」展示。
    """
    from services.workspace import _workspace_for_user
    uid = get_user_id(request)
    base = _workspace_for_user(uid)

    if project_id and project_id.strip():
        import session_store as _ss
        project = _ss.get_project(uid, project_id)
        if project and project.get("directory_path"):
            base = Path(project["directory_path"])

    if not base or not base.is_dir():
        raise HTTPException(status_code=400, detail="无法确定项目根目录")

    _, err, _ = _git_rc(str(base), "rev-parse", "--is-inside-work-tree")
    if err:
        raise HTTPException(status_code=400, detail="当前目录不是 Git 仓库")

    # 1) 先确定该文件的 git 状态（未跟踪也视为新增）
    status_out, _, _ = _git_rc(str(base), "status", "--porcelain=v1", "--", file_path)
    effective_status = _parse_status(status_out)

    # 2) 取 diff：未暂存优先，空则回退暂存区
    stdout, stderr, _ = _git_rc(str(base), "diff", "--", file_path)
    used_staged = False
    if not stdout:
        cached, _, _ = _git_rc(str(base), "diff", "--cached", "--", file_path)
        if cached:
            stdout = cached
            used_staged = True

    # 3) 新增 / 未跟踪文件：git diff 无输出 → 整文件视为新增，合成全量 diff
    if not stdout and effective_status == "added":
        target = Path(base) / file_path
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在或已被删除")
        try:
            raw = target.read_text(encoding="utf-8", errors="replace")
        except Exception:
            raise HTTPException(status_code=400, detail="无法读取文件内容")
        content_lines = raw.split("\n")
        if content_lines and content_lines[-1] == "":
            content_lines = content_lines[:-1]  # 去掉末尾换行产生的空行
        n = len(content_lines)
        synth = "@@ -0,0 +1,%d @@\n" % n
        for ln in content_lines:
            synth += "+" + ln + "\n"
        stdout = synth

    if not stdout and not stderr:
        if effective_status == "deleted":
            raise HTTPException(status_code=404, detail="文件已删除，无内容可显示")
        raise HTTPException(status_code=404, detail="该文件无变更（或文件不在仓库中）")

    lines = stdout.splitlines()
    # 解析统计信息
    stats = {"additions": 0, "deletions": 0}
    for line in lines:
        if line.startswith("+") and not line.startswith("+++"):
            stats["additions"] += 1
        elif line.startswith("-") and not line.startswith("---"):
            stats["deletions"] += 1

    return {
        "file_path": file_path,
        "staged": used_staged,
        "diff_text": stdout,
        "stats": stats,
        "line_count": len(lines),
        "effective_status": effective_status or "modified",
        "is_new": effective_status == "added",
    }


@router.post("/files/track")
async def track_file(request: Request, payload: dict = Body(...)):
    """将未跟踪的文件加入 git 跟踪（git add -- <file_path>）。"""
    project_id = (payload or {}).get("project_id", "")
    file_path = (payload or {}).get("file_path", "")
    if not file_path:
        raise HTTPException(status_code=400, detail="file_path 不能为空")
    base = _resolve_repo_root(request, project_id)
    target = (base / file_path).resolve()
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在: {file_path}")
    _, err, code = _git_rc(str(base), "add", "--", str(target))
    if code != 0:
        return {"success": False, "output": err or "git add 失败"}
    return {"success": True, "output": f"已跟踪: {file_path}"}


@router.post("/files/untrack")
async def untrack_file(request: Request, payload: dict = Body(...)):
    """将已跟踪的文件从 git 索引移除（git rm --cached），保留工作区文件。"""
    project_id = (payload or {}).get("project_id", "")
    file_path = (payload or {}).get("file_path", "")
    if not file_path:
        raise HTTPException(status_code=400, detail="file_path 不能为空")
    base = _resolve_repo_root(request, project_id)
    target = (base / file_path).resolve()
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在: {file_path}")
    _, err, code = _git_rc(str(base), "rm", "--cached", "--", str(target))
    if code != 0:
        return {"success": False, "output": err or "git rm --cached 失败"}
    return {"success": True, "output": f"已取消跟踪: {file_path}"}


def _resolve_repo_root(request: Request, project_id: str) -> Path:
    """解析 project_id 对应的 git 仓库根目录（与 /files/changes 同源逻辑）。"""
    try:
        from services.workspace import _workspace_for_user
    except ImportError:
        from agent_core.services.workspace import _workspace_for_user
    uid = get_user_id(request)
    base = _workspace_for_user(uid)
    if project_id and project_id.strip():
        import session_store as _ss
        project = _ss.get_project(uid, project_id)
        if project and project.get("directory_path"):
            base = Path(project["directory_path"])
    if not base or not base.is_dir():
        raise HTTPException(status_code=400, detail="无法确定项目根目录")
    _, err, _ = _git_rc(str(base), "rev-parse", "--is-inside-work-tree")
    if err:
        raise HTTPException(status_code=400, detail="当前目录不是 Git 仓库")
    return base


def _commit_config_for_user(user_id: str):
    """加载当前用户的生效配置（全局 AgentConfig + 用户级 provider/model 覆盖）。"""
    try:
        from config import AgentConfig
    except ImportError:
        from agent_core.config import AgentConfig
    cfg = AgentConfig.load()
    if not user_id:
        return cfg
    try:
        try:
            from user_config import get_user_effective_config
        except ImportError:
            from agent_core.user_config import get_user_effective_config
        effective = get_user_effective_config(user_id)
    except Exception:
        return cfg
    if not isinstance(effective, dict):
        return cfg
    providers = effective.get("providers")
    if isinstance(providers, dict) and providers:
        cfg.providers = providers
    active_provider = effective.get("active_provider")
    if active_provider and isinstance((cfg.providers or {}).get(active_provider), dict):
        cfg.active_provider = active_provider
    return cfg


def _llm_commit_message(diff_text: str, stat_text: str, untracked: list,
                        provider: str = "", model: str = "",
                        reasoning_effort: str = "", user_id: str = "") -> Optional[str]:
    """用 LLM 基于 diff 生成提交信息；失败返回 None（调用方降级为规则生成）。"""
    try:
        from langchain_core.messages import HumanMessage
        try:
            from agent_init import build_llm
        except ImportError:
            from agent_core.agent_init import build_llm
        cfg = _commit_config_for_user(user_id)
        providers = cfg.providers or {}
        if provider and not isinstance(providers.get(provider), dict):
            provider = ""
        llm = build_llm(cfg, model, provider, reasoning_effort, timeout=30)
        diff_clip = (diff_text or "")[:8000]
        untracked_str = "\n".join("- " + u for u in (untracked or [])) or "（无）"
        prompt = (
            "你是一个资深的 Git 提交信息生成器。根据下面的代码改动，生成一条简洁、准确的中文提交信息，"
            "遵循 Conventional Commits 风格（如 feat/fix/refactor/docs/chore 等 + 简短描述，必要时可补一行正文）。"
            "只输出提交信息本身，不要解释、不要使用引号或代码块包裹。\n\n"
            "变更统计:\n" + (stat_text or "（无）") + "\n\n"
            "未跟踪的新文件:\n" + untracked_str + "\n\n"
            "diff (节选):\n" + diff_clip
        )
        resp = llm.invoke([HumanMessage(content=prompt)])
        content = getattr(resp, "content", "") or ""
        if isinstance(content, list):
            content = "".join(
                (part.get("text") or "") if isinstance(part, dict) else str(part or "")
                for part in content
            )
        msg = (content or "").strip().strip('"').strip("'").strip("`").strip()
        return msg or None
    except Exception as e:
        logger.warning(
            "[generate-commit-message] LLM 生成失败（provider=%s, model=%s），降级规则生成: %s",
            provider or "(默认)", model or "(默认)", e,
        )
        return None


def _rule_commit_message(stat_text: str, untracked: list) -> str:
    """规则降级：基于变更统计生成朴素提交信息。"""
    changed = [l for l in (stat_text or "").splitlines() if "|" in l]
    total = len(changed) + len(untracked or [])
    if total == 0:
        return "chore: 更新代码"
    return f"chore: 更新 {total} 个文件"


def _git_rc(repo: str, *args: str, timeout: int = 15) -> tuple[str, str, int]:
    """执行 git 命令并返回 (stdout, stderr, returncode)，用 returncode 判成功（不被 stderr 回显误导）。

    薄适配层：复用 services/git.run_git 共享实现，仅把底层异常转为 HTTP 错误。
    """
    try:
        return _git_run(repo, *args, timeout=timeout)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except TimeoutError as e:
        raise HTTPException(status_code=504, detail=str(e))


def _commit_at(repo: str, message: str) -> tuple[bool, str]:
    """git add -A + git commit，返回 (是否成功, 输出文本)。"""
    _, add_err, add_code = _git_rc(repo, "add", "-A")
    if add_code != 0 and add_err:
        return False, add_err
    commit_out, commit_err, commit_code = _git_rc(repo, "commit", "-m", message)
    if commit_code != 0:
        return False, (commit_err or "提交失败（可能无改动可提交）")
    return True, commit_out or "已提交"


def _push_at(repo: str) -> tuple[bool, str]:
    """git push（origin 当前分支）；若无 upstream 自动 -u origin <当前分支>。返回 (是否成功, 输出)。"""
    # 检查当前分支是否已配置 upstream
    up_out, _, up_code = _git_rc(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if up_code != 0 or not up_out.strip():
        # 无 upstream → 自动设置 -u origin <branch>
        branch_out, _, _ = _git_rc(repo, "rev-parse", "--abbrev-ref", "HEAD")
        branch = branch_out.strip() or "main"
        rem_out, _, _ = _git_rc(repo, "remote", "get-url", "origin")
        if not rem_out.strip():
            return False, "未配置 origin 远程仓库，无法推送（请先 git remote add origin <url> 或手动推送）"
        _, push_err, push_code = _git_rc(repo, "push", "-u", "origin", branch, timeout=60)
        if push_code != 0:
            return False, (push_err or "推送失败")
        return True, f"已推送至 origin/{branch}"
    # 已配置 upstream → 直接推送
    _, push_err, push_code = _git_rc(repo, "push", timeout=60)
    if push_code != 0:
        return False, (push_err or "推送失败")
    return True, "已推送"


@router.post("/files/generate-commit-message")
async def generate_commit_message(request: Request, payload: dict = Body(...)):
    """基于当前未提交的改动，生成一条提交信息（LLM 优先，失败降级规则）。"""
    project_id = (payload or {}).get("project_id", "")
    base = _resolve_repo_root(request, project_id)

    stat_out, _, _ = _git_rc(str(base), "diff", "HEAD", "--stat")
    diff_out, _, _ = _git_rc(str(base), "diff", "HEAD")
    status_out, _, _ = _git_rc(str(base), "status", "--porcelain=v1")
    untracked = []
    for line in (status_out or "").splitlines():
        if len(line) >= 2 and line[0] == "?" and line[1] == "?":
            parts = line.split(None, 1)
            if len(parts) >= 2:
                untracked.append(parts[1])

    payload = payload or {}
    provider = str(payload.get("provider") or "").strip()
    model = str(payload.get("model") or "").strip()
    message = _llm_commit_message(
        diff_out, stat_out, untracked,
        provider=provider,
        model=model,
        reasoning_effort=str(payload.get("reasoning_effort") or "").strip(),
        user_id=get_user_id(request),
    )
    fallback = not message
    if not message:
        message = _rule_commit_message(stat_out, untracked)
    logger.info(
        "[generate-commit-message] uid=%s provider=%s model=%s fallback=%s",
        get_user_id(request) or "(匿名)", provider or "(默认)", model or "(默认)", fallback,
    )
    return {"message": message, "fallback": fallback}


@router.post("/files/commit")
async def commit_changes(request: Request, payload: dict = Body(...)):
    """暂存所有改动并提交（不推送）。"""
    project_id = (payload or {}).get("project_id", "")
    message = (payload or {}).get("message", "")
    if not (message or "").strip():
        raise HTTPException(status_code=400, detail="提交信息不能为空")
    base = _resolve_repo_root(request, project_id)
    ok, output = _commit_at(str(base), message.strip())
    return {"success": ok, "output": output}


@router.post("/files/commit-and-push")
async def commit_and_push(request: Request, payload: dict = Body(...)):
    """暂存、提交并推送到远程。"""
    project_id = (payload or {}).get("project_id", "")
    message = (payload or {}).get("message", "")
    if not (message or "").strip():
        raise HTTPException(status_code=400, detail="提交信息不能为空")
    base = _resolve_repo_root(request, project_id)
    ok, output = _commit_at(str(base), message.strip())
    if not ok:
        return {"success": False, "output": "提交失败：\n" + output}
    pushed, pout = _push_at(str(base))
    return {"success": pushed, "output": output + "\n\n" + (pout or "")}


@router.post("/files/push")
async def push_commits(request: Request, payload: dict = Body(...)):
    """推送当前分支到远程（不提交，只 push）。"""
    project_id = (payload or {}).get("project_id", "")
    base = _resolve_repo_root(request, project_id)
    pushed, output = _push_at(str(base))
    return {"success": pushed, "output": output}


@router.post("/files/pull")
async def pull_commits(request: Request, payload: dict = Body(...)):
    """拉取远程变更到当前分支（git pull）。"""
    project_id = (payload or {}).get("project_id", "")
    base = _resolve_repo_root(request, project_id)
    # 先确认是 git 仓库
    _, err, code = _git_rc(str(base), "rev-parse", "--is-inside-work-tree")
    if code != 0:
        return {"success": False, "output": err or "当前目录不是 Git 仓库"}
    # 获取当前分支
    branch, _, branch_code = _git_rc(str(base), "rev-parse", "--abbrev-ref", "HEAD")
    if branch_code != 0 or not branch.strip():
        return {"success": False, "output": "无法获取当前分支"}
    # 检查是否有 upstream
    upstream, _, up_code = _git_rc(str(base), "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if up_code != 0 or not upstream.strip():
        rem_out, _, rem_code = _git_rc(str(base), "remote", "get-url", "origin")
        if rem_code != 0 or not rem_out.strip():
            return {"success": False, "output": "未配置 origin 远程仓库，无法 pull（请先 git remote add origin <url>）"}
        # 无 upstream 时自动设置 upstream 后 pull
        pull_out, pull_err, pull_code = _git_rc(str(base), "pull", "-u", "origin", branch.strip(), timeout=60)
    else:
        pull_out, pull_err, pull_code = _git_rc(str(base), "pull", timeout=60)
    if pull_code != 0:
        return {"success": False, "output": pull_err or pull_out or "拉取失败"}
    return {"success": True, "output": pull_out or pull_err or "已拉取最新代码"}
