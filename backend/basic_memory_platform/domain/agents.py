"""Capabilities of the phase-two Agent REST surface."""

from dataclasses import dataclass
from enum import StrEnum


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
