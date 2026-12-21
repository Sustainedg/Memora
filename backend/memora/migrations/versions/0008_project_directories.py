"""Add persisted Project directory identity fields."""

import sqlalchemy as sa
from alembic import op

revision = "0008_project_directories"
down_revision = "0007_profile"
branch_labels = depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project") as batch:
        batch.add_column(sa.Column("directory_name", sa.String(255), nullable=True))
        batch.add_column(sa.Column("directory_key", sa.String(255), nullable=True))
        batch.create_unique_constraint(
            "uq_project_workspace_directory_key",
            ["workspace_id", "directory_key"],
        )


def downgrade() -> None:
    with op.batch_alter_table("project") as batch:
        batch.drop_constraint("uq_project_workspace_directory_key", type_="unique")
        batch.drop_column("directory_key")
        batch.drop_column("directory_name")
