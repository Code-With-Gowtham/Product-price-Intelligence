import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import PriceAlert, PriceHistory, Product, ProductInteraction, SearchHistory, User, UserPreference, Wishlist
from ..schemas import (AlertRequest, BasketRequest, ChatRequest, CompareRequest, NightlyRefreshUpdate,
                       RecommendationInteractionRequest, RoleUpdateRequest)
from ..scheduler.jobs import nightly_refresh_status, set_nightly_refresh
from ..routers.auth import get_city, get_current_user
from ..services.cities import seen_in
from ..services.price_tracking import PRICE_MAX_AGE_DAYS, is_buyable, is_current
from ..services.product_matching import match_products, split_with_match
from ..services.quickcommerce import PLATFORMS, credit_status
from ..services.recommendation_model import build_recommendations
from ..services.unit_price import unit_price
from ..utils.times import utc_iso

router = APIRouter(prefix="/api", tags=["application"])


@router.get("/recommendations")
def recommendations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    model_data = build_recommendations(db, user)
    return {
        "profile": {"age": user.age, "gender": user.gender},
        "personalized": bool(user.age is not None),
        **model_data,
        "disclaimer": "Suggestions use your age range and optional gender catalog preference, then learn from your signed-in searches and product clicks.",
        "privacy_notice": "Your history stays in your NEXBUY account, and you can clear it on your Account page.",
    }


@router.post("/recommendations/interactions", status_code=201)
def record_recommendation_interaction(
    payload: RecommendationInteractionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    product_name = payload.product_name.strip()
    platform = payload.platform.strip()
    if not product_name or not platform:
        raise HTTPException(status_code=422, detail="Product name and platform are required")
    brand = (payload.brand or "").strip()[:200] or None
    category = (payload.category or "").strip()[:200] or None
    db.add(ProductInteraction(
        user_id=user.id,
        search_query=payload.search_query.strip()[:500],
        product_name=product_name,
        brand=brand,
        category=category,
        platform=platform,
    ))
    db.commit()
    return {"recorded": True}


@router.get("/analytics/overview")
def analytics(db: Session = Depends(get_db)):
    return {
        "tracked_products": db.query(Product).count(),
        "supported_platforms": len(PLATFORMS),
        "price_observations": db.query(PriceHistory).count(),
        "searches": db.query(SearchHistory).count(),
    }


@router.get("/wishlist")
def get_wishlist(db: Session = Depends(get_db), user: User = Depends(get_current_user), city: str = Depends(get_city)):
    rows = (
        db.query(Wishlist, Product)
        .join(Product, Product.id == Wishlist.product_id)
        .filter(Wishlist.user_id == user.id)
        .all()
    )
    return {
        "items": [
            {
                "id": wishlist.id,
                "product_id": product.id,
                "name": product.name,
                "image_url": product.image_url,
                "is_sample": product.is_sample,
                "latest": _price_snapshot(_latest_observation(db, product.id, city)),
            }
            for wishlist, product in rows
        ]
    }


@router.post("/wishlist")
def add_wishlist(product_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not db.get(Product, product_id):
        raise HTTPException(404, "Product not found")
    existing = db.query(Wishlist).filter(Wishlist.user_id == user.id, Wishlist.product_id == product_id).first()
    if existing:
        return {"id": existing.id, "product_id": product_id}
    row = Wishlist(user_id=user.id, product_id=product_id)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:  # a double click saved it a moment ago: return that row
        db.rollback()
        row = db.query(Wishlist).filter(Wishlist.user_id == user.id, Wishlist.product_id == product_id).one()
        return {"id": row.id, "product_id": product_id}
    db.refresh(row)
    return {"id": row.id, "product_id": product_id}


@router.delete("/wishlist/{wishlist_id}")
def remove_wishlist(wishlist_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.query(Wishlist).filter(Wishlist.id == wishlist_id, Wishlist.user_id == user.id).first()
    if not row:
        raise HTTPException(404, "Wishlist item not found")
    db.delete(row)
    db.commit()
    return {"deleted": True}


@router.get("/alerts")
def get_alerts(db: Session = Depends(get_db), user: User = Depends(get_current_user), city: str = Depends(get_city)):
    rows = (
        db.query(PriceAlert, Product)
        .join(Product, Product.id == PriceAlert.product_id)
        .filter(PriceAlert.user_id == user.id)
        .order_by(PriceAlert.created_at.desc())
        .all()
    )
    return {
        "items": [
            {
                "id": alert.id,
                "product_id": product.id,
                "product_name": product.name,
                "image_url": product.image_url,
                "is_sample": product.is_sample,
                "latest": _price_snapshot(_latest_observation(db, product.id, city)),
                "target_price": alert.target_price,
                "enabled": alert.enabled,
                "triggered_at": utc_iso(alert.last_triggered_at),
                "triggered_price": alert.triggered_price,
            }
            for alert, product in rows
        ]
    }


@router.post("/alerts")
def add_alert(payload: AlertRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user),
              city: str = Depends(get_city)):
    product = db.get(Product, payload.product_id)
    if product is None:
        raise HTTPException(404, "Product not found")

    latest = _latest_observation(db, product.id, city)
    if latest and latest.selling_price and payload.target_price < latest.selling_price * MIN_TARGET_SHARE:
        lowest = latest.selling_price * MIN_TARGET_SHARE
        raise HTTPException(422, f"That target is far below the latest price we recorded (₹{latest.selling_price:,.2f}). "
                                 f"Choose ₹{lowest:,.2f} or more.")

    row = (
        db.query(PriceAlert)
        .filter(PriceAlert.user_id == user.id, PriceAlert.product_id == product.id)
        .order_by(PriceAlert.created_at.desc())
        .first()
    )
    if row is None:
        row = PriceAlert(user_id=user.id, product_id=product.id, target_price=payload.target_price)
        db.add(row)
    else:
        row.target_price = payload.target_price
        row.enabled = True
        row.last_triggered_at = None
        row.triggered_price = None
        row.seen = False  # a new target: tell the shopper again when it is reached

    if latest and is_buyable(latest.availability) and is_current(latest.observed_at) \
            and latest.selling_price <= payload.target_price:
        row.enabled = False
        row.last_triggered_at = latest.observed_at  # the day that price was seen, not the day the alert was set
        row.triggered_price = latest.selling_price
    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "product_id": row.product_id,
        "product_name": product.name,
        "target_price": row.target_price,
        "enabled": row.enabled,
        "triggered_at": utc_iso(row.last_triggered_at),
        "triggered_price": row.triggered_price,
    }


@router.delete("/alerts/{alert_id}")
def remove_alert(alert_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.query(PriceAlert).filter(PriceAlert.id == alert_id, PriceAlert.user_id == user.id).first()
    if not row:
        raise HTTPException(404, "Alert not found")
    db.delete(row)
    db.commit()
    return {"deleted": True}


MAX_NOTIFICATIONS = 10


@router.get("/notifications")
def get_notifications(db: Session = Depends(get_db), user: User = Depends(get_current_user), city: str = Depends(get_city)):
    """Reached price alerts for the bell in the header, newest first; unread counts the ones not opened yet."""
    reached = (
        db.query(PriceAlert, Product)
        .join(Product, Product.id == PriceAlert.product_id)
        .filter(PriceAlert.user_id == user.id, PriceAlert.enabled.is_(False), PriceAlert.last_triggered_at.isnot(None))
    )
    rows = (reached.order_by(PriceAlert.seen, PriceAlert.last_triggered_at.desc(), PriceAlert.id.desc())
            .limit(MAX_NOTIFICATIONS).all())
    items = []
    for alert, product in rows:
        latest = _latest_observation(db, product.id, city)
        items.append({
            "id": alert.id,
            "product_id": product.id,
            "product_name": product.name,
            "image_url": product.image_url,
            "target_price": alert.target_price,
            "price": alert.triggered_price,
            "platform": latest.platform if latest else None,
            "reached_at": utc_iso(alert.last_triggered_at),
            "new": not alert.seen,
        })
    return {"unread": reached.filter(PriceAlert.seen.is_(False)).count(), "items": items}


@router.post("/notifications/seen")
def mark_notifications_seen(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The shopper opened the bell: its reached alerts are no longer new."""
    marked = (
        db.query(PriceAlert)
        .filter(PriceAlert.user_id == user.id, PriceAlert.enabled.is_(False), PriceAlert.seen.is_(False))
        .update({PriceAlert.seen: True}, synchronize_session=False)
    )
    db.commit()
    return {"marked": marked}


def _with_brand(item: dict) -> str:
    """Some stores leave the brand out of the name ("Chakki Atta"): put it back for the reader."""
    brand = (item.get("brand") or "").strip()
    return f"{brand} {item['name']}" if brand and brand.lower() not in item["name"].lower() else item["name"]


# A target under a tenth of the latest price can never be reached by a real discount ("₹1 for a phone").
MIN_TARGET_SHARE = 0.1


def _price_snapshot(row: PriceHistory | None) -> dict | None:
    """The latest recorded price of a product, for the Watchlist and alert cards."""
    if row is None or not row.selling_price:
        return None
    return {
        "price": row.selling_price,
        "mrp": row.mrp if row.mrp and row.mrp > row.selling_price else None,
        "platform": row.platform,
        "in_stock": is_buyable(row.availability),
        "observed_at": utc_iso(row.observed_at),
    }


def _latest_observation(db: Session, product_id: int, city: str) -> PriceHistory | None:
    return (
        db.query(PriceHistory)
        .filter(PriceHistory.product_id == product_id, seen_in(city))
        .order_by(PriceHistory.observed_at.desc(), PriceHistory.id.desc())
        .first()
    )


@router.post("/compare/basket")
def compare_basket(payload: BasketRequest, db: Session = Depends(get_db), city: str = Depends(get_city)):
    """Total a basket per store from the latest recorded prices.

    Each line holds the ids of one product on different stores (from one search result group).
    A store's total is only "complete" when that store has a price for every line.
    """
    raw_lines = payload.lines or [[product_id] for product_id in payload.product_ids]
    raw_lines = [list(dict.fromkeys(line))[:10] for line in raw_lines if line]
    if not raw_lines:
        raise HTTPException(422, "Add at least one product to compare a basket.")

    lines = []
    for ids in raw_lines:
        offers = []
        for product_id in ids:
            product = db.get(Product, product_id)
            latest = _latest_observation(db, product_id, city) if product else None
            if product and latest and is_buyable(latest.availability) and is_current(latest.observed_at):  # one you can buy now
                offers.append({
                    "product_id": product.id,
                    "name": product.name,
                    "quantity": product.quantity,
                    "platform": latest.platform,
                    "price": latest.selling_price,
                    "mrp": latest.mrp if latest.mrp and latest.mrp > latest.selling_price else None,
                    "brand": product.brand or None,
                    "image_url": product.image_url,
                    "observed_at": utc_iso(latest.observed_at),
                    "url": latest.source_url,
                    "is_sample": product.is_sample,
                })
        offers.sort(key=lambda offer: offer["price"])
        first = db.get(Product, ids[0])
        lines.append({
            "product_ids": ids,
            "name": offers[0]["name"] if offers else (first.name if first else f"Product {ids[0]}"),
            "image_url": next((offer["image_url"] for offer in offers if offer["image_url"]), first.image_url if first else None),
            "offers": offers,
            "cheapest": offers[0] if offers else None,
        })

    stores = {}
    for index, line in enumerate(lines):
        for offer in line["offers"]:
            store = stores.setdefault(offer["platform"], {"platform": offer["platform"], "total": 0.0, "lines": set()})
            if index not in store["lines"]:  # one price per line per store: the cheapest, as offers are sorted
                store["lines"].add(index)
                store["total"] += offer["price"]
    store_totals = sorted(
        (
            {
                "platform": store["platform"],
                "total": round(store["total"], 2),
                "items_priced": len(store["lines"]),
                "complete": len(store["lines"]) == len(lines),
            }
            for store in stores.values()
        ),
        key=lambda store: (not store["complete"], store["total"]),
    )
    complete = [store for store in store_totals if store["complete"]]
    priced = [line for line in lines if line["cheapest"]]
    return {
        "count": len(lines),
        "lines": lines,
        "stores": store_totals,
        "best_single_store": complete[0] if complete else None,
        "cheapest_mix_total": round(sum(line["cheapest"]["price"] for line in priced), 2) if priced else None,
        "unpriced_lines": len(lines) - len(priced),
        "note": f"Totals use the latest price NEXBUY recorded for each listing in the last {PRICE_MAX_AGE_DAYS} days. "
                "Delivery fees are not included.",
    }


COMPARE_HISTORY_DAYS = PRICE_MAX_AGE_DAYS


def deal_score(price: float | None, mrp: float | None, low: float | None, high: float | None) -> int | None:
    """0-100: how good today's price is for this product, from recorded prices only.

    Up to 50 points for where today's price sits in its 30-day range (50 at the 30-day low),
    up to 35 for the discount off MRP (full marks at 70% off) and 15 when today's price is
    within 2% of the 30-day low. A price that hasn't moved has no range, so it gets a neutral 25
    and no low-price bonus. low and high must come from one store's listing: a gap between two
    stores is not a price drop. It says nothing about product quality.
    """
    if not price or price <= 0:
        return None
    moved = low is not None and high is not None and high > low
    position = (high - price) / (high - low) if moved else 0.5
    discount = (mrp - price) / mrp if mrp and mrp > price else 0.0
    near_low = moved and price <= low * 1.02
    score = 50 * max(0.0, min(position, 1.0)) + 35 * min(discount / 0.7, 1.0) + (15 if near_low else 0)
    return round(score)


@router.post("/compare/products")
def compare_products(payload: CompareRequest, db: Session = Depends(get_db), city: str = Depends(get_city)):
    """Side-by-side facts for 2-3 basket items, all from prices NEXBUY recorded (no store calls)."""
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=COMPARE_HISTORY_DAYS)
    items = []
    for raw_ids in payload.lines:
        ids = [product_id for product_id in dict.fromkeys(raw_ids) if product_id > 0][:10]
        products = [product for product in (db.get(Product, product_id) for product_id in ids) if product]
        if not products:
            raise HTTPException(404, "A product in this comparison no longer exists. Remove it from your basket.")
        offers, stores = [], []
        for product in products:
            latest = _latest_observation(db, product.id, city)
            if not latest or not is_current(latest.observed_at):
                continue
            buyable = is_buyable(latest.availability)
            stores.append({"platform": latest.platform, "price": latest.selling_price, "in_stock": buyable,
                           "url": latest.source_url})
            if buyable and latest.selling_price and latest.selling_price > 0:
                offers.append((latest, product))
        offers.sort(key=lambda pair: pair[0].selling_price)
        best, best_product = offers[0] if offers else (None, products[0])
        # The range of the listing being priced, from prices that could be bought: another store's price
        # is a different price, not a rise or a fall.
        seen = [row for row in db.query(PriceHistory).filter(PriceHistory.product_id == best_product.id,
                                                             PriceHistory.observed_at >= since, PriceHistory.selling_price > 0,
                                                             seen_in(city))
                if is_buyable(row.availability)]
        low = min((row.selling_price for row in seen), default=None)
        high = max((row.selling_price for row in seen), default=None)
        updated = max((row.observed_at for row in seen), default=None)
        price = best.selling_price if best else None
        mrp = best.mrp if best and best.mrp and best.mrp > best.selling_price else None
        unit = unit_price(price, best_product.quantity, best_product.name)
        items.append({
            "product_ids": ids,
            "product_id": best_product.id,
            "name": best_product.name,
            "brand": best_product.brand or None,
            "quantity": best_product.quantity,
            "image_url": best_product.image_url,
            "is_sample": any(product.is_sample for product in products),
            "price": price,
            "platform": best.platform if best else None,
            "url": best.source_url if best else None,
            "mrp": mrp,
            "discount_percent": round((mrp - price) / mrp * 100) if mrp else None,
            "lowest_30d": low,
            "highest_30d": high,
            "at_30d_low": bool(price and low and high > low and price <= low),
            "unit_price": {"value": unit[0], "unit": unit[1]} if unit else None,
            "stores": sorted(stores, key=lambda store: (not store["in_stock"], store["price"] or 0)),
            "in_stock_stores": sum(1 for store in stores if store["in_stock"]),
            "deal_score": deal_score(price, mrp, low, high),
            "updated_at": utc_iso(updated),
        })
    scored = [item for item in items if item["deal_score"] is not None]
    best_value = max(scored, key=lambda item: (item["deal_score"], -(item["price"] or 0))) if scored else None
    return {
        "count": len(items),
        "items": items,
        "best_value_index": items.index(best_value) if best_value else None,
        "history_days": COMPARE_HISTORY_DAYS,
        "note": "From prices NEXBUY recorded in the last 30 days. The deal score rates today’s price for each "
                "product (discount and 30-day range), not the product itself. The 30-day range is for the store shown.",
    }


_CHAT_STOP_WORDS = {
    "a", "an", "the", "is", "are", "was", "of", "for", "to", "in", "on", "at", "and", "or", "me", "my", "i",
    "what", "whats", "which", "where", "when", "how", "much", "many", "does", "do", "can", "you", "show",
    "find", "tell", "price", "prices", "cost", "costs", "cheapest", "cheap", "lowest", "best", "buy", "deal",
    "deals", "offer", "offers", "compare", "please", "about", "get", "it", "this", "that", "now", "today",
    "cheaper", "costlier", "than", "vs", "versus", "should", "store", "stores", "online", "better", "there",
    "have", "has", "any", "with", "under", "below", "less", "within", "upto", "up", "rs", "inr", "rupees", "want",
    "need", "looking", "some", "good", "from", "site", "app", "would", "could", "be", "shop", "rate", "rates",
    "costs", "cost", "lowest", "low", "available", "currently", "right", "between",
}
_CHAT_GREETINGS = {"hi", "hii", "hello", "hey", "heya", "namaste", "yo", "thanks", "thank", "thankyou", "ok", "okay",
                   "bye", "help", "hlo", "helo", "good", "morning", "evening", "afternoon", "there", "can", "you", "do",
                   "what", "how", "are", "work", "works", "use", "u"}
_CHAT_STORES = {"amazon": "Amazon", "flipkart": "Flipkart", "blinkit": "BlinkIt", "zepto": "Zepto"}
# "under 2000", "below ₹50k", "within 1.5 lakh". Not a budget: "Pro Max 256" (a model name), "under 5 kg" (a size).
_CHAT_BUDGET = re.compile(
    r"\b(?:under|below|less than|within|up ?to|(?<!pro )max|maximum)\s*(?:rs\.?|₹|inr)?\s*(\d[\d,]*(?:\.\d+)?)"
    r"(?:\s*(k|thousand|lakhs?|lacs?)\b|\b(?!\s*(?:gb|tb|kgs?|g|gms?|grams?|ml|l|ltrs?|lit(?:re|er)s?|inch(?:es)?|cm|mm|mah|mp|w|hz|pcs?|pieces?|%)(?![a-z])))",
    re.IGNORECASE)
_BUDGET_UNITS = {"k": 1_000, "thousand": 1_000, "lakh": 100_000, "lac": 100_000}
_CHAT_HELP = ("Hi! I answer from prices NEXBUY has recorded. Tell me a product, for example “milk” or “iPhone 17”, "
              "and I’ll show the lowest prices. You can also ask “is iPhone 17 cheaper on Amazon or Flipkart?” "
              "or “earbuds under 2000”.")


def _inr(value: float) -> str:
    """Indian digit grouping, as on the rest of the site: 130900 -> "1,30,900"."""
    whole = str(int(round(value)))
    if len(whole) <= 3:
        return whole
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join(([head] if head else []) + groups) + "," + tail


def _join_storage(text: str) -> str:
    """"256 GB" and "256GB" read as the same word."""
    return re.sub(r"(\d)\s+(gb|tb)\b", r"\1\2", text, flags=re.IGNORECASE)


def _chat_matches(product: Product, words: list[str]) -> int:
    """How many asked words the product names as whole words ("tea" is not in "steam")."""
    name_words = {_chat_stem(word) for word in re.findall(r"[a-z0-9]+", _join_storage(f"{product.name} {product.brand or ''}".lower()))}
    return sum(_chat_stem(word) in name_words for word in words)


def _chat_stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


@router.post("/ai/chat")
def ai_chat(payload: ChatRequest, db: Session = Depends(get_db), city: str = Depends(get_city)):
    """Answer from prices NEXBUY has actually recorded. It never estimates or invents a price."""
    message = payload.message.strip()
    budget_match = _CHAT_BUDGET.search(message)
    budget = None
    if budget_match:
        unit = (budget_match.group(2) or "").lower()
        budget = float(budget_match.group(1).replace(",", "")) * _BUDGET_UNITS.get(unit if unit == "k" else unit.rstrip("s"), 1)
    text = _CHAT_BUDGET.sub(" ", message) if budget_match else message
    tokens = re.findall(r"[a-z0-9]+", _join_storage(text.lower()))
    stores = [_CHAT_STORES[token] for token in dict.fromkeys(tokens) if token in _CHAT_STORES]
    words = [word for word in tokens
             if word not in _CHAT_STOP_WORDS and word not in _CHAT_STORES and len(word) > 1][:6]
    reply_base = {"products": [], "powered_by": "NEXBUY Price Intelligence"}
    if tokens and all(token in _CHAT_GREETINGS or token in _CHAT_STOP_WORDS for token in tokens) \
            and set(tokens) & (_CHAT_GREETINGS - _CHAT_STOP_WORDS):
        if set(tokens) & {"thanks", "thank", "thankyou"}:
            return {"reply": "You’re welcome! Ask me about another product any time.", **reply_base}
        if set(tokens) & {"bye"}:
            return {"reply": "Bye! Your searches and Watchlist will be here when you come back.", **reply_base}
        return {"reply": _CHAT_HELP, **reply_base}
    if not words:
        return {"reply": "Tell me a product, for example “milk” or “iPhone 17”, and I’ll show the lowest prices "
                         "NEXBUY has recorded for it.", **reply_base}

    candidates = (
        db.query(Product)
        .filter(or_(*[Product.name.ilike(f"%{word}%") for word in words], *[Product.brand.ilike(f"%{word}%") for word in words]))
        .limit(600)
        .all()
    )
    scored = [(product, _chat_matches(product, words)) for product in candidates]
    best_score = max((score for _, score in scored), default=0)
    listings = []
    for product, score in scored:
        if best_score == 0 or score < best_score:
            continue
        latest = _latest_observation(db, product.id, city)
        if not latest or not is_buyable(latest.availability) or not latest.selling_price:
            continue
        if stores and latest.platform not in stores:
            continue
        if budget is not None and latest.selling_price > budget:
            continue
        listings.append({
            "product_id": product.id, "name": product.name, "brand": product.brand, "quantity": product.quantity,
            "platform": latest.platform, "selling_price": latest.selling_price, "availability": latest.availability,
            "observed_at": utc_iso(latest.observed_at), "is_sample": product.is_sample,
        })
    topic = " ".join(words)
    # Accessories and other shelves ("Laptop Stand", "Milk Chocolate") are not the asked product.
    main, _related, exact = split_with_match(listings, topic)
    listings = main

    if len(stores) >= 2 and listings:
        reply = _store_comparison(listings, stores, topic)
        return {"reply": reply, "products": [_chat_product(item) for item in listings[:5]], "powered_by": reply_base["powered_by"]}

    products = [_chat_product(item) for item in listings]
    # "Cheapest" means best value: compare per kg / per litre when every pack size is known,
    # otherwise a 1 kg pack always "beats" a 5 kg one.
    units = {item["unit_price"][1] for item in products if item["unit_price"]}
    by_unit = bool(products) and all(item["unit_price"] for item in products) and len(units) == 1
    products.sort(key=lambda item: item["unit_price"][0] if by_unit else item["price"])
    products = products[:5]

    where = f" on {stores[0]}" if stores else ""
    limit_text = f" under ₹{_inr(budget)}" if budget is not None else ""
    if not products:
        reply = (
            f"I haven’t recorded any prices for “{topic}”{limit_text}{where} yet. Search for it on the Compare prices "
            "page and I’ll be able to answer from those offers."
        )
    else:
        lines = [
            f"• {_with_brand(item)}{' (' + item['quantity'] + ')' if item['quantity'] else ''}: ₹{_inr(item['price'])} on {item['platform']}"
            + (f" (₹{_inr(item['unit_price'][0])}/{item['unit_price'][1]})" if item["unit_price"] else "")
            + (" (sample data)" if item["is_sample"] else "")
            for item in products
        ]
        heading = f"{'Best value per ' + next(iter(units)) if by_unit else 'Lowest recorded prices'} for “{topic}”{limit_text}{where}:"
        if not exact:
            heading = f"I haven’t recorded “{topic}” itself yet. These products mention it:"
        reply = (
            heading + "\n" + "\n".join(lines)
            + "\nThese are the latest prices NEXBUY recorded. Prices change often, so check the store before you buy."
        )
    return {"reply": reply, "products": products, "powered_by": reply_base["powered_by"]}


def _chat_product(item: dict) -> dict:
    return {
        "product_id": item["product_id"], "name": item["name"], "brand": item["brand"], "quantity": item["quantity"],
        "platform": item["platform"], "price": item["selling_price"],
        "unit_price": unit_price(item["selling_price"], item["quantity"], item["name"]),
        "observed_at": item["observed_at"], "is_sample": item["is_sample"],
    }


def _store_comparison(listings: list[dict], stores: list[str], topic: str) -> str:
    """Compare the same product across the stores that were named, from recorded prices only."""
    pairs = []
    for group in match_products(listings):
        by_store = {}
        for offer in group["offers"]:
            if offer["platform"] in stores and offer["platform"] not in by_store:
                by_store[offer["platform"]] = offer
        if len(by_store) >= 2:
            pairs.append((group["representative"], by_store))
    names = " and ".join(stores) if len(stores) == 2 else ", ".join(stores[:-1]) + " and " + stores[-1]
    footer = "\nThese are the latest prices NEXBUY recorded. Prices change often, so check the store before you buy."
    if not pairs:
        lines = []
        for store in stores:
            offers = sorted((item for item in listings if item["platform"] == store), key=lambda item: item["selling_price"])
            lines.append(f"• {store}: " + (f"{_with_brand(offers[0])} at ₹{_inr(offers[0]['selling_price'])}" if offers
                                           else "no price recorded"))
        return (f"I haven’t recorded the same “{topic}” product on {names}, so I can’t compare them directly. "
                "The cheapest I recorded on each:\n" + "\n".join(lines) + footer)
    wins: dict[str, int] = {}
    lines = []
    for representative, by_store in pairs[:5]:
        ordered = sorted(by_store.values(), key=lambda offer: offer["selling_price"])
        cheapest, dearest = ordered[0], ordered[-1]
        gap = dearest["selling_price"] - cheapest["selling_price"]
        prices = ", ".join(f"₹{_inr(offer['selling_price'])} on {offer['platform']}" for offer in ordered)
        verdict = f"{cheapest['platform']} is ₹{_inr(gap)} cheaper" if gap > 0 else "the same price"
        if gap > 0:
            wins[cheapest["platform"]] = wins.get(cheapest["platform"], 0) + 1
        lines.append(f"• {_with_brand(representative)}: {prices} ({verdict})")
    summary = ""
    if wins:
        leader = max(wins, key=wins.get)
        summary = f"{leader} was cheaper for {wins[leader]} of {min(len(pairs), 5)} matching products.\n"
    return f"Same “{topic}” products on {names}:\n" + summary + "\n".join(lines) + footer


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Administrator access required")
    return user


def _admin_user_row(db: Session, row: User) -> dict:
    return {
        "id": row.id, "name": row.name, "email": row.email, "role": row.role,
        "created_at": utc_iso(row.created_at),
        "watchlist_items": db.query(Wishlist).filter(Wishlist.user_id == row.id).count(),
        "alerts": db.query(PriceAlert).filter(PriceAlert.user_id == row.id).count(),
    }


def _managed_user(db: Session, user_id: int, admin: User, action: str) -> User:
    if user_id == admin.id:
        raise HTTPException(400, f"You can’t {action} your own account here.")
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "Account not found")
    return target


def _ensure_another_admin(db: Session, target: User) -> None:
    if target.role == "admin" and db.query(User).filter(User.role == "admin", User.id != target.id).count() == 0:
        raise HTTPException(409, "NEXBUY needs at least one administrator.")


@router.get("/admin/users")
def admin_users(q: str = "", offset: int = 0, limit: int = 25,
                db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    offset, limit = max(offset, 0), min(max(limit, 1), 100)
    query = db.query(User)
    term = q.strip()[:120]
    if term:
        like = f"%{term.lower()}%"
        query = query.filter(or_(func.lower(User.name).like(like), func.lower(User.email).like(like)))
    total = query.count()
    rows = query.order_by(User.created_at.desc(), User.id.desc()).offset(offset).limit(limit).all()
    return {"total": total, "offset": offset, "limit": limit, "me": admin.id,
            "users": [_admin_user_row(db, row) for row in rows]}


@router.patch("/admin/users/{user_id}")
def admin_set_role(user_id: int, payload: RoleUpdateRequest,
                   db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    target = _managed_user(db, user_id, admin, "change the role of")
    if payload.role != "admin":
        _ensure_another_admin(db, target)
    target.role = payload.role
    db.commit()
    return _admin_user_row(db, target)


@router.delete("/admin/users/{user_id}")
def admin_delete_user(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    target = _managed_user(db, user_id, admin, "delete")
    _ensure_another_admin(db, target)
    # Done row by row as well as by the database's ON DELETE rules, so SQLite
    # (which ignores foreign keys unless told otherwise) ends up the same.
    db.query(Wishlist).filter(Wishlist.user_id == target.id).delete(synchronize_session=False)
    db.query(PriceAlert).filter(PriceAlert.user_id == target.id).delete(synchronize_session=False)
    db.query(ProductInteraction).filter(ProductInteraction.user_id == target.id).delete(synchronize_session=False)
    db.query(UserPreference).filter(UserPreference.user_id == target.id).delete(synchronize_session=False)
    db.query(SearchHistory).filter(SearchHistory.user_id == target.id).update({SearchHistory.user_id: None}, synchronize_session=False)
    db.delete(target)
    db.commit()
    return {"deleted": user_id}


@router.get("/admin/dashboard")
def admin_dashboard(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    recent_users = db.query(User).order_by(User.created_at.desc(), User.id.desc()).limit(10).all()
    top_searches = (
        db.query(func.lower(SearchHistory.query).label("query"), func.count(SearchHistory.id).label("count"))
        .group_by(func.lower(SearchHistory.query))
        .order_by(func.count(SearchHistory.id).desc())
        .limit(8)
        .all()
    )
    return {
        "users": db.query(User).count(),
        "admins": db.query(User).filter(User.role == "admin").count(),
        "products": db.query(Product).count(),
        "price_observations": db.query(PriceHistory).count(),
        "searches": db.query(SearchHistory).count(),
        "watchlist_items": db.query(Wishlist).count(),
        "active_alerts": db.query(PriceAlert).filter(PriceAlert.enabled.is_(True)).count(),
        "triggered_alerts": db.query(PriceAlert).filter(PriceAlert.last_triggered_at.isnot(None)).count(),
        "recent_users": [
            {"id": row.id, "name": row.name, "email": row.email, "role": row.role,
             "created_at": utc_iso(row.created_at)}
            for row in recent_users
        ],
        "top_searches": [{"query": query, "count": count} for query, count in top_searches],
        "api_credits": credit_status(db),
        "nightly_refresh": nightly_refresh_status(db),
    }


@router.patch("/admin/nightly-refresh")
def admin_nightly_refresh(payload: NightlyRefreshUpdate,
                          db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """Switch the midnight price refresh on or off; it spends store API credits when on."""
    return set_nightly_refresh(db, payload.enabled)
