"""Workspace-owned Agent identities and private project bindings."""

import sqlalchemy as sa
from alembic import op

revision = "0005_agents"
down_revision = "0004_registry"
branch_labels = depends_on = None


def created() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


def upgrade() -> None:
    op.create_table(
        "agent",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workspace_id", sa.Uuid(), sa.ForeignKey("workspace.id"), nullable=False
        ),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        created(),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('active','disabled')", name="ck_agent_status"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_agent_workspace_id"),
        sa.UniqueConstraint("workspace_id", "request_id", name="uq_agent_request"),
    )
    op.create_table(
        "agent_credential",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "agent_id", sa.Uuid(), sa.ForeignKey("agent.id"), nullable=False, index=True
        ),
        sa.Column("key_prefix", sa.String(32), nullable=False, unique=True),
        sa.Column("secret_hash", sa.String(64), nullable=False),
        created(),
        *[
            sa.Column(name, sa.DateTime(timezone=True))
            for name in ("expires_at", "revoked_at", "last_used_at")
        ],
    )
    op.create_table(
        "audit_event",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("result", sa.String(16), nullable=False),
        created(),
    )
    with op.batch_alter_table("project") as batch:
        batch.drop_constraint("ck_project_visibility", type_="check")
        batch.add_column(sa.Column("owner_agent_id", sa.Uuid()))
        batch.create_unique_constraint("uq_project_owner_agent", ["owner_agent_id"])
        batch.create_unique_constraint(
            "uq_project_workspace_id", ["workspace_id", "id"]
        )
        batch.create_foreign_key(
            "fk_project_agent",
            "agent",
            ["workspace_id", "owner_agent_id"],
            ["workspace_id", "id"],
        )
        batch.create_check_constraint(
            "ck_project_visibility",
            "(visibility='user_private' AND owner_agent_id IS NULL) OR "
            "(visibility='agent_private' AND owner_agent_id IS NOT NULL)",
        )


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM agent")).first():
        raise RuntimeError("Cannot remove existing Agent identities")
    with op.batch_alter_table("project") as batch:
        batch.drop_constraint("fk_project_agent", type_="foreignkey")
        batch.drop_constraint("uq_project_owner_agent", type_="unique")
        batch.drop_constraint("uq_project_workspace_id", type_="unique")
        batch.drop_constraint("ck_project_visibility", type_="check")
        batch.drop_column("owner_agent_id")
        batch.create_check_constraint(
            "ck_project_visibility", "visibility='user_private'"
        )
    for name in ("audit_event", "agent_credential", "agent"):
        op.drop_table(name)
