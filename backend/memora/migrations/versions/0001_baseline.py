"""Create the historical User and Workspace baseline.

Revision ID: 0001_baseline
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "user_account" not in tables:
        op.create_table(
            "user_account",
            sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
            sa.Column("email", sa.String(320), nullable=False),
            sa.Column("password_hash", sa.String(255), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.UniqueConstraint("email", name="uq_user_account_email"),
        )
        op.create_index("ix_user_account_email", "user_account", ["email"], unique=True)
    if "workspace" not in tables:
        op.create_table(
            "workspace",
            sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
            sa.Column(
                "owner_id",
                sa.Uuid(as_uuid=False),
                sa.ForeignKey("user_account.id"),
                nullable=False,
            ),
            sa.Column("data_dir", sa.String(2048), nullable=False),
            sa.UniqueConstraint("owner_id", name="uq_workspace_owner_id"),
            sa.UniqueConstraint("data_dir", name="uq_workspace_data_dir"),
        )


def downgrade() -> None:
    op.drop_table("workspace")
    op.drop_index("ix_user_account_email", table_name="user_account")
    op.drop_table("user_account")
