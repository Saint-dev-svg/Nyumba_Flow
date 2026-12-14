"""M1: payments.idempotency_key + tenant/reference partial unique index"""
from alembic import op
import sqlalchemy as sa

revision = "a7b8c9d0e1f2"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("payments", sa.Column("idempotency_key", sa.String(128), nullable=True))
    # Scoped per tenant: the same client key may be reused by different
    # tenants/landlords without colliding.
    op.create_index(
        "uq_payment_tenant_idempotency_key", "payments",
        ["tenant_id", "idempotency_key"], unique=True,
    )
    # NOTE: no unique index on (tenant_id, reference): manual references
    # are free-form and may legitimately repeat. Reference dedupe is
    # enforced in payments.record_payment only against Daraja-origin
    # payments (idempotency_key mpesa:*), where the reference is a
    # provider TransID that must settle a tenant exactly once.


def downgrade():
    op.drop_index("uq_payment_tenant_idempotency_key", table_name="payments")
    op.drop_column("payments", "idempotency_key")
