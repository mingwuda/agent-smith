"""验证 /files/changes 对非 git 工作区友好降级为空列表（不再报 400）。"""
import asyncio
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1] / "agent_core"
sys.path.insert(0, str(ROOT))

from api.routes.files import get_changed_files


def test_non_git_workspace_returns_empty_changes():
    req = MagicMock()
    req.state = MagicMock()
    req.state.user_id = "default"
    with tempfile.TemporaryDirectory() as d:
        # 该目录没有 .git，也不是任何 git 仓库的子目录
        with patch("services.workspace._workspace_for_user", return_value=Path(d)):
            resp = asyncio.run(get_changed_files(req, project_id=""))
    assert resp == {"repo_root": str(Path(d)), "total_changes": 0, "changes": []}
