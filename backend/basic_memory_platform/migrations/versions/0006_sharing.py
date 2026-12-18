"""Explicit shared project membership."""

import sqlalchemy as sa
from alembic import op

revision = "0006_sharing"
down_revision = "0005_agents"


def upgrade() -> None:
    with op.batch_alter_table("project") as batch:
        batch.drop_constraint("ck_project_visibility", type_="check")
        batch.create_check_constraint(
            "ck_project_visibility",
            "(visibility IN ('user_private','workspace_shared') AND owner_agent_id IS NULL) OR "
            "(visibility='agent_private' AND owner_agent_id IS NOT NULL)",
        )
        batch.add_column(
            sa.Column(
                "permission_version", sa.Integer(), nullable=False, server_default="0"
            )
        )
    op.add_column("audit_event", sa.Column("target_agent_id", sa.Uuid()))
    op.create_table(
        "project_agent_grant",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("agent_id", sa.Uuid(), primary_key=True),
        sa.Column("access", sa.String(8), nullable=False),
        sa.Column("granted_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "access IN ('read','write','delete')", name="ck_grant_access"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "project_id"], ["project.workspace_id", "project.id"]
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "agent_id"], ["agent.workspace_id", "agent.id"]
        ),
    )


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(sa.text("SELECT 1 FROM project WHERE visibility='workspace_shared'"))
        .first()
    ):
        raise RuntimeError("Cannot remove shared projects")
    op.drop_column("audit_event", "target_agent_id")
    op.drop_table("project_agent_grant")
    with op.batch_alter_table("project") as batch:
        batch.drop_column("permission_version")
        batch.drop_constraint("ck_project_visibility", type_="check")
        batch.create_check_constraint(
            "ck_project_visibility",
            "(visibility='user_private' AND owner_agent_id IS NULL) OR "
            "(visibility='agent_private' AND owner_agent_id IS NOT NULL)",
        )
