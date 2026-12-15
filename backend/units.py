from decimal import Decimal, InvalidOperation

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from authorization import get_current_landlord_id
from extensions import db
from pagination import page_fields, paginate
from models import Property, Unit


units_bp = Blueprint(
    "units",
    __name__,
    url_prefix="/api/properties/<int:property_id>/units",
)


def unit_to_dict(unit):
    """Convert a Unit model instance into a JSON-safe dictionary."""
    return {
        "id": unit.id,
        "property_id": unit.property_id,
        "unit_number": unit.unit_number,
        "bedrooms": unit.bedrooms,
        "monthly_rent": str(unit.monthly_rent),
        "is_active": unit.is_active,
    }


def get_owned_property(property_id, owner_id):
    """Return the property only if it belongs to the current landlord."""
    return Property.query.filter_by(
        id=property_id,
        owner_id=owner_id,
    ).first()


@units_bp.post("")
@jwt_required()
def create_unit(property_id):
    owner_id = get_current_landlord_id()
    if owner_id is None:
        return jsonify({
            "error": "An authenticated landlord account is required."
        }), 403

    property_obj = get_owned_property(property_id, owner_id)

    if property_obj is None:
        return jsonify({"error": "Property not found."}), 404

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be valid JSON."}), 400

    unit_number = data.get("unit_number")
    bedrooms = data.get("bedrooms", 1)
    monthly_rent = data.get("monthly_rent")

    if not isinstance(unit_number, str):
        return jsonify({"error": "Unit number must be a string."}), 400

    unit_number = unit_number.strip()

    if not unit_number or len(unit_number) > 50:
        return jsonify({
            "error": "Unit number is required and must be at most 50 characters."
        }), 400

    if isinstance(bedrooms, bool) or not isinstance(bedrooms, int):
        return jsonify({"error": "Bedrooms must be a whole number."}), 400

    if bedrooms < 0:
        return jsonify({"error": "Bedrooms cannot be negative."}), 400

    if monthly_rent is None or isinstance(monthly_rent, bool):
        return jsonify({"error": "Monthly rent is required."}), 400

    try:
        rent = Decimal(str(monthly_rent))
    except (InvalidOperation, ValueError):
        return jsonify({"error": "Monthly rent must be a valid number."}), 400

    if not rent.is_finite() or rent < 0:
        return jsonify({
            "error": "Monthly rent must be a finite, non-negative amount."
        }), 400

    if rent.as_tuple().exponent < -2:
        return jsonify({
            "error": "Monthly rent cannot have more than two decimal places."
        }), 400

    if rent > Decimal("9999999999.99"):
        return jsonify({"error": "Monthly rent is too large."}), 400

    unit = Unit(
        property_id=property_obj.id,
        unit_number=unit_number,
        bedrooms=bedrooms,
        monthly_rent=rent,
    )

    try:
        db.session.add(unit)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({
            "error": "A unit with this number already exists in this property."
        }), 409

    return jsonify({
        "message": "Unit created successfully.",
        "unit": unit_to_dict(unit),
    }), 201


@units_bp.get("")
@jwt_required()
def list_units(property_id):
    owner_id = get_current_landlord_id()
    if owner_id is None:
        return jsonify({
            "error": "An authenticated landlord account is required."
        }), 403

    property_obj = get_owned_property(property_id, owner_id)

    if property_obj is None:
        return jsonify({"error": "Property not found."}), 404

    query = (
        Unit.query
        .filter_by(property_id=property_obj.id)
        .order_by(Unit.unit_number.asc(), Unit.id.asc())
    )
    units, total, page, per_page = paginate(query, request.args)

    return jsonify({
        "units": [unit_to_dict(unit) for unit in units],
        **page_fields(total, page, per_page),
    }), 200


@units_bp.patch("/<int:unit_id>")
@jwt_required()
def update_unit(property_id, unit_id):
    from models import Lease
    owner_id = get_current_landlord_id()
    if owner_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    property_obj = get_owned_property(property_id, owner_id)
    if property_obj is None:
        return jsonify({"error": "Property not found."}), 404
    unit = Unit.query.filter_by(id=unit_id, property_id=property_obj.id).first()
    if unit is None:
        return jsonify({"error": "Unit not found."}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data or set(data) - {"unit_number", "bedrooms", "monthly_rent", "is_active"}:
        return jsonify({"error": "Provide unit_number, bedrooms, monthly_rent and/or is_active only."}), 400
    if "unit_number" in data:
        if not isinstance(data["unit_number"], str) or not data["unit_number"].strip() or len(data["unit_number"].strip()) > 50:
            return jsonify({"error": "Unit number is required and must be at most 50 characters."}), 400
        unit.unit_number = data["unit_number"].strip()
    if "bedrooms" in data:
        if isinstance(data["bedrooms"], bool) or not isinstance(data["bedrooms"], int) or data["bedrooms"] < 0:
            return jsonify({"error": "Bedrooms must be a whole non-negative number."}), 400
        unit.bedrooms = data["bedrooms"]
    if "monthly_rent" in data:
        if isinstance(data["monthly_rent"], bool) or data["monthly_rent"] is None:
            return jsonify({"error": "Monthly rent is required."}), 400
        try:
            rent = Decimal(str(data["monthly_rent"]))
        except (InvalidOperation, ValueError):
            return jsonify({"error": "Monthly rent must be a valid number."}), 400
        if not rent.is_finite() or rent < 0 or rent.as_tuple().exponent < -2 or rent > Decimal("9999999999.99"):
            return jsonify({"error": "Monthly rent must be a finite, non-negative amount with at most two decimal places."}), 400
        unit.monthly_rent = rent
    if "is_active" in data:
        if not isinstance(data["is_active"], bool):
            return jsonify({"error": "is_active must be a boolean."}), 400
        if data["is_active"] is False and Lease.query.filter_by(unit_id=unit.id, is_active=True).first() is not None:
            return jsonify({"error": "Cannot deactivate a unit with an active lease."}), 409
        unit.is_active = data["is_active"]
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "A unit with this number already exists in this property."}), 409
    return jsonify({"message": "Unit updated successfully.", "unit": unit_to_dict(unit)}), 200
