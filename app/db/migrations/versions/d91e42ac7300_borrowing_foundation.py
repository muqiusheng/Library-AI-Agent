"""Local borrowing records and school reader identity integration boundary."""

import sqlalchemy as sa
from alembic import op

revision = "d91e42ac7300"
down_revision = "c8d21f63a710"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "library_reader_bindings",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("reader_id", sa.String(128), nullable=False, unique=True),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "library_loans",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("source_record_id", sa.String(128), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("author", sa.String(255)),
        sa.Column("barcode", sa.String(128), nullable=False),
        sa.Column("borrowed_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("returned_on", sa.Date()),
        sa.Column("collection_location", sa.String(255)),
        sa.Column("renewal_count", sa.Integer(), nullable=False),
        sa.Column("recorded_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source", "source_record_id"),
        sa.CheckConstraint("due_on >= borrowed_on", name="loan_due_date"),
        sa.CheckConstraint(
            "returned_on IS NULL OR returned_on >= borrowed_on", name="loan_return_date"
        ),
        sa.CheckConstraint("renewal_count >= 0", name="loan_renewals"),
    )
    op.create_index("ix_library_loans_user_due", "library_loans", ["user_id", "due_on"])
    op.create_index(
        "uq_library_loans_local_active_barcode",
        "library_loans",
        ["barcode"],
        unique=True,
        postgresql_where=sa.text("source = 'local' AND returned_on IS NULL"),
        sqlite_where=sa.text("source = 'local' AND returned_on IS NULL"),
    )


def downgrade():
    op.drop_table("library_loans")
    op.drop_table("library_reader_bindings")
