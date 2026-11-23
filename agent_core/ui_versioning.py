"""给 index.html 的 <script src> 追加内容哈希版本号。

静态 JS 是无版本号的固定路径，长驻标签页跨多次代码改动不会重新拉取，
用户会一直跑旧逻辑。文件名（含查询串）一变浏览器必然重新请求，根治缓存困惑。
"""
import hashlib
import re
from pathlib import Path


def versioned_html(html: str, base: Path) -> str:
    """对 html 里每个 src="/static/..." 的 <script> 追加 ?v=<内容哈希前8位>。

    ponytail: StaticFiles 挂载前缀是 /static，但 directory=UI_DIR —— URL 的 /static
    是虚拟前缀，真实文件在 UI_DIR 下（/static/a → UI_DIR/a）。故去掉 /static 前缀
    定位磁盘文件。内容没变则哈希不变、URL 稳定，不破坏无版本缓存；?v 不影响
    StaticFiles（按路径前缀 /static/ 匹配，忽略 query）。
    """
    cache = {}

    def _ver(match):
        src = match.group(1)          # /static/js/features/workspace.js
        rel = src.lstrip("/").removeprefix("static/")
        if src not in cache:
            f = base / rel
            try:
                cache[src] = hashlib.sha256(f.read_bytes()).hexdigest()[:8]
            except OSError:
                cache[src] = "missing"
        return f'src="{src}?v={cache[src]}"'

    return re.sub(r'src="(/static/[^"]+)"', _ver, html)
