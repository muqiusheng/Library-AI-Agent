"""Remove the retired registration invitation setting."""

import sqlalchemy as sa
from alembic import op

revision = "f629b23a810e"
down_revision = "eb48f70e4c53"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("DELETE FROM system_settings WHERE key = 'registration_invite'"))


def downgrade() -> None:
    # Invitation secrets are retired; rolling back does not recreate them.
    pass
