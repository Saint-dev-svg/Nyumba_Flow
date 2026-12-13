"""add mpesa review posting fields"""
from alembic import op
import sqlalchemy as sa
revision = "a1b2c3d4e5f6"
down_revision = "8a6e2d4c1f90"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("mpesa_callback_transactions", sa.Column("payment_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_mpesa_callback_payment", "mpesa_callback_transactions", "payments", ["payment_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_mpesa_callback_payment", "mpesa_callback_transactions", ["payment_id"])
    op.add_column("mpesa_callback_transactions", sa.Column("verification_status", sa.String(20), nullable=False, server_default="unverified"))
    op.add_column("mpesa_callback_transactions", sa.Column("audit_action", sa.String(50), nullable=True))
    op.drop_constraint("ck_mpesa_callback_processing_status", "mpesa_callback_transactions", type_="check")
    op.create_check_constraint("ck_mpesa_callback_processing_status", "mpesa_callback_transactions", "processing_status IN ('received', 'matched', 'exception', 'processed', 'review', 'posted', 'rejected')")
    op.create_check_constraint("ck_mpesa_callback_verification_status", "mpesa_callback_transactions", "verification_status IN ('unverified', 'verified')")

def downgrade():
    op.drop_constraint("ck_mpesa_callback_verification_status", "mpesa_callback_transactions", type_="check")
    op.drop_constraint("ck_mpesa_callback_processing_status", "mpesa_callback_transactions", type_="check")
    op.create_check_constraint("ck_mpesa_callback_processing_status", "mpesa_callback_transactions", "processing_status IN ('received', 'matched', 'exception', 'processed')")
    op.drop_column("mpesa_callback_transactions", "audit_action")
    op.drop_column("mpesa_callback_transactions", "verification_status")
    op.drop_index("ix_mpesa_callback_payment", table_name="mpesa_callback_transactions")
    op.drop_constraint("fk_mpesa_callback_payment", "mpesa_callback_transactions", type_="foreignkey")
    op.drop_column("mpesa_callback_transactions", "payment_id")
