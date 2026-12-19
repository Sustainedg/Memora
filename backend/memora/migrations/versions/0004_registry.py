"""Track durable workspace reconciliation and idempotent project creation."""

import sqlalchemy as sa
from alembic import op

revision = "0004_registry"
down_revision = "0003_projects"
branch_labels = depends_on = None


def upgrade() -> None:
    db = op.get_bind()
    invalid = db.execute(
        sa.text("""
        SELECT w.id FROM workspace w LEFT JOIN project p ON p.workspace_id=w.id
        GROUP BY w.id HAVING SUM(CASE WHEN p.is_default AND p.state IN
        ('active','provisioning') THEN 1 ELSE 0 END) <> 1
        OR SUM(CASE WHEN p.state NOT IN ('active','provisioning','deleting','deleted')
        OR p.visibility <> 'user_private' THEN 1 ELSE 0 END) > 0
    """)
    ).first()
    if invalid:
        raise RuntimeError(
            "Repair project state, visibility and default before migrating"
        )
    with op.batch_alter_table("project") as batch:
        batch.add_column(sa.Column("request_id", sa.String(36)))
        batch.create_unique_constraint(
            "uq_project_request", ["workspace_id", "request_id"]
        )
        batch.create_check_constraint(
            "ck_project_state",
            "state IN ('active','provisioning','deleting','deleted')",
        )
        batch.create_check_constraint(
            "ck_project_visibility", "visibility='user_private'"
        )
    op.create_index(
        "uq_workspace_default",
        "project",
        ["workspace_id"],
        unique=True,
        sqlite_where=sa.text("is_default AND state='active'"),
        postgresql_where=sa.text("is_default AND state='active'"),
    )
    op.add_column(
        "workspace",
        sa.Column(
            "sync_pending", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
    )


def downgrade() -> None:
    op.drop_column("workspace", "sync_pending")
    op.drop_index("uq_workspace_default", table_name="project")
    with op.batch_alter_table("project") as batch:
        batch.drop_constraint("ck_project_state", type_="check")
        batch.drop_constraint("ck_project_visibility", type_="check")
        batch.drop_constraint("uq_project_request", type_="unique")
        batch.drop_column("request_id")
