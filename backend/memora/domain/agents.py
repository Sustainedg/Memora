"""Capabilities of the Agent REST and MCP surfaces."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

IndexMode = Literal["indexed", "vector", "hybrid"]
SearchMode = Literal["local", "indexed", "vector", "hybrid"]


@dataclass(frozen=True)
class ActorContext:
    workspace_id: str
    agent_id: str


class AgentAction(StrEnum):
    LIST = "list"
    READ = "read"
    SEARCH = "search"
    GRAPH = "graph"
    EXPORT = "export"
    ATTACHMENT = "attachment"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"


class AgentConflict(Exception):
    pass


class InvalidCredential(Exception):
    pass
