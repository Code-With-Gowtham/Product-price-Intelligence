"""Answer a search from prices already in the database, so it costs no store API credits."""
import re
from datetime import datetime, timedelta

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from ..config import DEFAULT_CITY
from ..models import ApiCall, PriceHistory, Product
from ..utils.times import utc_iso
from .cities import LOCAL_STORES, seen_in
from .quickcommerce import search_key

# Fewer matches than this and the saved prices are too thin to stand in for a live search.
# When a live search is not possible, even one saved price is shown.
MIN_SAVED_ITEMS = 4
MAX_SAVED_ITEMS = 200
# Rows read from the database before the whole-word check (a word inside another word is dropped then).
MAX_CANDIDATES = 2000


def _term_parts(token: str) -> list[str]:
    return [part for part in re.split(r"[^0-9a-z]+", token.casefold()) if part]


def query_terms(query: str) -> list[list[str]]:
    """Each search word as its parts: "T-shirt Polo" -> [["t", "shirt"], ["polo"]]. One-letter words are dropped."""
    terms, carry = [], []
    for token in query.split():
        parts = _term_parts(token)
        if len(parts) == 1 and len(parts[0]) == 1:
            carry += parts  # "T shirt": the lone letter joins the next word, as in "t-shirt"
            continue
        if parts:
            terms.append(carry + parts)
            carry = []
    return terms[:6]


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("es") and word[-3] in "sxz":
        return word[:-2]  # glasses -> glass, boxes -> box
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def term_pattern(parts: list[str]) -> re.Pattern:
    """A whole word, also when its parts are joined or hyphenated ("t-shirt", "t shirt", "tshirt"),
    and with or without a plural ending ("laptop" finds "Laptops")."""
    stem = [*parts[:-1], _singular(parts[-1])]
    body = r"[\s\-]?".join(re.escape(part) for part in stem)
    return re.compile(rf"(?<![0-9a-z]){body}(?:s|es)?(?![0-9a-z])", re.IGNORECASE)


def name_matches(name: str, patterns: list[re.Pattern]) -> bool:
    return all(pattern.search(name) for pattern in patterns)


def _latest_matches(db: Session, query: str, max_age_hours: int | None, where) -> list[tuple[Product, PriceHistory]]:
    """Real products named by every search word, each with its latest saved price among the prices where allows."""
    terms = query_terms(query)
    if not terms:
        return []
    patterns = [term_pattern(parts) for parts in terms]
    latest = db.query(PriceHistory.product_id, func.max(PriceHistory.id).label("last_id")).filter(where)
    if max_age_hours is not None:
        cutoff = datetime.utcnow() - timedelta(hours=max_age_hours)
        latest = latest.filter(PriceHistory.observed_at >= cutoff)
    latest = latest.group_by(PriceHistory.product_id).subquery()
    rows = (
        db.query(Product, PriceHistory)
        .join(latest, latest.c.product_id == Product.id)
        .join(PriceHistory, PriceHistory.id == latest.c.last_id)
        .filter(~Product.external_id.startswith("seed-"))
    )
    # A quick first cut in the database: the longest part of each word must appear somewhere in the name.
    for parts in terms:
        key = max((_singular(part) if part == parts[-1] else part for part in parts), key=len)
        rows = rows.filter(Product.name.ilike(f"%{key}%"))
    rows = rows.order_by(PriceHistory.observed_at.desc()).limit(MAX_CANDIDATES).all()
    return [(product, price) for product, price in rows if name_matches(product.name, patterns)][:MAX_SAVED_ITEMS]


def needs_first_city_search(db: Session, query: str, city: str, platforms: list[str], max_age_hours: int) -> bool:
    """True when Blinkit or Zepto sells this elsewhere but the shopper's city hasn't been asked yet.

    Without this, someone in a new city would only ever be shown the saved Amazon and Flipkart prices.
    """
    local = [platform for platform in platforms if platform in LOCAL_STORES]
    since = datetime.utcnow() - timedelta(hours=max_age_hours)
    if not local or db.query(ApiCall.id).filter(ApiCall.query == search_key(query)[:500], ApiCall.city == city,
                                                ApiCall.created_at >= since).first():
        return False
    in_local = PriceHistory.platform.in_(local)
    if _latest_matches(db, query, max_age_hours, and_(in_local, PriceHistory.city == city)):
        return False
    return bool(_latest_matches(db, query, None, and_(in_local, PriceHistory.city != city)))


def saved_search_items(db: Session, query: str, max_age_hours: int | None,
                       city: str = DEFAULT_CITY) -> tuple[list[dict], datetime | None]:
    """Real (non-sample) products whose name holds every search word as a whole word, with their latest saved
    price in this city.

    max_age_hours=None accepts prices of any age and any number of them (used when the stores can't be asked).
    Returns the items in the same shape as a live search, and when the newest of them was recorded.
    """
    rows = _latest_matches(db, query, max_age_hours, seen_in(city))
    if len(rows) < (1 if max_age_hours is None else MIN_SAVED_ITEMS):
        return [], None
    items = []
    for product, price in rows:
        items.append({
            "product_id": product.id,
            "external_id": product.external_id,
            "name": product.name,
            "brand": product.brand,
            "category": product.category,
            "quantity": product.quantity,
            "image_url": product.image_url,
            "rating": product.rating,
            "rating_count": product.rating_count,
            "platform": price.platform,
            "selling_price": price.selling_price,
            "mrp": price.mrp,
            "delivery_fee": price.delivery_fee,
            "availability": price.availability,
            "url": price.source_url,
            "last_updated": utc_iso(price.observed_at),
        })
    return items, max(price.observed_at for _, price in rows)
