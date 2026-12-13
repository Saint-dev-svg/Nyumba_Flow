"""phase 2: tenant portal tokens, manager scope, operations, subscriptions"""
from alembic import op
import sqlalchemy as sa

revision = "e5f60718293a"
down_revision = "d4e5f6071829"
branch_labels = None
depends_on = None


def upgrade():
    # Tenant email uniqueness becomes per-owner (same person, many landlords)
    op.drop_index("ix_tenants_email", table_name="tenants")
    op.create_unique_constraint("uq_tenant_owner_email", "tenants", ["owner_id", "email"])

    op.add_column("users", sa.Column("landlord_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_users_landlord_id", "users", "users", ["landlord_id"], ["id"], ondelete="CASCADE")
    op.create_index("ix_users_landlord_id", "users", ["landlord_id"])
    op.add_column("users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"))

    op.create_table(
        "tenant_access_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("landlord_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_tenant_access_tokens_tenant_id", "tenant_access_tokens", ["tenant_id"])
    op.create_index("ix_tenant_access_tokens_landlord_id", "tenant_access_tokens", ["landlord_id"])

    op.create_table(
        "deposits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("lease_id", sa.Integer(), sa.ForeignKey("leases.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="held"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount > 0", name="ck_deposit_amount_positive"),
        sa.CheckConstraint("status IN ('held', 'applied', 'refunded')", name="ck_deposit_status"),
    )
    op.create_index("ix_deposits_lease_id", "deposits", ["lease_id"])

    op.create_table(
        "expenses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("property_id", sa.Integer(), sa.ForeignKey("properties.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("category", sa.String(50), nullable=False),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("incurred_on", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount >= 0", name="ck_expense_amount_nonnegative"),
    )
    op.create_index("ix_expenses_property_id", "expenses", ["property_id"])

    op.create_table(
        "maintenance_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("property_id", sa.Integer(), sa.ForeignKey("properties.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("unit_id", sa.Integer(), sa.ForeignKey("units.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("title", sa.String(150), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("priority", sa.String(20), nullable=False, server_default="normal"),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="ck_maintenance_priority"),
        sa.CheckConstraint("status IN ('open', 'in_progress', 'done', 'cancelled')", name="ck_maintenance_status"),
    )
    op.create_index("ix_maintenance_requests_property_id", "maintenance_requests", ["property_id"])

    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("landlord_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="trial"),
        sa.Column("price_per_unit", sa.Numeric(12, 2), nullable=False, server_default="50"),
        sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('trial', 'active', 'past_due', 'cancelled')", name="ck_subscription_status"),
        sa.CheckConstraint("price_per_unit >= 0", name="ck_subscription_price_nonnegative"),
    )
    op.create_index("ix_subscriptions_landlord_id", "subscriptions", ["landlord_id"], unique=True)

    op.create_table(
        "subscription_invoices",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("units_billed", sa.Integer(), nullable=False),
        sa.Column("amount_due", sa.Numeric(12, 2), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reference", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("subscription_id", "period_start", "period_end", name="uq_subscription_invoice_period"),
        sa.CheckConstraint("status IN ('open', 'paid', 'void')", name="ck_subscription_invoice_status"),
        sa.CheckConstraint("amount_due >= 0", name="ck_subscription_invoice_amount_nonnegative"),
        sa.CheckConstraint("units_billed >= 0", name="ck_subscription_invoice_units_nonnegative"),
    )
    op.create_index("ix_subscription_invoices_subscription_id", "subscription_invoices", ["subscription_id"])


def downgrade():
    op.drop_index("ix_subscription_invoices_subscription_id", table_name="subscription_invoices")
    op.drop_table("subscription_invoices")
    op.drop_index("ix_subscriptions_landlord_id", table_name="subscriptions")
    op.drop_table("subscriptions")
    op.drop_index("ix_maintenance_requests_property_id", table_name="maintenance_requests")
    op.drop_table("maintenance_requests")
    op.drop_index("ix_expenses_property_id", table_name="expenses")
    op.drop_table("expenses")
    op.drop_index("ix_deposits_lease_id", table_name="deposits")
    op.drop_table("deposits")
    op.drop_index("ix_tenant_access_tokens_landlord_id", table_name="tenant_access_tokens")
    op.drop_index("ix_tenant_access_tokens_tenant_id", table_name="tenant_access_tokens")
    op.drop_table("tenant_access_tokens")
    op.drop_column("users", "is_active")
    op.drop_index("ix_users_landlord_id", table_name="users")
    op.drop_constraint("fk_users_landlord_id", "users", type_="foreignkey")
    op.drop_column("users", "landlord_id")
    op.drop_constraint("uq_tenant_owner_email", "tenants", type_="unique")
    op.create_index("ix_tenants_email", "tenants", ["email"], unique=True)
