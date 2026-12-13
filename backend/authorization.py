from datetime import datetime, timedelta, timezone

from flask_jwt_extended import get_jwt, get_jwt_identity

from extensions import db
from models import Subscription, User

GRACE_DAYS = 7


def subscription_allows(landlord_id):
    """NyumbaFlow subscription gate.

    No subscription row = implicit trial (allowed, so existing flows/tests
    are unaffected). Trial expiry, cancellation, or past-due beyond the
    grace window blocks access. Managers are gated via their landlord.
    """
    sub = Subscription.query.filter_by(landlord_id=landlord_id).first()
    if sub is None:
        return True
    now = datetime.now(timezone.utc)
    if sub.status == "trial":
        return sub.trial_ends_at is None or sub.trial_ends_at > now
    if sub.status == "active":
        # Active but period lapsed without payment -> treat as past due.
        if sub.current_period_end and sub.current_period_end < now - timedelta(days=GRACE_DAYS):
            return False
        return True
    if sub.status == "past_due":
        if sub.current_period_end is None:
            return False
        return sub.current_period_end + timedelta(days=GRACE_DAYS) > now
    return False  # cancelled


def get_current_user():
    try:
        user_id = int(get_jwt_identity())
    except (TypeError, ValueError):
        return None
    user = db.session.get(User, user_id)
    if user is None:
        return None
    if getattr(user, "is_active", True) is False:
        return None
    claims = get_jwt() or {}
    if "tv" in claims and int(claims["tv"]) != int(getattr(user, "token_version", 0) or 0):
        return None
    return user


def get_current_landlord_id():
    """Return the portfolio scope ID: the landlord, or a manager's landlord.

    Every domain endpoint filters by this ID, so managers transparently
    operate only within their landlord's portfolio.
    """
    user = get_current_user()
    if user is None:
        return None
    if user.role == "landlord":
        scope_id = user.id
    elif user.role == "manager" and user.landlord_id:
        scope_id = user.landlord_id
    else:
        return None
    if not subscription_allows(scope_id):
        return None
    return scope_id


def require_landlord_account():
    """For account-level actions (managers, subscription) only landlords count."""
    user = get_current_user()
    if user is None or user.role != "landlord":
        return None
    return user.id
