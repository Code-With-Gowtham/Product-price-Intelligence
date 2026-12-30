import logging
from threading import Lock
from time import monotonic
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import PriceHistory, Product, SearchHistory, User
from .auth import get_city, get_optional_current_user
from ..services.cities import coordinates, find_city, seen_in, suggest_cities
from ..services.product_matching import match_products, split_with_match
from ..services.deals import MAX_DEALS, build_deals, top_deal
from ..services.price_tracking import record_price_observations
from ..services.quickcommerce import (PLATFORMS, CreditGuardError, QuickCommerceError, SignInRequiredError, group_search,
                                      next_live_refresh)
from ..services.saved_search import needs_first_city_search, saved_search_items
from ..services.price_check import add_price_checks, build_check_summary, price_checks
from ..services.unit_price import add_unit_prices
from ..services.value_score import add_value_scores
from ..utils.times import utc_iso

router = APIRouter(prefix="/api", tags=["products"])
logger = logging.getLogger(__name__)


PAUSED_MESSAGE = "Live prices are paused for now."


_REMEMBER_SECONDS = 300
_remembered: WeakKeyDictionary = WeakKeyDictionary()  # database engine -> {(name, city): (time, state, result)}
_remember_lock = Lock()


def _remember(db: Session, name: str, city: str, build):
    """The home page parts read every recorded price, but change only when a price or product is saved. The last
    result is reused for five minutes, unless something was saved since. One request at a time works it out."""
    # Read before waiting: whoever holds the lock then already has its database connection.
    state = (tuple(db.query(func.count(PriceHistory.id), func.max(PriceHistory.id),
                            func.max(PriceHistory.observed_at)).one()),
             tuple(db.query(func.count(Product.id), func.max(Product.id)).one()))
    with _remember_lock:
        kept = _remembered.setdefault(db.get_bind(), {})
        found = kept.get((name, city))
        if found and found[1] == state and monotonic() - found[0] < _REMEMBER_SECONDS:
            return found[2]
        result = build()
        if len(kept) >= 50:
            kept.clear()
        kept[(name, city)] = (monotonic(), state, result)
        return result


@router.get("/platforms")
def platforms():
    return {"platforms": PLATFORMS}


@router.get("/cities")
def look_up_city(q: str = Query(min_length=1, max_length=120)):
    """Check a typed city name; an unknown one gets the closest names instead."""
    city = find_city(q)
    return {
        "city": {"label": city.label, "name": city.name, "state": city.state} if city else None,
        "suggestions": [] if city else [{"label": near.label, "name": near.name, "state": near.state}
                                        for near in suggest_cities(q)],
    }


@router.get("/deals")
def deals(db: Session = Depends(get_db), city: str = Depends(get_city)):
    """Biggest discounts among prices already recorded; never calls the store API."""
    return {**build_deals(db, city), "city": city}


@router.get("/deals/top")
def deal_of_the_moment(db: Session = Depends(get_db), city: str = Depends(get_city)):
    """One deal for the home page, without sending the whole list."""
    def build():
        found = build_deals(db, city)
        return {"deal": top_deal(found["deals"]), "count": found["count"], "more": found["count"] >= MAX_DEALS}

    return _remember(db, "top deal", city, build)


@router.get("/price-check")
def price_check_summary(db: Session = Depends(get_db), city: str = Depends(get_city)):
    """How many store discounts NEXBUY could check, and the clearest ones that are smaller than they look."""
    return _remember(db, "price check", city, lambda: build_check_summary(db, city=city))


@router.get("/products/search")
async def search_products(
    q: str = Query(min_length=1, max_length=200),
    platforms: str = ",".join(PLATFORMS),
    limit: int = Query(default=30, ge=1, le=500),
    page: int = Query(default=1, ge=1, le=50),
    live: bool = False,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_current_user),
    city: str = Depends(get_city),
):
    """Saved prices answer first (no API credits); live=true asks the stores, within the credit guard.
    Guests only ever get saved prices.
    The stores are asked in the shopper's own city, once: no other city is searched."""
    query = " ".join(q.split())
    if not query:
        raise HTTPException(status_code=422, detail="Enter a product name to search.")
    allowed = {name.lower(): name for name in PLATFORMS}
    platform_names = [allowed[value.strip().lower()] for value in platforms.split(",") if value.strip().lower() in allowed]
    if not platform_names:
        raise HTTPException(status_code=422, detail=f"Choose at least one store: {', '.join(PLATFORMS)}.")
    def live_info():
        after = next_live_refresh(db, query, city)
        return {"live_refresh_after": utc_iso(after),
                "live_needs_sign_in": user is None, "city": city}

    def saved_reply(max_age_hours, paused_reason=None):
        items, saved_at = saved_search_items(db, query, max_age_hours, city)
        if not items:
            return None
        items = add_unit_prices([item for item in items if item["platform"] in platform_names])
        add_price_checks(db, items, city)
        db.add(SearchHistory(user_id=user.id if user else None, query=query, result_count=len(items)))
        db.commit()
        main_items, related_items, exact = split_with_match(items, query)
        add_value_scores(main_items)
        add_value_scores(related_items)
        return {
            "query": query,
            "count": len(items),
            "groups": match_products(main_items),
            "related_groups": match_products(related_items),
            "related_count": len(related_items),
            "exact_match": exact,
            "items": items,
            "source": "saved",
            "saved_at": utc_iso(saved_at),
            "live_paused": paused_reason,
            **live_info(),
        }

    max_age = settings.saved_results_max_age_hours
    if not live and settings.saved_results_first and page == 1 \
            and not (user and needs_first_city_search(db, query, city, platform_names, max_age)):
        reply = saved_reply(max_age)
        if reply:
            return reply
    if live:
        # "Get live prices" spends credits: signed-in shoppers only, and once per search per cooldown.
        if user is None:
            raise HTTPException(status_code=403, detail="Sign in to get live prices.")
        if next_live_refresh(db, query, city):
            reply = saved_reply(None)
            if reply:
                return reply
            live = False  # nothing saved to show: the day's saved store reply is used instead
    try:
        extra = {"fresh": True} if live else {}
        if user is None:
            extra["saved_only"] = True  # only signed-in shoppers can use store API credits
        result = await group_search(db, query, *coordinates(city), platform_names, None, limit, page, city=city, **extra)
    except SignInRequiredError:
        reply = saved_reply(None)  # prices of any age are better than none
        if reply:
            return reply
        return {
            "query": query, "count": 0, "groups": [], "related_groups": [], "related_count": 0, "exact_match": False, "items": [],
            "source": "sign_in", "saved_at": None, "live_paused": None,
            "notice": "We haven’t saved prices for this product yet. Sign in for free and NEXBUY will check the stores for you.",
            **live_info(),
        }
    except CreditGuardError as exc:
        # The credit details are for the admin dashboard and the log; shoppers get a plain message.
        logger.warning("Live search refused by the credit guard: %s", exc)
        reply = saved_reply(None, PAUSED_MESSAGE)
        if reply:
            return reply
        return {
            "query": query, "count": 0, "groups": [], "related_groups": [], "related_count": 0, "exact_match": False, "items": [],
            "source": "unavailable", "saved_at": None, "live_paused": PAUSED_MESSAGE,
            "notice": "We haven’t recorded prices for this product yet, and new store searches are paused for now. "
                      "Try another product name, or check back later.",
            **live_info(),
        }
    except QuickCommerceError as exc:
        logger.warning("Product search unavailable: %s", exc)
        reply = None if live else saved_reply(None)  # a failed "Get live prices" keeps the results already on screen
        if reply:
            return reply
        raise HTTPException(status_code=503, detail="Price search is not available right now. Please try again later.")
    except Exception:
        logger.exception("Product search failed")
        reply = None if live else saved_reply(None)
        if reply:
            return reply
        raise HTTPException(status_code=502, detail="The stores could not be reached. Please try again in a moment.")

    tracked_items = add_unit_prices(record_price_observations(db, result["items"], not result.get("cached"), city))
    add_price_checks(db, tracked_items, city)
    db.add(SearchHistory(user_id=user.id if user else None, query=query, result_count=result["count"]))
    db.commit()
    main_items, related_items, exact = split_with_match(tracked_items, query)
    add_value_scores(main_items)
    add_value_scores(related_items)
    return {
        "query": query,
        "count": len(tracked_items),
        "groups": match_products(main_items),
        "related_groups": match_products(related_items),
        "related_count": len(related_items),
        "exact_match": exact,
        "items": tracked_items,
        "source": "cached" if result.get("cached") else "live",
        "saved_at": result.get("fetched_at") if result.get("cached") else None,
        "live_paused": None,
        **live_info(),
    }


@router.get("/products")
def list_tracked_products(
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    city: str = Depends(get_city),
):
    """Products that have recorded prices, newest first: used to pick a product on the price history page."""
    stats = (
        db.query(
            PriceHistory.product_id.label("product_id"),
            func.count(PriceHistory.id).label("observations"),
            func.max(PriceHistory.observed_at).label("last_seen"),
            func.min(PriceHistory.selling_price).label("lowest_price"),
        )
        .filter(seen_in(city))
        .group_by(PriceHistory.product_id)
        .subquery()
    )
    rows = db.query(Product, stats.c.observations, stats.c.last_seen, stats.c.lowest_price).join(
        stats, stats.c.product_id == Product.id
    )
    for word in q.split()[:6]:
        rows = rows.filter(Product.name.ilike(f"%{word}%"))
    total = rows.count()
    page = rows.order_by(stats.c.last_seen.desc(), Product.id.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [
            {
                "id": product.id,
                "name": product.name,
                "brand": product.brand,
                "quantity": product.quantity,
                "image_url": product.image_url,
                "is_sample": product.is_sample,
                "observations": observations,
                "lowest_price": lowest_price,
                "last_seen": utc_iso(last_seen),
            }
            for product, observations, last_seen, lowest_price in page
        ],
    }


@router.get("/products/{product_id}")
def get_product(product_id: int, db: Session = Depends(get_db), city: str = Depends(get_city)):
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    history = (
        db.query(PriceHistory)
        .filter(PriceHistory.product_id == product_id, seen_in(city))
        .order_by(PriceHistory.observed_at.asc(), PriceHistory.id.asc())
        .all()
    )
    observations = [
        {"observed_at": utc_iso(row.observed_at), "platform": row.platform,
         "selling_price": row.selling_price, "mrp": row.mrp, "availability": row.availability}
        for row in history
    ]
    return {
        "id": product.id,
        "name": product.name,
        "brand": product.brand,
        "category": product.category,
        "quantity": product.quantity,
        "image_url": product.image_url,
        "is_sample": product.is_sample,
        "history": observations,
        "check": price_checks(db, {product.id}, city).get(product.id),
        "city": city,
    }
