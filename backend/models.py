from datetime import datetime, timezone
from email.policy import default

from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from werkzeug.security import generate_password_hash, check_password_hash

from extensions import db

class User(db.Model):
    __tablename__ = "users"
    
    id = db.Column(db.Integer, primary_key = True)
    full_name = db.Column(db.String(120), nullable = False)
    email = db.Column(db.String(255), unique = True, nullable = False, index = True)
    password_hash = db.Column(db.String(255), nullable = False)
    role = db.Column(db.String(20), nullable = False, default = "landlord")
    # Bumped on logout / password change / reset to revoke all JWTs
    # carrying an older `tv` claim (refresh tokens included).
    token_version = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    # For role='manager': the landlord whose portfolio this manager may access.
    landlord_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default="true")
    created_at = db.Column(db.DateTime(timezone = True), nullable = False, default = lambda: datetime.now(timezone.utc),)
    tenants = db.relationship("Tenant", back_populates = "owner", cascade = "all, delete-orphan",)
    
    __table_args__ = (
        CheckConstraint(
            "role IN ('landlord', 'manager')",
            name = "ck_users_role",
        ),
    )
    
    properties = db.relationship(
        "Property",
        back_populates = "owner", 
        cascade = "all, delete-orphan",
    )
    
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
        
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
class LandlordBillingSettings(db.Model):
    """Billing due-day preferences for one landlord."""

    __tablename__ = "landlord_billing_settings"

    landlord_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )

    rent_due_day = db.Column(
        db.Integer,
        nullable=False,
        default=1,
    )

    utilities_due_day = db.Column(
        db.Integer,
        nullable=False,
        default=1,
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    landlord = db.relationship("User")

    __table_args__ = (
        CheckConstraint(
            "rent_due_day BETWEEN 1 AND 28",
            name="ck_billing_settings_rent_due_day",
        ),
        CheckConstraint(
            "utilities_due_day BETWEEN 1 AND 28",
            name="ck_billing_settings_utilities_due_day",
        ),
    )

class Property(db.Model):
    __tablename__ = "properties"
    
    id = db.Column(db.Integer, primary_key = True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete = "CASCADE"), nullable = False, index = True,)
    name = db.Column(db.String(150), nullable = False)
    address = db.Column(db.String(255), nullable = False)
    created_at = db.Column(db.DateTime(timezone = True), nullable = False, default = lambda: datetime.now(timezone.utc),)
    
    owner = db.relationship("User", back_populates = "properties")
    units = db.relationship("Unit", back_populates = "property", cascade = "all, delete-orphan",)
    utility_settings = db.relationship(
        "PropertyUtilitySettings", back_populates="property", uselist=False,
        cascade="all, delete-orphan",
    )
    mpesa_paybill_configurations = db.relationship(
        "PropertyPayBillConfiguration",
        back_populates="property",
        passive_deletes=True,
    )
    
    __table_args__ = (
            UniqueConstraint(
                "owner_id", "name",
                name = "uq_property_owner_name"
            ),
        )
    

class Unit(db.Model):
    __tablename__ = "units"
    
    id = db.Column(db.Integer, primary_key = True)
    property_id = db.Column(db.Integer, db.ForeignKey("properties.id", ondelete = "CASCADE"), nullable = False, index = True,)
    unit_number = db.Column(db.String(50), nullable = False)
    bedrooms = db.Column(db.Integer, nullable = False, default = 1)
    monthly_rent = db.Column(db.Numeric(12, 2), nullable = False)
    is_active = db.Column(db.Boolean, nullable = False, default = True)
    
    property = db.relationship("Property", back_populates = "units")
    leases = db.relationship("Lease", back_populates = "unit")
    water_meter_readings = db.relationship(
        "WaterMeterReading", back_populates="unit"
    )
    
    __table_args__ = (
                UniqueConstraint(
                    "property_id", "unit_number",
                    name = "uq_unit_property_number"
                ),
                CheckConstraint(
                    "bedrooms >= 0",
                    name = "ck_unit_bedrooms_non_negative"
                ),
                CheckConstraint(
                    "monthly_rent >= 0",
                    name = "ck_unit_monthly_rent_non_negative"
                ),
            )


class PropertyUtilitySettings(db.Model):
    """Property-specific monthly water and garbage pricing."""

    __tablename__ = "property_utility_settings"

    property_id = db.Column(
        db.Integer,
        db.ForeignKey("properties.id", ondelete="CASCADE"),
        primary_key=True,
    )
    water_rate = db.Column(db.Numeric(12, 2), nullable=False, default=180)
    garbage_fee = db.Column(db.Numeric(12, 2), nullable=False, default=300)
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    property = db.relationship("Property", back_populates="utility_settings")

    __table_args__ = (
        CheckConstraint("water_rate >= 0", name="ck_utility_settings_water_rate_nonnegative"),
        CheckConstraint("garbage_fee >= 0", name="ck_utility_settings_garbage_fee_nonnegative"),
    )


class WaterMeterReading(db.Model):
    """A unit's previous and current meter readings for one calendar month."""

    __tablename__ = "water_meter_readings"

    id = db.Column(db.Integer, primary_key=True)
    unit_id = db.Column(
        db.Integer,
        db.ForeignKey("units.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    previous_reading = db.Column(db.Numeric(14, 3), nullable=False)
    current_reading = db.Column(db.Numeric(14, 3), nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    unit = db.relationship("Unit", back_populates="water_meter_readings")

    __table_args__ = (
        UniqueConstraint(
            "unit_id", "period_start", "period_end",
            name="uq_water_reading_unit_period",
        ),
        CheckConstraint("period_end >= period_start", name="ck_water_reading_period_dates"),
        CheckConstraint("previous_reading >= 0", name="ck_water_reading_previous_nonnegative"),
        CheckConstraint("current_reading >= 0", name="ck_water_reading_current_nonnegative"),
        CheckConstraint("current_reading >= previous_reading", name="ck_water_reading_not_decreasing"),
    )


class Tenant(db.Model):
    __tablename__ = "tenants"
    
    id = db.Column(db.Integer, primary_key = True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete = "CASCADE"), nullable = False, index = True,)
    full_name = db.Column(db.String(120), nullable = False)
    email = db.Column(db.String(255), nullable = False, index = True)
    phone_number = db.Column(db.String(30), nullable = True, index = True)
    whatsapp_enabled = db.Column(db.Boolean, nullable=False, default=False, server_default="false")
    messaging_opt_out = db.Column(db.Boolean, nullable=False, default=False, server_default="false")
    national_id_last4 = db.Column(db.String(4), nullable = True)
    created_at = db.Column(db.DateTime(timezone = True), nullable = False, default = lambda: datetime.now(timezone.utc),)
    
    leases = db.relationship("Lease", back_populates = "tenant")
    payments = db.relationship("Payment", back_populates="tenant")
    owner = db.relationship("User", back_populates = "tenants")

    # Same person may rent from several landlords: uniqueness is per-owner.
    __table_args__ = (
        UniqueConstraint("owner_id", "email", name="uq_tenant_owner_email"),
    )
    
class Lease(db.Model):
    __tablename__ = "leases"

    id = db.Column(db.Integer, primary_key=True)

    unit_id = db.Column(
        db.Integer,
        db.ForeignKey("units.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # Connects each lease to the tenant occupying the unit.
    tenant_id = db.Column(
        db.Integer,
        db.ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=True)
    monthly_rent = db.Column(db.Numeric(12, 2), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=False)

    unit = db.relationship("Unit", back_populates="leases")
    tenant = db.relationship("Tenant", back_populates="leases")
    invoices = db.relationship("Invoice", back_populates="lease")

    __table_args__ = (
        CheckConstraint(
            "end_date IS NULL OR end_date >= start_date",
            name="ck_lease_dates",
        ),
        CheckConstraint(
            "monthly_rent >= 0",
            name="ck_lease_rent_nonnegative",
        ),
    )


class Invoice(db.Model):
    """A bill for one lease and one billing period."""

    __tablename__ = "invoices"

    id = db.Column(db.Integer, primary_key=True)
    lease_id = db.Column(
        db.Integer,
        db.ForeignKey("leases.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    purpose = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="draft")
    issued_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    lease = db.relationship("Lease", back_populates="invoices")
    charges = db.relationship("Charge", back_populates="invoice")

    __table_args__ = (
        UniqueConstraint(
            "lease_id",
            "period_start",
            "period_end",
            "purpose",
            name="uq_invoice_lease_period_purpose",
        ),
        CheckConstraint(
            "purpose IN ('rent', 'utilities', 'other')",
            name="ck_invoice_purpose",
        ),
        CheckConstraint(
            "period_end >= period_start",
            name="ck_invoice_period_dates",
        ),
        CheckConstraint(
            "status IN ('draft', 'issued', 'void')",
            name="ck_invoice_status",
        ),
    )


class Charge(db.Model):
    """A separately itemized amount on an invoice."""

    __tablename__ = "charges"

    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(
        db.Integer,
        db.ForeignKey("invoices.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    category = db.Column(db.String(20), nullable=False)
    description = db.Column(db.String(255), nullable=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    invoice = db.relationship("Invoice", back_populates="charges")
    allocations = db.relationship("PaymentAllocation", back_populates="charge")
    utility_breakdowns = db.relationship(
        "UtilityBreakdown",
        back_populates="charge",
    )

    __table_args__ = (
        CheckConstraint(
            "category IN ('rent', 'utilities', 'other')",
            name="ck_charge_category",
        ),
        CheckConstraint("amount >= 0", name="ck_charge_amount_nonnegative"),
    )


class UtilityBreakdown(db.Model):
    """Water and garbage components of one combined utilities charge."""

    __tablename__ = "utility_breakdowns"

    id = db.Column(db.Integer, primary_key=True)
    charge_id = db.Column(
        db.Integer,
        db.ForeignKey("charges.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category = db.Column(db.String(20), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)

    charge = db.relationship("Charge", back_populates="utility_breakdowns")

    __table_args__ = (
        UniqueConstraint(
            "charge_id",
            "category",
            name="uq_utility_breakdown_category",
        ),
        CheckConstraint(
            "category IN ('water', 'garbage')",
            name="ck_utility_breakdown_category",
        ),
        CheckConstraint(
            "amount >= 0",
            name="ck_utility_breakdown_amount_nonnegative",
        ),
    )


class Payment(db.Model):
    """A confirmed payment received from a tenant."""

    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(
        db.Integer,
        db.ForeignKey("tenants.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="KES")
    method = db.Column(db.String(20), nullable=False)
    reference = db.Column(db.String(100), nullable=True)
    # Optional Idempotency-Key from manual recording (M1): unique when
    # present so retried POSTs replay instead of double-counting cash.
    idempotency_key = db.Column(db.String(128), nullable=True, index=True)
    received_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    tenant = db.relationship("Tenant", back_populates="payments")
    allocations = db.relationship("PaymentAllocation", back_populates="payment")
    allocation_requests = db.relationship(
        "PaymentAllocationRequest",
        back_populates="payment",
    )
    receipt = db.relationship("Receipt", back_populates="payment", uselist=False)
    provider_attempts = db.relationship(
        "PaymentAttempt",
        back_populates="payment",
    )

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payment_amount_positive"),
        CheckConstraint(
            "method IN ('cash', 'bank_transfer', 'M-pesa', 'other')",
            name="ck_payment_method",
        ),
        CheckConstraint("length(currency) = 3", name="ck_payment_currency_length"),
        UniqueConstraint(
            "tenant_id", "idempotency_key",
            name="uq_payment_tenant_idempotency_key",
        ),
    )


class PaymentAllocation(db.Model):
    """The portion of a payment applied to one invoice charge."""

    __tablename__ = "payment_allocations"

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(
        db.Integer,
        db.ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    charge_id = db.Column(
        db.Integer,
        db.ForeignKey("charges.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    payment = db.relationship("Payment", back_populates="allocations")
    charge = db.relationship("Charge", back_populates="allocations")

    __table_args__ = (
        UniqueConstraint(
            "payment_id",
            "charge_id",
            name="uq_payment_allocation_charge",
        ),
        CheckConstraint("amount > 0", name="ck_payment_allocation_positive"),
    )


class PaymentAllocationRequest(db.Model):
    """Idempotency record for one successful allocation request."""

    __tablename__ = "payment_allocation_requests"

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(
        db.Integer,
        db.ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    idempotency_key = db.Column(db.String(128), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    response_payload = db.Column(db.JSON, nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    payment = db.relationship("Payment", back_populates="allocation_requests")

    __table_args__ = (
        UniqueConstraint(
            "payment_id",
            "idempotency_key",
            name="uq_payment_allocation_request_key",
        ),
    )


class Receipt(db.Model):
    """An issued receipt snapshot for a confirmed payment."""

    __tablename__ = "receipts"

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(
        db.Integer,
        db.ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    receipt_number = db.Column(db.String(50), nullable=False, unique=True)
    recipient_name = db.Column(db.String(120), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False)
    details = db.Column(db.JSON, nullable=True)
    issued_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    payment = db.relationship("Payment", back_populates="receipt")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_receipt_amount_positive"),
        CheckConstraint("length(currency) = 3", name="ck_receipt_currency_length"),
    )


class PaymentAttempt(db.Model):
    """A provider attempt, including pending or failed M-Pesa requests."""

    __tablename__ = "payment_attempts"

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(
        db.Integer,
        db.ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    provider = db.Column(db.String(30), nullable=False)
    checkout_request_id = db.Column(db.String(100), nullable=True)
    merchant_request_id = db.Column(db.String(100), nullable=True)
    provider_transaction_id = db.Column(db.String(100), nullable=True)
    phone_number = db.Column(db.String(30), nullable=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="initiated")
    result_code = db.Column(db.String(50), nullable=True)
    result_description = db.Column(db.String(255), nullable=True)
    callback_payload = db.Column(db.JSON, nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    payment = db.relationship("Payment", back_populates="provider_attempts")

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "checkout_request_id",
            name="uq_payment_attempt_provider_checkout",
        ),
        UniqueConstraint(
            "provider",
            "provider_transaction_id",
            name="uq_payment_attempt_provider_transaction",
        ),
        CheckConstraint("amount > 0", name="ck_payment_attempt_amount_positive"),
        CheckConstraint(
            "status IN ('initiated', 'pending', 'succeeded', 'failed', 'cancelled')",
            name="ck_payment_attempt_status",
        ),
        CheckConstraint(
            "status != 'succeeded' OR payment_id IS NOT NULL",
            name="ck_successful_attempt_has_payment",
        ),
    )


class PropertyPayBillConfiguration(db.Model):
    """Historical property-scoped Safaricom PayBill configuration."""

    __tablename__ = "property_paybill_configurations"

    id = db.Column(db.Integer, primary_key=True)
    property_id = db.Column(
        db.Integer,
        db.ForeignKey("properties.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    business_shortcode = db.Column(db.String(20), nullable=False)
    account_reference_type = db.Column(
        db.String(20), nullable=False, default="unit_number"
    )
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    property = db.relationship(
        "Property", back_populates="mpesa_paybill_configurations"
    )
    callback_transactions = db.relationship(
        "MpesaCallbackTransaction",
        back_populates="paybill_configuration",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint(
            "account_reference_type = 'unit_number'",
            name="ck_paybill_account_reference_type",
        ),
        UniqueConstraint(
            "business_shortcode",
            name="uq_property_paybill_shortcode",
        ),
        Index(
            "uq_paybill_active_property",
            "property_id",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )


class MpesaCallbackTransaction(db.Model):
    """Unverified Daraja callback inbox row; never a financial posting."""

    __tablename__ = "mpesa_callback_transactions"

    id = db.Column(db.Integer, primary_key=True)
    paybill_configuration_id = db.Column(
        db.Integer,
        db.ForeignKey(
            "property_paybill_configurations.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )
    provider = db.Column(db.String(30), nullable=False, default="safaricom")
    provider_transaction_id = db.Column(db.String(100), nullable=True)
    business_shortcode = db.Column(db.String(20), nullable=True)
    account_reference = db.Column(db.String(100), nullable=True)
    amount = db.Column(db.Numeric(12, 2), nullable=True)
    currency = db.Column(db.String(3), nullable=True, default="KES")
    provider_transaction_at = db.Column(db.DateTime(timezone=True), nullable=True)
    provider_metadata = db.Column("metadata", db.JSON, nullable=True)
    processing_status = db.Column(
        db.String(20), nullable=False, default="received"
    )
    property_id = db.Column(
        db.Integer,
        db.ForeignKey("properties.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    unit_id = db.Column(
        db.Integer,
        db.ForeignKey("units.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    lease_id = db.Column(
        db.Integer,
        db.ForeignKey("leases.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    exception_reason = db.Column(db.Text, nullable=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id", ondelete="RESTRICT"), nullable=True, index=True)
    verification_status = db.Column(db.String(20), nullable=False, default="unverified")
    audit_action = db.Column(db.String(50), nullable=True)
    received_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    processed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    paybill_configuration = db.relationship(
        "PropertyPayBillConfiguration",
        back_populates="callback_transactions",
    )
    property = db.relationship("Property", foreign_keys=[property_id])
    unit = db.relationship("Unit")
    lease = db.relationship("Lease")

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "provider_transaction_id",
            name="uq_mpesa_callback_provider_transaction",
        ),
        CheckConstraint(
            "processing_status IN ('received', 'matched', 'exception', 'processed', 'review', 'posted', 'rejected')",
            name="ck_mpesa_callback_processing_status",
        ),
        CheckConstraint(
            "amount IS NULL OR amount > 0",
            name="ck_mpesa_callback_amount_positive",
        ),
        CheckConstraint(
            "verification_status IN ('unverified', 'verified')",
            name="ck_mpesa_callback_verification_status",
        ),
        CheckConstraint(
            "currency IS NULL OR length(currency) = 3",
            name="ck_mpesa_callback_currency_length",
        ),
        Index(
            "ix_mpesa_callback_status_received",
            "processing_status",
            "received_at",
        ),
    )


class PasswordResetToken(db.Model):
    """Single-use, expiring password-reset token (stored hashed)."""

    __tablename__ = "password_reset_tokens"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    used_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    user = db.relationship("User")


class MessageLog(db.Model):
    """Record of a rent reminder / receipt message attempt."""

    __tablename__ = "message_logs"

    id = db.Column(db.Integer, primary_key=True)
    landlord_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id = db.Column(
        db.Integer,
        db.ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    channel = db.Column(db.String(20), nullable=False)  # whatsapp|sms|email
    template = db.Column(db.String(50), nullable=False)
    recipient = db.Column(db.String(120), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="queued")
    provider_message_id = db.Column(db.String(120), nullable=True)
    # Rendered message text persisted for outbox redelivery (M5).
    # NULL on legacy rows queued before this column existed.
    body = db.Column(db.Text, nullable=True)
    # Optional caller-supplied dedupe key (Scheduler Phase B1). NULL for
    # legacy/manual sends; unique when present so a key can be claimed
    # by exactly one row — see send_tenant_message().
    idempotency_key = db.Column(db.String(255), nullable=True, unique=True, index=True)
    error = db.Column(db.Text, nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    sent_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "channel IN ('whatsapp', 'sms', 'email')",
            name="ck_message_log_channel",
        ),
        CheckConstraint(
            "status IN ('queued', 'sent', 'failed', 'skipped')",
            name="ck_message_log_status",
        ),
    )


class AuditLog(db.Model):
    """Audit trail for money-affecting landlord actions."""

    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    landlord_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    actor_user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    action = db.Column(db.String(80), nullable=False)
    entity_type = db.Column(db.String(50), nullable=True)
    entity_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.JSON, nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


def record_audit(landlord_id, actor_user_id, action, entity_type=None, entity_id=None, details=None):
    """Append an audit row in the current transaction (caller commits)."""
    db.session.add(AuditLog(
        landlord_id=landlord_id,
        actor_user_id=actor_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
    ))


class TenantAccessToken(db.Model):
    """Single-purpose magic-link token for the tenant portal (stored hashed)."""

    __tablename__ = "tenant_access_tokens"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    landlord_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    revoked_at = db.Column(db.DateTime(timezone=True), nullable=True)
    last_used_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    tenant = db.relationship("Tenant")


class Deposit(db.Model):
    __tablename__ = "deposits"

    id = db.Column(db.Integer, primary_key=True)
    lease_id = db.Column(db.Integer, db.ForeignKey("leases.id", ondelete="RESTRICT"), nullable=False, index=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="held")
    received_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    lease = db.relationship("Lease")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_deposit_amount_positive"),
        CheckConstraint("status IN ('held', 'applied', 'refunded')", name="ck_deposit_status"),
    )


class Expense(db.Model):
    __tablename__ = "expenses"

    id = db.Column(db.Integer, primary_key=True)
    property_id = db.Column(db.Integer, db.ForeignKey("properties.id", ondelete="RESTRICT"), nullable=False, index=True)
    category = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(255), nullable=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    incurred_on = db.Column(db.Date, nullable=False)
    # M4.1: date the expense was actually paid (fully paid only; partial
    # payments are not modelled). NULL = payment date not recorded —
    # NOT proof the expense is unpaid (historical rows stay NULL).
    paid_on = db.Column(db.Date, nullable=True, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    property = db.relationship("Property")

    __table_args__ = (CheckConstraint("amount >= 0", name="ck_expense_amount_nonnegative"),)


class MaintenanceRequest(db.Model):
    __tablename__ = "maintenance_requests"

    id = db.Column(db.Integer, primary_key=True)
    property_id = db.Column(db.Integer, db.ForeignKey("properties.id", ondelete="RESTRICT"), nullable=False, index=True)
    unit_id = db.Column(db.Integer, db.ForeignKey("units.id", ondelete="RESTRICT"), nullable=True, index=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=True, index=True)
    title = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=True)
    priority = db.Column(db.String(20), nullable=False, default="normal")
    status = db.Column(db.String(20), nullable=False, default="open")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)

    property = db.relationship("Property")
    unit = db.relationship("Unit")
    tenant = db.relationship("Tenant")

    __table_args__ = (
        CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name="ck_maintenance_priority"),
        CheckConstraint("status IN ('open', 'in_progress', 'done', 'cancelled')", name="ck_maintenance_status"),
    )


class Subscription(db.Model):
    """NyumbaFlow's own per-unit subscription for one landlord."""

    __tablename__ = "subscriptions"

    id = db.Column(db.Integer, primary_key=True)
    landlord_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    status = db.Column(db.String(20), nullable=False, default="trial")
    price_per_unit = db.Column(db.Numeric(12, 2), nullable=False, default=50)
    trial_ends_at = db.Column(db.DateTime(timezone=True), nullable=True)
    current_period_end = db.Column(db.DateTime(timezone=True), nullable=True)
    # M7 lifecycle: cancel-at-period-end flag + when cancellation took effect
    cancel_at_period_end = db.Column(db.Boolean, nullable=False, default=False, server_default="false")
    cancelled_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        CheckConstraint("status IN ('trial', 'active', 'past_due', 'cancelled')", name="ck_subscription_status"),
        CheckConstraint("price_per_unit >= 0", name="ck_subscription_price_nonnegative"),
    )


class SubscriptionInvoice(db.Model):
    __tablename__ = "subscription_invoices"

    id = db.Column(db.Integer, primary_key=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False, index=True)
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    units_billed = db.Column(db.Integer, nullable=False)
    amount_due = db.Column(db.Numeric(12, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="open")
    due_date = db.Column(db.Date, nullable=False)
    paid_at = db.Column(db.DateTime(timezone=True), nullable=True)
    reference = db.Column(db.String(100), nullable=True)
    # M7: price snapshot at generation (NULL = pre-M7 invoice), the
    # printed PayBill account code, and how payment was evidenced.
    # payment_verified is True ONLY for Daraja-callback-verified
    # payments — manual reconciliation always stores False.
    price_per_unit = db.Column(db.Numeric(12, 2), nullable=True)
    payment_code = db.Column(db.String(32), nullable=True, unique=True, index=True)
    payment_method = db.Column(db.String(30), nullable=True)
    payment_verified = db.Column(db.Boolean, nullable=False, default=False, server_default="false")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    subscription = db.relationship("Subscription")

    __table_args__ = (
        UniqueConstraint("subscription_id", "period_start", "period_end", name="uq_subscription_invoice_period"),
        UniqueConstraint("reference", name="uq_subscription_invoice_reference"),
        CheckConstraint("status IN ('open', 'paid', 'void')", name="ck_subscription_invoice_status"),
        CheckConstraint("amount_due >= 0", name="ck_subscription_invoice_amount_nonnegative"),
        CheckConstraint("units_billed >= 0", name="ck_subscription_invoice_units_nonnegative"),
    )


class ScheduledJobRun(db.Model):
    """One execution occurrence of a scheduler job (Scheduler Phase B1).

    ``scheduled_for`` is the intended business-date occurrence; the unique
    (job_name, scheduled_for) constraint is the claim that prevents the
    same occurrence from being executed twice (restart/concurrency safe).
    Execution history only — no scheduling logic lives here.
    """

    __tablename__ = "scheduled_job_runs"

    id = db.Column(db.Integer, primary_key=True)
    job_name = db.Column(db.String(100), nullable=False, index=True)
    scheduled_for = db.Column(db.Date, nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default="running")
    started_at = db.Column(db.DateTime(timezone=True), nullable=True)
    finished_at = db.Column(db.DateTime(timezone=True), nullable=True)
    counts = db.Column(db.JSON, nullable=True)
    error = db.Column(db.Text, nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint(
            "job_name", "scheduled_for",
            name="uq_scheduled_job_run_occurrence",
        ),
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')",
            name="ck_scheduled_job_run_status",
        ),
        Index(
            "ix_scheduled_job_runs_status_started",
            "status", "started_at",
        ),
    )


class SubscriptionPaymentCallback(db.Model):
    """Verified-inbox row for NyumbaFlow's OWN platform PayBill (M7).

    Deliberately separate from landlord MpesaCallbackTransaction:
    platform subscription receipts must never allocate to rent invoices.
    A row here is provider evidence; activation happens on claim.
    """

    __tablename__ = "subscription_payment_callbacks"

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(30), nullable=False, default="safaricom")
    provider_transaction_id = db.Column(db.String(100), nullable=False)
    business_shortcode = db.Column(db.String(20), nullable=True)
    account_reference = db.Column(db.String(100), nullable=True)
    amount = db.Column(db.Numeric(12, 2), nullable=True)
    currency = db.Column(db.String(3), nullable=True, default="KES")
    subscription_invoice_id = db.Column(
        db.Integer, db.ForeignKey("subscription_invoices.id", ondelete="RESTRICT"),
        nullable=True, index=True,
    )
    status = db.Column(db.String(20), nullable=False, default="received")
    exception_reason = db.Column(db.Text, nullable=True)
    provider_metadata = db.Column("metadata", db.JSON, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    processed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    subscription_invoice = db.relationship("SubscriptionInvoice")

    __table_args__ = (
        UniqueConstraint("provider", "provider_transaction_id", name="uq_sub_callback_provider_txn"),
        CheckConstraint(
            "status IN ('received', 'matched', 'exception', 'processed', 'rejected')",
            name="ck_sub_callback_status",
        ),
        CheckConstraint("amount IS NULL OR amount > 0", name="ck_sub_callback_amount_positive"),
        Index("ix_sub_callback_status_created", "status", "created_at"),
    )
