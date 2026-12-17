"""SQLAlchemy models for platform metadata, separate from Basic Memory's DB."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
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
        Boolean, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    workspace: Mapped["Workspace"] = relationship(back_populates="owner", uselist=False)


class Workspace(Base):
    __tablename__ = "workspace"

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("user_account.id"), unique=True)
    data_dir: Mapped[str] = mapped_column(String(2048), unique=True)
    owner: Mapped[User] = relationship(back_populates="workspace")


class Project(Base):
    __tablename__ = "project"
    __table_args__ = (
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
    memory_project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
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
