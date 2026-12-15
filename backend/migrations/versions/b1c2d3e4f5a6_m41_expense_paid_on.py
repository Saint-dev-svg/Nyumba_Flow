"""M4.1: expenses.paid_on (nullable, no backfill)"""
from alembic import op
import sqlalchemy as sa

revision = "b1c2d3e4f5a6"
down_revision = "a7b8c9d0e1f2"
branch_labels = None
depends_on = None


def upgrade():
    # No backfill: existing rows keep paid_on NULL = payment date not
    # recorded (not confirmed unpaid). Do not invent payment dates.
    op.add_column("expenses", sa.Column("paid_on", sa.Date(), nullable=True))
    op.create_index("ix_expenses_paid_on", "expenses", ["paid_on"])


def downgrade():
    op.drop_index("ix_expenses_paid_on", table_name="expenses")
    op.drop_column("expenses", "paid_on")
