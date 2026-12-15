"""M7: subscription lifecycle/payment-verification schema"""
from alembic import op
import sqlalchemy as sa

revision = "d4e5f6a7b8c9"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("subscriptions", sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("subscriptions", sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column("subscription_invoices", sa.Column("price_per_unit", sa.Numeric(12, 2), nullable=True))
    op.add_column("subscription_invoices", sa.Column("payment_code", sa.String(32), nullable=True))
    op.add_column("subscription_invoices", sa.Column("payment_method", sa.String(30), nullable=True))
    op.add_column("subscription_invoices", sa.Column("payment_verified", sa.Boolean(), nullable=False, server_default="false"))
    # Historical duplicates (same free-text reference reused) would block
    # the unique constraint: keep the earliest row's reference, clear
    # later duplicates to NULL (their paid status is untouched; the
    # reference values were ambiguous free text pre-M7).
    op.execute(
        "UPDATE subscription_invoices SET reference = NULL "
        "WHERE reference IS NOT NULL AND id NOT IN ("
        "SELECT MIN(id) FROM subscription_invoices WHERE reference IS NOT NULL GROUP BY reference)"
    )
    op.create_unique_constraint("uq_subscription_invoice_reference", "subscription_invoices", ["reference"])
    op.create_index("ix_subscription_invoices_payment_code", "subscription_invoices", ["payment_code"], unique=True)

    op.create_table(
        "subscription_payment_callbacks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(30), nullable=False, server_default="safaricom"),
        sa.Column("provider_transaction_id", sa.String(100), nullable=False),
        sa.Column("business_shortcode", sa.String(20), nullable=True),
        sa.Column("account_reference", sa.String(100), nullable=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True, server_default="KES"),
        sa.Column("subscription_invoice_id", sa.Integer(), sa.ForeignKey("subscription_invoices.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="received"),
        sa.Column("exception_reason", sa.Text(), nullable=True),
        sa.Column("metadata", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("provider", "provider_transaction_id", name="uq_sub_callback_provider_txn"),
        sa.CheckConstraint("status IN ('received', 'matched', 'exception', 'processed', 'rejected')", name="ck_sub_callback_status"),
        sa.CheckConstraint("amount IS NULL OR amount > 0", name="ck_sub_callback_amount_positive"),
    )
    op.create_index("ix_subscription_payment_callbacks_invoice", "subscription_payment_callbacks", ["subscription_invoice_id"])
    op.create_index("ix_sub_callback_status_created", "subscription_payment_callbacks", ["status", "created_at"])


def downgrade():
    op.drop_index("ix_sub_callback_status_created", table_name="subscription_payment_callbacks")
    op.drop_index("ix_subscription_payment_callbacks_invoice", table_name="subscription_payment_callbacks")
    op.drop_table("subscription_payment_callbacks")
    op.drop_index("ix_subscription_invoices_payment_code", table_name="subscription_invoices")
    op.drop_constraint("uq_subscription_invoice_reference", "subscription_invoices", type_="unique")
    op.drop_column("subscription_invoices", "payment_verified")
    op.drop_column("subscription_invoices", "payment_method")
    op.drop_column("subscription_invoices", "payment_code")
    op.drop_column("subscription_invoices", "price_per_unit")
    op.drop_column("subscriptions", "cancelled_at")
    op.drop_column("subscriptions", "cancel_at_period_end")
