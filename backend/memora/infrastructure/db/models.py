"""SQLAlchemy models for platform metadata, separate from Basic Memory's DB."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base metadata for the platform database."""


class User(Base):
    __tablename__ = "user_account"

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    workspace: Mapped["Workspace"] = relationship(back_populates="owner", uselist=False)


class AccountProfile(Base):
    __tablename__ = "account_profile"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("user_account.id", ondelete="CASCADE"), primary_key=True
    )
    display_name: Mapped[str] = mapped_column(String(64))
    bio: Mapped[str] = mapped_column(String(280))
    avatar_rgba: Mapped[str] = mapped_column(String(49152))
    version: Mapped[int] = mapped_column()


class Workspace(Base):
    __tablename__ = "workspace"

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    sync_pending: Mapped[bool] = mapped_column(Boolean, server_default=true())
    owner_id: Mapped[str] = mapped_column(ForeignKey("user_account.id"), unique=True)
    data_dir: Mapped[str] = mapped_column(String(2048), unique=True)
    owner: Mapped[User] = relationship(back_populates="workspace")


class Project(Base):
    __tablename__ = "project"
    permission_version: Mapped[int] = mapped_column(server_default="0")
    owner_agent_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    request_id: Mapped[str | None] = mapped_column(String(36))
    __table_args__ = (
        UniqueConstraint("workspace_id", "request_id", name="uq_project_request"),
        CheckConstraint(
            "state IN ('active','provisioning','deleting','deleted')",
            name="ck_project_state",
        ),
        UniqueConstraint("owner_agent_id", name="uq_project_owner_agent"),
        UniqueConstraint("workspace_id", "id", name="uq_project_workspace_id"),
        ForeignKeyConstraint(
            ["workspace_id", "owner_agent_id"],
            ["agent.workspace_id", "agent.id"],
            name="fk_project_agent",
        ),
        CheckConstraint(
            "(visibility IN ('user_private','workspace_shared') AND owner_agent_id IS NULL) OR "
            "(visibility='agent_private' AND owner_agent_id IS NOT NULL)",
            name="ck_project_visibility",
        ),
        Index(
            "uq_workspace_default",
            "workspace_id",
            unique=True,
            sqlite_where=text("is_default AND state='active'"),
            postgresql_where=text("is_default AND state='active'"),
        ),
        UniqueConstraint("workspace_id", "name", name="uq_project_workspace_name"),
        UniqueConstraint(
            "workspace_id",
            "memory_project_name",
            name="uq_project_workspace_memory_name",
        ),
        UniqueConstraint(
            "workspace_id", "memory_project_id", name="uq_project_workspace_memory_id"
        ),
        UniqueConstraint("root_path", name="uq_project_root_path"),
        UniqueConstraint(
            "workspace_id", "directory_key", name="uq_project_workspace_directory_key"
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspace.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(128))
    memory_project_name: Mapped[str] = mapped_column(String(128))
    root_path: Mapped[str] = mapped_column(String(2048))
    directory_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    directory_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    memory_project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_default: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
    )
    visibility: Mapped[str] = mapped_column(
        String(32), default="user_private", server_default="user_private"
    )
    state: Mapped[str] = mapped_column(
        String(24), default="active", server_default="active"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    revision: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )


class ProjectRenameTask(Base):
    __tablename__ = "project_rename_task"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "request_id", name="uq_project_rename_request"
        ),
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["project.workspace_id", "project.id"],
            name="fk_project_rename_project",
        ),
        CheckConstraint(
            "stage IN ('prepared','directory_moved','committed',"
            "'completed','rolled_back','blocked')",
            name="ck_project_rename_stage",
        ),
        CheckConstraint(
            "operation IN ('rename','reassociate')",
            name="ck_project_rename_operation",
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspace.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), index=True)
    request_id: Mapped[str] = mapped_column(String(36))
    operation: Mapped[str] = mapped_column(
        String(16), default="rename", server_default=text("'rename'"), nullable=False
    )
    candidate_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False), nullable=True)
    source_name: Mapped[str] = mapped_column(String(128))
    target_name: Mapped[str] = mapped_column(String(128))
    source_directory: Mapped[str] = mapped_column(String(255))
    source_memory_project_id: Mapped[str | None] = mapped_column(String(64))
    target_directory: Mapped[str] = mapped_column(String(255))
    temporary_directory: Mapped[str | None] = mapped_column(String(255), nullable=True)
    move_directory: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    expected_revision: Mapped[int] = mapped_column(Integer)
    applied_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stage: Mapped[str] = mapped_column(String(24))
    manifest: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ProjectOwnershipEvidence(Base):
    __tablename__ = "project_ownership_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["project.workspace_id", "project.id"],
            name="fk_project_evidence_project",
            ondelete="CASCADE",
        ),
    )
    workspace_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    project_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    directory_name: Mapped[str] = mapped_column(String(255))
    manifest: Mapped[str] = mapped_column(Text)
    quarantined_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    quarantine_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pending_checkpoint_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ProjectReassociationCandidate(Base):
    __tablename__ = "project_reassociation_candidate"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["project.workspace_id", "project.id"],
            name="fk_project_candidate_project",
            ondelete="CASCADE",
        ),
    )
    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    workspace_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), index=True)
    project_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), index=True)
    directory_name: Mapped[str] = mapped_column(String(255))
    directory_key: Mapped[str] = mapped_column(String(255))
    manifest: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Record:
    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Agent(Record, Base):
    __tablename__ = "agent"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_agent_workspace_id"),
        UniqueConstraint("workspace_id", "request_id", name="uq_agent_request"),
        CheckConstraint("status IN ('active','disabled')", name="ck_agent_status"),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspace.id"))
    name: Mapped[str] = mapped_column(String(64))
    request_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    status: Mapped[str] = mapped_column(String(16))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentCredential(Record, Base):
    __tablename__ = "agent_credential"
    agent_id: Mapped[str] = mapped_column(ForeignKey("agent.id"), index=True)
    key_prefix: Mapped[str] = mapped_column(String(32), unique=True)
    secret_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Record, Base):
    __tablename__ = "audit_event"
    workspace_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    actor_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    target_agent_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False))
    actor_type: Mapped[str] = mapped_column(String(16))
    project_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    action: Mapped[str] = mapped_column(String(32))
    result: Mapped[str] = mapped_column(String(16))


class ProjectAgentGrant(Base):
    __tablename__ = "project_agent_grant"
    __table_args__ = (
        CheckConstraint("access IN ('read','write','delete')", name="ck_grant_access"),
        ForeignKeyConstraint(
            ["workspace_id", "project_id"], ["project.workspace_id", "project.id"]
        ),
        ForeignKeyConstraint(
            ["workspace_id", "agent_id"], ["agent.workspace_id", "agent.id"]
        ),
    )
    workspace_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    project_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    agent_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    access: Mapped[str] = mapped_column(String(8))
    granted_by_user_id: Mapped[str] = mapped_column(Uuid(as_uuid=False))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
