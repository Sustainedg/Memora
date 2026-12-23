"""Add project ownership evidence, short-lived candidates, and reassociation tasks."""

import sqlalchemy as sa
from alembic import op

revision = "0011_project_reassociation"
down_revision = "0010_rename_binding"
branch_labels = depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project_rename_task") as batch:
        batch.add_column(
            sa.Column(
                "operation",
                sa.String(16),
                nullable=False,
                server_default=sa.text("'rename'"),
            )
        )
        batch.add_column(
            sa.Column("candidate_id", sa.Uuid(as_uuid=False), nullable=True)
        )
        batch.create_check_constraint(
            "ck_project_rename_operation",
            "operation IN ('rename','reassociate')",
        )
    op.create_table(
        "project_ownership_evidence",
        sa.Column("workspace_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("project_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("directory_name", sa.String(255), nullable=False),
        sa.Column("manifest", sa.Text(), nullable=False),
        sa.Column("quarantined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("quarantine_reason", sa.String(64), nullable=True),
        sa.Column("pending_checkpoint_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["project.workspace_id", "project.id"],
            name="fk_project_evidence_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "workspace_id", "project_id", name="pk_project_ownership_evidence"
        ),
    )
    op.create_table(
        "project_reassociation_candidate",
        sa.Column("id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("project_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("directory_name", sa.String(255), nullable=False),
        sa.Column("directory_key", sa.String(255), nullable=False),
        sa.Column("manifest", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["workspace_id", "project_id"],
            ["project.workspace_id", "project.id"],
            name="fk_project_candidate_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_project_reassociation_candidate"),
    )
    op.create_index(
        "ix_project_reassociation_candidate_workspace_id",
        "project_reassociation_candidate",
        ["workspace_id"],
    )
    op.create_index(
        "ix_project_reassociation_candidate_project_id",
        "project_reassociation_candidate",
        ["project_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_project_reassociation_candidate_project_id",
        table_name="project_reassociation_candidate",
    )
    op.drop_index(
        "ix_project_reassociation_candidate_workspace_id",
        table_name="project_reassociation_candidate",
    )
    op.drop_table("project_reassociation_candidate")
    op.drop_table("project_ownership_evidence")
    with op.batch_alter_table("project_rename_task") as batch:
        batch.drop_constraint("ck_project_rename_operation", type_="check")
        batch.drop_column("candidate_id")
        batch.drop_column("operation")
