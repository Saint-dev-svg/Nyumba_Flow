"""Pagination helper (M8 Stage 7): ?page=&per_page= (per_page capped 100)."""


def parse_pagination(args):
    try:
        page = int(args.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = int(args.get("per_page", 100))
    except (TypeError, ValueError):
        per_page = 100
    return max(page, 1), min(max(per_page, 1), 100)


def paginate(query, args):
    """Return (items,total,page,per_page) for a SQLAlchemy query."""
    page, per_page = parse_pagination(args)
    total = query.order_by(None).count()
    items = query.limit(per_page).offset((page - 1) * per_page).all()
    return items, total, page, per_page


def page_fields(total, page, per_page):
    return {"count": total, "total": total, "page": page, "per_page": per_page}
