"""Store the dataset's book purpose labels."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "eb48f70e4c53"
down_revision = "d91e42ac7300"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("books", sa.Column("purpose_tags", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("books", "purpose_tags")
