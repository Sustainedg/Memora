"""Add independent Project revision and durable rename task state."""

import sqlalchemy as sa
from alembic import op

revision = "0009_project_relocation"
down_revision = "0008_project_directories"
branch_labels = depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project") as batch:
        batch.add_column(
            sa.Column(
                "revision",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
    op.create_table(
        "project_rename_task",
        sa.Column("id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("project_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("source_name", sa.String(128), nullable=False),
        sa.Column("target_name", sa.String(128), nullable=False),
        sa.Column("source_directory", sa.String(255), nullable=False),
        sa.Column("target_directory", sa.String(255), nullable=False),
        sa.Column("temporary_directory", sa.String(255), nullable=True),
        sa.Column(
            "move_directory",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("expected_revision", sa.Integer(), nullable=False),
        sa.Column("applied_revision", sa.Integer(), nullable=True),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("manifest", sa.Text(), nullable=True),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspace.id"],
            name="fk_project_rename_workspace",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["project.workspace_id", "project.id"],
            name="fk_project_rename_project",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_rename_task"),
        sa.UniqueConstraint(
            "workspace_id", "request_id", name="uq_project_rename_request"
        ),
        sa.CheckConstraint(
            "stage IN ('prepared','directory_moved','committed',"
            "'completed','rolled_back','blocked')",
            name="ck_project_rename_stage",
        ),
    )
    op.create_index(
        "ix_project_rename_task_workspace_id",
        "project_rename_task",
        ["workspace_id"],
    )
    op.create_index(
        "ix_project_rename_task_project_id",
        "project_rename_task",
        ["project_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_rename_task_project_id", table_name="project_rename_task")
    op.drop_index(
        "ix_project_rename_task_workspace_id", table_name="project_rename_task"
    )
    op.drop_table("project_rename_task")
    with op.batch_alter_table("project") as batch:
        batch.drop_column("revision")
