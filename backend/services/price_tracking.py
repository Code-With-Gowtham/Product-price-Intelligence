from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ..config import DEFAULT_CITY
from ..models import PriceAlert, PriceHistory, Product
from .cities import LOCAL_STORES, seen_in, user_city

_UNBUYABLE = {"out_of_stock", "outofstock", "unavailable", "sold_out", "soldout", "not_available"}


# A recorded price older than this no longer counts as the current price (alerts, basket, comparison, deals).
PRICE_MAX_AGE_DAYS = 30


def is_current(observed_at: datetime | None) -> bool:
    """True when a price was recorded recently enough to stand for today's price."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return observed_at is not None and observed_at >= now - timedelta(days=PRICE_MAX_AGE_DAYS)


def is_buyable(availability: str | None) -> bool:
    """False only when the store says the item can't be bought; unknown stock still counts."""
    normalized = str(availability or "").strip().casefold().replace(" ", "_").replace("-", "_")
    return normalized not in _UNBUYABLE


def check_alerts_against_saved_prices(db: Session) -> int:
    """Trigger every enabled alert whose product's latest saved, buyable and recent price has reached the target.

    Uses prices already in the database, so it costs no store API credits; it lets alerts
    work while the nightly re-search is off. Sample (seed) products are left alone.
    Returns how many alerts were triggered.
    """
    alerts = (
        db.query(PriceAlert)
        .join(Product, Product.id == PriceAlert.product_id)
        .filter(PriceAlert.enabled.is_(True), ~Product.external_id.startswith("seed-"))
        .all()
    )
    triggered = 0
    for alert in alerts:
        latest = (
            db.query(PriceHistory)
            .filter(PriceHistory.product_id == alert.product_id, seen_in(user_city(db, alert.user_id)))
            .order_by(PriceHistory.observed_at.desc(), PriceHistory.id.desc())
            .first()
        )
        if latest is None or not is_buyable(latest.availability) or not is_current(latest.observed_at):
            continue
        if float(latest.selling_price) <= alert.target_price:
            alert.enabled = False
            alert.last_triggered_at = latest.observed_at
            alert.triggered_price = float(latest.selling_price)
            triggered += 1
    db.commit()
    return triggered


def record_price_observations(db: Session, items: list[dict], record_prices: bool = True,
                              city: str = DEFAULT_CITY) -> list[dict]:
    """Save the products and, when record_prices, one price observation each for city (and check alerts).

    record_prices is False for a cached reply: those prices were already recorded when first fetched,
    and saving them again would add fake observations with new timestamps.
    """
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

        if item.get("rating"):  # the rating and its count belong together: never keep an old count for a new rating
            product.rating, product.rating_count = item["rating"], item.get("rating_count")

        tracked_item = {**item, "product_id": product.id}
        tracked_items.append(tracked_item)
        selling_price = item.get("selling_price")
        if selling_price is None or not record_prices:
            continue

        observed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add(PriceHistory(
            product_id=product.id,
            platform=str(item.get("platform") or "Unknown"),
            city=city,
            mrp=item.get("mrp"),
            selling_price=float(selling_price),
            delivery_fee=item.get("delivery_fee"),
            availability=str(item.get("availability") or "unknown"),
            observed_at=observed_at,
            source_url=item.get("url"),
        ))
        if not is_buyable(item.get("availability")):
            continue  # a price nobody can buy at must not trigger an alert
        alerts = (
            db.query(PriceAlert)
            .filter(PriceAlert.product_id == product.id, PriceAlert.enabled.is_(True))
            .all()
        )
        for alert in alerts:
            if item.get("platform") in LOCAL_STORES and user_city(db, alert.user_id) != city:
                continue  # a Blinkit or Zepto price from another city is not one this shopper can get
            if float(selling_price) <= alert.target_price:
                alert.enabled = False
                alert.last_triggered_at = observed_at
                alert.triggered_price = float(selling_price)

    db.commit()
    return tracked_items
