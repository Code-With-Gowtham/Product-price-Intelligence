"""Price check: is a store's discount as big as it looks, and is now a good time to buy?

A store works out its discount from the MRP it shows. NEXBUY measures the same price against the lowest MRP
it has recorded for that product (earlier readings of the listing, and other stores selling the same pack), so
a discount that only grew because the MRP went up is shown at its smaller, checked size.

Built only from the price_history table: it never calls the store API. When there is nothing to compare
with, the answer is "unchecked", never a guess. "Confirmed" only means that no lower MRP was found: it does not
say that anyone pays the MRP, so the highest price really recorded is given with it.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from sqlalchemy.orm import Session

from ..models import PriceHistory, Product
from ..utils.times import utc_iso
from .cities import seen_in
from .deals import section_for
from .price_tracking import is_buyable, is_current
from .product_matching import _FOOD_SECTIONS, _QTY_RE, _features, _head, _plain_words, _score, _stem
from .unit_price import _KITCHENWARE_RE

CHECK_DAYS = 90        # how far back earlier prices and MRPs are compared
SMALLER_BY = 3         # percentage points; a smaller difference is only rounding or a small MRP change
SAME_PRICE = 0.01      # prices within 1% count as the same price
MRP_RATIO = 1.5        # MRPs further apart than this are probably a single pack and a double pack
MATCH_SCORE = 85       # stricter than the search page (80): this makes a statement about a store's MRP
_INDIA = timedelta(hours=5, minutes=30)
# One model name covers many configurations here, so another store's MRP may be for a different one.
_NEVER_MATCHED = {"Laptops", "Mobiles"}


def _percent(price: float, mrp: float | None) -> int:
    return round((mrp - price) / mrp * 100) if mrp and mrp > price else 0


@lru_cache(maxsize=20_000)
def _match_info(name: str, brand: str | None, quantity: str | None, category: str | None) -> tuple[list[tuple], dict]:
    """(keys, features). Two listings must share a key before they are compared across stores: the same product
    words and pack size for groceries, the same model code for the rest. No brand or no key: never compared.
    Remembered, because reading every title again for each search takes longer than the rest of the check."""
    section = section_for(name, category)
    if not brand or section in _NEVER_MATCHED:
        return [], {}
    features = _features({"name": name, "brand": brand, "quantity": quantity})
    if section not in _FOOD_SECTIONS:
        return [("model", code) for code in features["models"]], features
    size = features["quantity"]
    if not size or size[1] not in ("g", "ml") or _KITCHENWARE_RE.search(name):
        return [], {}
    brand_words = set(_plain_words(brand))
    words = frozenset(_stem(word) for word in _plain_words(_QTY_RE.sub(" ", _head(name))) if word not in brand_words)
    return ([("food", words, size)] if len(words) > 1 else []), features


def _comparable(first: dict, second: dict) -> bool:
    if first["platform"] == second["platform"]:
        return False
    tops = sorted(row["mrp"] or row["price"] for row in (first, second))
    return tops[1] <= tops[0] * MRP_RATIO and _score(first["features"], second["features"]) >= MATCH_SCORE


def _same_product_elsewhere(rows: dict[int, dict]) -> dict[int, list[dict]]:
    """Each product's listings on other stores. When a store has two that fit, neither is used."""
    buckets = defaultdict(list)
    for row in rows.values():
        keys, row["features"] = _match_info(row["name"], row["brand"], row["quantity"], row["category"])
        for key in keys:
            buckets[key].append(row)
    found: dict[int, dict[int, dict]] = defaultdict(dict)
    for bucket in buckets.values():
        for index, first in enumerate(bucket):
            for second in bucket[index + 1:]:
                if _comparable(first, second):
                    found[first["product_id"]][second["product_id"]] = second
                    found[second["product_id"]][first["product_id"]] = first
    result = {}
    for product_id, others in found.items():
        stores = [other["platform"] for other in others.values()]
        result[product_id] = [other for other in others.values() if stores.count(other["platform"]) == 1]
    return result


def _discount(now: dict, history: list[dict], others: list[dict]) -> dict:
    price, mrp = now["price"], now["mrp"]
    claimed = _percent(price, mrp)
    # Another store's MRP counts only when that store sells below it: some stores repeat the price as the MRP.
    seen = [(row["mrp"], row["at"], None) for row in history if row["mrp"] and row is not now]
    seen += [(row["mrp"], row["at"], row["platform"]) for row in others if row["mrp"] and row["mrp"] > row["price"]]
    days = len({(row["at"] + _INDIA).date() for row in history})
    stores = {platform for _, _, platform in seen if platform}
    reply = {"claimed": claimed, "checked": None, "verdict": "none", "mrp": mrp, "lowest_mrp": None,
             "lowest_mrp_at": None, "lowest_mrp_platform": None, "days": days, "other_stores": len(stores),
             "highest_price": max(row["price"] for row in history)}
    if claimed < 1:
        return reply
    if days < 2 and not stores:
        return {**reply, "verdict": "unchecked"}
    low, at, platform = min(seen + [(mrp, now["at"], None)], key=lambda item: item[0])
    checked = _percent(price, low)
    if claimed - checked < SMALLER_BY:
        return {**reply, "checked": claimed, "verdict": "confirmed"}
    return {**reply, "checked": checked, "verdict": "smaller", "lowest_mrp": low, "lowest_mrp_at": utc_iso(at),
            "lowest_mrp_platform": platform}


def _advice(now: dict, history: list[dict], others: list[dict]) -> dict:
    """What the recorded prices say about buying now. It looks back only; it is not a forecast."""
    def reply(action, row=None):
        return {"action": action, "price": row["price"] if row else None, "at": utc_iso(row["at"]) if row else None,
                "platform": row["platform"] if row else None, "product_id": row["product_id"] if row else None,
                "difference": round(abs(now["price"] - row["price"]), 2) if row else None}

    if not is_current(now["at"]):
        return reply("stale")
    if not is_buyable(now["availability"]):
        return reply("out_of_stock")
    cheaper = min((row for row in others if is_buyable(row["availability"]) and is_current(row["at"])),
                  key=lambda row: row["price"], default=None)
    if cheaper and cheaper["price"] < now["price"] * (1 - SAME_PRICE):
        return reply("switch", cheaper)
    past = [row for row in history if is_buyable(row["availability"])]
    if len({(row["at"] + _INDIA).date() for row in past}) < 2:
        return reply("early")
    low, high = min(past, key=lambda row: row["price"]), max(past, key=lambda row: row["price"])
    if now["price"] > low["price"] * (1 + SAME_PRICE):
        return reply("wait", low)
    if high["price"] > now["price"] * (1 + SAME_PRICE):
        return reply("buy", high)
    return reply("steady")


def price_checks(db: Session, product_ids: set[int] | None = None, city: str | None = None) -> dict[int, dict]:
    """The price check of each product (all of them without product_ids), from prices that hold in this city.
    Demo products have none."""
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=CHECK_DAYS)
    rows = (
        db.query(PriceHistory.product_id, PriceHistory.platform, PriceHistory.mrp, PriceHistory.selling_price,
                 PriceHistory.availability, PriceHistory.observed_at, Product.name, Product.brand,
                 Product.quantity, Product.category)
        .join(Product, Product.id == PriceHistory.product_id)
        .filter(PriceHistory.observed_at >= since, PriceHistory.selling_price > 0, seen_in(city),
                ~Product.external_id.startswith("seed-"))
        .order_by(PriceHistory.observed_at, PriceHistory.id)
    )
    history: dict[int, list[dict]] = defaultdict(list)
    for product_id, platform, mrp, price, availability, at, name, brand, quantity, category in rows:
        history[product_id].append({
            "product_id": product_id, "platform": platform, "mrp": float(mrp) if mrp else None, "price": float(price),
            "availability": availability, "at": at, "name": name, "brand": brand, "quantity": quantity,
            "category": category})
    latest = {product_id: readings[-1] for product_id, readings in history.items()}
    elsewhere = _same_product_elsewhere({key: row for key, row in latest.items() if is_current(row["at"])})
    checks = {}
    for product_id in (latest if product_ids is None else product_ids & latest.keys()):
        now = latest[product_id]
        readings = [row for row in history[product_id] if row["platform"] == now["platform"]]
        others = elsewhere.get(product_id, [])
        checks[product_id] = {**_discount(now, readings, others), "advice": _advice(now, readings, others)}
    return checks


def add_price_checks(db: Session, items: list[dict], city: str | None = None) -> list[dict]:
    """Give each search result or deal its "check" (None when it has no recorded price)."""
    ids = {item["product_id"] for item in items if item.get("product_id")}
    checks = price_checks(db, ids, city) if ids else {}
    for item in items:
        item["check"] = checks.get(item.get("product_id"))
    return items


def build_check_summary(db: Session, examples: int = 3, city: str | None = None) -> dict:
    """For the home page: the discounts checked so far, and those that shrink most, from current in-stock prices."""
    checks = {product_id: check for product_id, check in price_checks(db, city=city).items()
              if check["claimed"] >= 1 and check["advice"]["action"] not in ("stale", "out_of_stock")}
    smaller = sorted((item for item in checks.items() if item[1]["verdict"] == "smaller"),
                     key=lambda item: (item[1]["checked"] - item[1]["claimed"], item[0]))
    products = {row.id: row for row in db.query(Product).filter(Product.id.in_([key for key, _ in smaller[:examples]]))}
    platforms = dict(
        db.query(PriceHistory.product_id, PriceHistory.platform)
        .filter(PriceHistory.product_id.in_(products)).order_by(PriceHistory.id))
    return {
        "discounts": len(checks),
        "checked": sum(check["verdict"] in ("confirmed", "smaller") for check in checks.values()),
        "smaller": len(smaller),
        "examples": [{"product_id": key, "name": products[key].name, "image_url": products[key].image_url,
                      "platform": platforms.get(key), **check} for key, check in smaller[:examples]],
    }
