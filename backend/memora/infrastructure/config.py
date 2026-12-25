"""Transitional compatibility shell for Basic Memory configuration access."""

from memora.infrastructure.engines.basic_memory.config_store import (
    ISOLATED_PROJECTS_KEY,
    MANAGED_ENTRY_FIELDS,
    PLACEHOLDER_PROJECT_NAME,
    BasicMemoryConfigStore,
    config_store,
)

WorkspaceConfigStore = BasicMemoryConfigStore
workspace_configs = config_store

__all__ = [
    "ISOLATED_PROJECTS_KEY",
    "MANAGED_ENTRY_FIELDS",
    "PLACEHOLDER_PROJECT_NAME",
    "BasicMemoryConfigStore",
    "WorkspaceConfigStore",
    "workspace_configs",
]
