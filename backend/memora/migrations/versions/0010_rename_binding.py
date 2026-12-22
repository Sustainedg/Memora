"""Retain the verified pre-move BM binding across registration retries."""

import sqlalchemy as sa
from alembic import op

revision = "0010_rename_binding"
down_revision = "0009_project_relocation"
branch_labels = depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_rename_task",
        sa.Column("source_memory_project_id", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("project_rename_task") as batch:
        batch.drop_column("source_memory_project_id")
