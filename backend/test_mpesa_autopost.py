"""Phase 1.1: verification, exact-match auto-post, review queue."""
import uuid
from datetime import date, timedelta
from decimal import Decimal
import pytest
from flask_jwt_extended import create_access_token
from extensions import db
from models import Charge, Invoice, Lease, MpesaCallbackTransaction, Payment, PaymentAllocation, Property, PropertyPayBillConfiguration, Receipt, Tenant, Unit, User
from test_config import create_test_app
from test_mpesa import callback_payload

@pytest.fixture
def app(): return create_test_app()

@pytest.fixture
def ctx(app, ):
    with app.app_context():
        landlord = User(full_name="Auto Landlord", email=f"auto.{uuid.uuid4().hex}@example.com", role="landlord"); landlord.set_password("SecurePassword123!"); db.session.add(landlord); db.session.flush()
        prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi"); unit = None
        tenant = Tenant(owner_id=landlord.id, full_name="T", email=f"t.{uuid.uuid4().hex}@example.com"); db.session.add_all([prop, tenant]); db.session.flush(); unit = Unit(property_id=prop.id, unit_number="A1", bedrooms=1, monthly_rent="15000.00", is_active=True); db.session.add(unit); db.session.flush()
        lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date.today()-timedelta(days=30), monthly_rent="15000.00", is_active=True)
        conf = PropertyPayBillConfiguration(property_id=prop.id, business_shortcode=str(600000+ (uuid.uuid4().int%899999)), account_reference_type="unit_number", is_active=True)
        inv = Invoice(lease_id=None, period_start=date(2026,11,1), period_end=date(2026,11,30), due_date=date(2026,11,5), purpose="rent", status="issued")
        db.session.add_all([lease, conf]); db.session.flush(); inv.lease_id = lease.id; db.session.add(inv); db.session.flush()
        charge = Charge(invoice_id=inv.id, category="rent", description="Rent", amount="15000.00"); db.session.add(charge); db.session.commit()
        token = create_access_token(identity=str(landlord.id))
        yield {"app": app, "shortcode": conf.business_shortcode, "conf": conf.id, "tenant": tenant.id, "lease": lease.id, "charge": charge.id, "headers": {"Authorization": f"Bearer {token}"}}
        # cleanup not attempted via RESTRICT; test DB rows are unique per run

TXN_EXACT = f"QK-EXACT-{uuid.uuid4().hex[:10]}"
TXN_PARTIAL = f"QK-PARTIAL-{uuid.uuid4().hex[:10]}"
TXN_FORGED = f"QK-FORGED-{uuid.uuid4().hex[:10]}"
def post(ctx, payload, txn=None, **kw):
    with ctx["app"].test_client() as c:
        return c.post(f"/api/integrations/daraja/c2b/{ctx['conf']}/confirmation", json=callback_payload(transaction_id=txn, shortcode=ctx["shortcode"], **kw))

def test_forged_callback_rejected_and_not_inboxed(app, ctx):
    app.config["MPESA_ALLOW_UNVERIFIED_CALLBACKS"] = False
    app.config["DARAJA_CALLBACK_SHARED_SECRET"] = "s3cret"
    r = post(ctx, None, txn=TXN_FORGED)
    assert r.status_code == 403
    with app.app_context():
        assert MpesaCallbackTransaction.query.filter_by(provider_transaction_id=TXN_FORGED).count() == 0

def test_exact_match_autoposts_once(app, ctx):
    r = post(ctx, None, txn=TXN_EXACT); assert r.status_code == 200
    r2 = post(ctx, None, txn=TXN_EXACT); assert r2.status_code == 200
    with app.app_context():
        txn = MpesaCallbackTransaction.query.filter_by(provider_transaction_id=TXN_EXACT).one()
        assert txn.processing_status == "posted" and txn.payment_id
        assert Payment.query.filter_by(tenant_id=ctx["tenant"]).count() == 1
        assert PaymentAllocation.query.count() >= 1
        assert Receipt.query.join(Payment).filter(Payment.tenant_id == ctx["tenant"]).count() == 1

def test_partial_goes_to_review_then_landlord_allocates(app, ctx):
    r = post(ctx, None, txn=TXN_PARTIAL, amount="5000.00"); assert r.status_code == 200
    with app.app_context():
        txn = MpesaCallbackTransaction.query.filter_by(provider_transaction_id=TXN_PARTIAL).one()
        assert txn.processing_status == "review" and txn.payment_id is None
        tid = txn.id
    with app.test_client() as c:
        r = c.post(f"/api/mpesa/transactions/{tid}/allocate", headers={**ctx["headers"], "Idempotency-Key": "review-1"}, json={"allocations": [{"charge_id": ctx["charge"], "amount": "5000.00"}]})
    assert r.status_code == 200, r.get_json()
    with app.app_context():
        txn = db.session.get(MpesaCallbackTransaction, tid)
        assert txn.processing_status == "posted" and txn.payment_id
