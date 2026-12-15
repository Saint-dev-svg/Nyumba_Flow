"""M5: message_logs.body for outbox redelivery"""
from alembic import op
import sqlalchemy as sa

revision = "c3d4e5f6a7b8"
down_revision = "b1c2d3e4f5a6"
branch_labels = None
depends_on = None


def upgrade():
    # Nullable: legacy queued rows keep NULL body (outbox marks them
    # failed with an explicit reason instead of guessing content).
    op.add_column("message_logs", sa.Column("body", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("message_logs", "body")
