"""Personal display preferences, independent of credentials and project data."""

import sqlalchemy as sa
from alembic import op

revision = "0007_profile"
down_revision = "0006_sharing"


def upgrade() -> None:
    op.create_table(
        "account_profile",
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("user_account.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("display_name", sa.String(64), nullable=False),
        sa.Column("bio", sa.String(280), nullable=False),
        sa.Column("avatar_rgba", sa.String(49152), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("account_profile")
