"""Add optional book exam subjects without rewriting existing records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "7db41f6ec082"
down_revision = "2c8a4b1f9e01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("books", sa.Column("exam_subjects", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("books", "exam_subjects")
