"""Add the platform administrator flag used by the existing control plane."""

import sqlalchemy as sa
from alembic import op

revision = "0002_admin"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {
        item["name"] for item in sa.inspect(op.get_bind()).get_columns("user_account")
    }
    if "is_admin" not in columns:
        op.add_column(
            "user_account",
            sa.Column(
                "is_admin", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        )
    op.get_bind().execute(
        sa.text(
            "UPDATE user_account SET is_admin = :yes "
            "WHERE id = (SELECT id FROM user_account ORDER BY created_at, id LIMIT 1) "
            "AND NOT EXISTS (SELECT 1 FROM user_account WHERE is_admin = :yes)"
        ),
        {"yes": True},
    )


def downgrade() -> None:
    columns = {
        item["name"] for item in sa.inspect(op.get_bind()).get_columns("user_account")
    }
    if "is_admin" in columns:
        op.drop_column("user_account", "is_admin")
