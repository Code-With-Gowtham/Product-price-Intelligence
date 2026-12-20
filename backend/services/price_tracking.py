from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ..models import PriceAlert, PriceHistory, Product


def record_price_observations(db: Session, items: list[dict]) -> list[dict]:
    tracked_items = []
    for item in items:
        external_id = str(item.get("external_id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not external_id or not name:
            raise ValueError("A live product must include an external ID and name")

        product = db.query(Product).filter(Product.external_id == external_id).first()
        if product is None:
            product = Product(
                external_id=external_id,
                name=name,
                brand=item.get("brand"),
                category=item.get("category"),
                quantity=item.get("quantity"),
                image_url=item.get("image_url"),
            )
            db.add(product)
            db.flush()
        else:
            product.name = name
            product.brand = item.get("brand") or product.brand
            product.category = item.get("category") or product.category
            product.quantity = item.get("quantity") or product.quantity
            product.image_url = item.get("image_url") or product.image_url
            product.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

        tracked_item = {**item, "product_id": product.id}
        tracked_items.append(tracked_item)
        selling_price = item.get("selling_price")
        if selling_price is None:
            continue

        observed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add(PriceHistory(
            product_id=product.id,
            platform=str(item.get("platform") or "Unknown"),
            mrp=item.get("mrp"),
            selling_price=float(selling_price),
            delivery_fee=item.get("delivery_fee"),
            availability=str(item.get("availability") or "unknown"),
            observed_at=observed_at,
            source_url=item.get("url"),
        ))
        alerts = (
            db.query(PriceAlert)
            .filter(PriceAlert.product_id == product.id, PriceAlert.enabled.is_(True))
            .all()
        )
        for alert in alerts:
            if float(selling_price) <= alert.target_price:
                alert.enabled = False
                alert.last_triggered_at = observed_at
                alert.triggered_price = float(selling_price)

    db.commit()
    return tracked_items
