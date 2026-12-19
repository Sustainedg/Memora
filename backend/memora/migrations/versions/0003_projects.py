"""Register each existing notes directory as its private default Project."""

from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0003_projects"
down_revision = "0002_admin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "project" not in inspector.get_table_names():
        op.create_table(
            "project",
            sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
            sa.Column(
                "workspace_id",
                sa.Uuid(as_uuid=False),
                sa.ForeignKey("workspace.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("memory_project_name", sa.String(128), nullable=False),
            sa.Column("root_path", sa.String(2048), nullable=False),
            sa.Column("memory_project_id", sa.String(64), nullable=True),
            sa.Column(
                "is_default", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
            sa.Column(
                "visibility",
                sa.String(32),
                nullable=False,
                server_default="user_private",
            ),
            sa.Column("state", sa.String(24), nullable=False, server_default="active"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "workspace_id", "name", name="uq_project_workspace_name"
            ),
            sa.UniqueConstraint(
                "workspace_id",
                "memory_project_name",
                name="uq_project_workspace_memory_name",
            ),
            sa.UniqueConstraint(
                "workspace_id",
                "memory_project_id",
                name="uq_project_workspace_memory_id",
            ),
            sa.UniqueConstraint("root_path", name="uq_project_root_path"),
        )
    indexes = {
        item["name"] for item in sa.inspect(op.get_bind()).get_indexes("project")
    }
    if "ix_project_workspace_id" not in indexes:
        op.create_index("ix_project_workspace_id", "project", ["workspace_id"])
    connection = op.get_bind()
    workspaces = connection.execute(
        sa.text(
            "SELECT w.id, w.data_dir FROM workspace w "
            "WHERE NOT EXISTS (SELECT 1 FROM project p WHERE p.workspace_id=w.id)"
        )
    ).all()
    for workspace_id, data_dir in workspaces:
        project_id = uuid4().hex
        insert_project = sa.text(
            "INSERT INTO project "
            "(id, workspace_id, name, memory_project_name, root_path, memory_project_id, "
            "is_default, visibility, state) "
            "VALUES (:id, :workspace_id, :name, :memory_name, :root, NULL, :is_default, :visibility, :state)"
        ).bindparams(
            sa.bindparam("id", type_=sa.Uuid(as_uuid=False)),
            sa.bindparam("workspace_id", type_=sa.Uuid(as_uuid=False)),
        )
        connection.execute(
            insert_project,
            {
                "id": project_id,
                "workspace_id": str(workspace_id),
                "name": "Personal",
                "memory_name": "main",
                "root": str((Path(data_dir) / "notes").resolve()),
                "is_default": True,
                "visibility": "user_private",
                "state": "active",
            },
        )


def downgrade() -> None:
    op.drop_index("ix_project_workspace_id", table_name="project")
    op.drop_table("project")
