"""Filesystem location rules for workspace-owned Projects."""

from pathlib import Path


def project_directory(home: Path, project_id: str) -> Path:
    """Return a generated project path constrained to its owning workspace."""
    workspace_root = home.resolve()
    managed_root = home / "projects"
    if managed_root.is_symlink():
        raise ValueError("项目存储目录不能是符号链接")
    root = managed_root.resolve()
    if not root.is_relative_to(workspace_root):
        raise ValueError("项目存储目录必须位于所属工作区内")
    candidate = (root / project_id).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("项目路径无效")
    return candidate
