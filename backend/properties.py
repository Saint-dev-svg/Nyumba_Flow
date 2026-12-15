
from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from authorization import get_current_landlord_id
from extensions import db
from pagination import page_fields, paginate
from models import Property, PropertyUtilitySettings


properties_bp = Blueprint(
    "properties",
    __name__,
    url_prefix="/api/properties",
)


def property_to_dict(property):
    """Convert a Property model instance into a JSON-safe dictionary."""
    return {
        "id": property.id,
        "name": property.name,
        "address": property.address,
        "created_at": property.created_at.isoformat(),
    }


@properties_bp.post("")
@jwt_required()
def create_property():
    owner_id = get_current_landlord_id()
    if owner_id is None:
        return jsonify({
            "error": "An authenticated landlord account is required."
        }), 403

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be valid JSON."}), 400

    name = data.get("name")
    address = data.get("address")

    if not isinstance(name, str) or not isinstance(address, str):
        return jsonify({"error": "Name and address must be strings."}), 400

    name = name.strip()
    address = address.strip()

    if not name or len(name) > 150:
        return jsonify({
            "error": "Property name is required and must be at most 150 characters."
        }), 400

    if not address or len(address) > 255:
        return jsonify({
            "error": "Property address is required and must be at most 255 characters."
        }), 400

    property = Property(
        owner_id=owner_id,
        name=name,
        address=address,
        utility_settings=PropertyUtilitySettings(
            water_rate="180.00",
            garbage_fee="300.00",
        ),
    )

    try:
        db.session.add(property)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({
            "error": "You already have a property with this name."
        }), 409

    return jsonify({
        "message": "Property created successfully.",
        "property": property_to_dict(property),
    }), 201


@properties_bp.get("")
@jwt_required()
def list_properties():
    owner_id = get_current_landlord_id()
    if owner_id is None:
        return jsonify({
            "error": "An authenticated landlord account is required."
        }), 403

    query = (
        Property.query
        .filter_by(owner_id=owner_id)
        .order_by(Property.created_at.desc(), Property.id.desc())
    )
    properties, total, page, per_page = paginate(query, request.args)

    return jsonify({
        "properties": [
            property_to_dict(property)
            for property in properties
        ],
        **page_fields(total, page, per_page),
    }), 200


@properties_bp.patch("/<int:property_id>")
@jwt_required()
def update_property(property_id):
    owner_id = get_current_landlord_id()
    if owner_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    property_obj = Property.query.filter_by(id=property_id, owner_id=owner_id).first()
    if property_obj is None:
        return jsonify({"error": "Property not found."}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data or set(data) - {"name", "address"}:
        return jsonify({"error": "Provide name and/or address only."}), 400
    if "name" in data:
        if not isinstance(data["name"], str) or not data["name"].strip() or len(data["name"].strip()) > 150:
            return jsonify({"error": "Property name is required and must be at most 150 characters."}), 400
        property_obj.name = data["name"].strip()
    if "address" in data:
        if not isinstance(data["address"], str) or not data["address"].strip() or len(data["address"].strip()) > 255:
            return jsonify({"error": "Property address is required and must be at most 255 characters."}), 400
        property_obj.address = data["address"].strip()
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "You already have a property with this name."}), 409
    return jsonify({"message": "Property updated successfully.", "property": property_to_dict(property_obj)}), 200
