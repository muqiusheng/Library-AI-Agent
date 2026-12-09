"""Add table of contents text column to books."""

import sqlalchemy as sa
from alembic import op

revision = "2c8a4b1f9e01"
down_revision = "f629b23a810e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("books", sa.Column("toc", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("books", "toc")
