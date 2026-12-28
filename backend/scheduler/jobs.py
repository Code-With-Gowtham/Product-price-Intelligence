import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..database import SessionLocal
from ..models import ApiCall, AppSetting, PriceAlert, Product, SearchHistory, User, Wishlist
from ..services.cities import coordinates, user_city
from ..services.price_tracking import check_alerts_against_saved_prices, record_price_observations
from ..services.quickcommerce import CreditGuardError, QuickCommerceError, group_search, next_live_refresh, purge_expired_cache, search_key


logger = logging.getLogger(__name__)
_HISTORY_LOOKBACK_DAYS = 30
_MAX_DAILY_QUERIES = 100
_PLATFORMS = ["Amazon", "Flipkart", "BlinkIt", "Zepto"]
# Demo products from backend/seed.py are never refreshed: they would spend real API quota every night.
SEED_EXTERNAL_ID_PREFIX = "seed-"
SEED_EMAIL_DOMAIN = "@demo.nexbuy.example"


NIGHTLY_REFRESH_KEY = "nightly_refresh_enabled"


def nightly_refresh_status(db: Session) -> dict:
    """Whether the midnight refresh runs: the admin's switch if set, otherwise NIGHTLY_REFRESH_ENABLED."""
    row = db.get(AppSetting, NIGHTLY_REFRESH_KEY)
    enabled = row.value == "true" if row else settings.nightly_refresh_enabled
    max_queries = max(0, settings.nightly_refresh_max_queries)
    return {
        "enabled": enabled,
        "max_queries": max_queries,
        "max_credits": max_queries * len(_PLATFORMS),
        "set_by": "admin" if row else "env",
    }


def set_nightly_refresh(db: Session, enabled: bool) -> dict:
    row = db.get(AppSetting, NIGHTLY_REFRESH_KEY)
    if row is None:
        db.add(AppSetting(key=NIGHTLY_REFRESH_KEY, value="true" if enabled else "false"))
    else:
        row.value = "true" if enabled else "false"
    db.commit()
    return nightly_refresh_status(db)


def _add_query(queries: dict[tuple[str, str], str], query: str | None, city: str) -> None:
    if not query or len(queries) >= _MAX_DAILY_QUERIES:
        return
    cleaned = " ".join(query.split())
    if cleaned:
        queries.setdefault((cleaned.casefold(), city), cleaned)


def collect_daily_queries(db: Session) -> list[str]:
    """Searches worth repeating at night: products with an alert or on a Watchlist first, then recent searches."""
    names: dict[str, str] = {}
    for query, _city in _daily_queries(db)[0]:
        names.setdefault(query.casefold(), query)
    return list(names.values())


def _daily_queries(db: Session) -> tuple[list[tuple[str, str]], int]:
    """The searches, each with the city of the shopper who wants it, and how many of them (at the start of the
    list) are watched products."""
    queries: dict[tuple[str, str], str] = {}
    cities: dict[int, str] = {}

    def add(name: str | None, user_id: int) -> None:
        if user_id not in cities:
            cities[user_id] = user_city(db, user_id)
        _add_query(queries, name, cities[user_id])

    not_seed = ~Product.external_id.startswith(SEED_EXTERNAL_ID_PREFIX)
    real_user = ~User.email.endswith(SEED_EMAIL_DOMAIN)  # a demo account watching a live product is still demo data
    alert_products = (
        db.query(Product.name, PriceAlert.user_id)
        .join(PriceAlert, PriceAlert.product_id == Product.id)
        .join(User, User.id == PriceAlert.user_id)
        .filter(PriceAlert.enabled.is_(True), not_seed, real_user)
        .distinct()
        .all()
    )
    wishlist_products = (
        db.query(Product.name, Wishlist.user_id)
        .join(Wishlist, Wishlist.product_id == Product.id)
        .join(User, User.id == Wishlist.user_id)
        .filter(not_seed, real_user)
        .distinct()
        .all()
    )
    for name, user_id in alert_products + wishlist_products:
        add(name, user_id)
    watched = len(queries)

    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=_HISTORY_LOOKBACK_DAYS)
    recent_searches = (
        db.query(SearchHistory.query, SearchHistory.user_id)
        .join(User, User.id == SearchHistory.user_id)
        .filter(
            ~User.email.endswith(SEED_EMAIL_DOMAIN),
            SearchHistory.result_count > 0,
            SearchHistory.created_at >= cutoff,
        )
        .order_by(SearchHistory.created_at.desc())
        .limit(500)
        .all()
    )
    for query, user_id in recent_searches:
        add(query, user_id)
    return [(query, city) for (_, city), query in queries.items()], watched


def pick_nightly_queries(db: Session, limit: int) -> list[tuple[str, str]]:
    """Tonight's searches with their city: watched products before recent searches, and the one asked longest ago first,
    so with a small limit every watched product gets its turn. Searches just asked live are left out."""
    queries, watched = _daily_queries(db)
    keys = [(search_key(query)[:500], city) for query, city in queries]
    last_asked = {(query, city): at for query, city, at in (
        db.query(ApiCall.query, ApiCall.city, func.max(ApiCall.created_at))
        .filter(ApiCall.query.in_([query for query, _ in keys]))
        .group_by(ApiCall.query, ApiCall.city)
    )}
    order = sorted(
        range(len(queries)),
        key=lambda index: (index >= watched, last_asked.get(keys[index], datetime.min), index),
    )
    due = [queries[index] for index in order if next_live_refresh(db, *queries[index]) is None]
    return due[:max(0, limit)]


async def refresh_daily_prices(db: Session) -> dict[str, int]:
    purged = purge_expired_cache(db)
    if not nightly_refresh_status(db)["enabled"]:
        logger.info("Nightly price refresh is off; no store API credits used")
        return {"queries": len(collect_daily_queries(db)), "refreshed": 0, "purged_cache": purged, "disabled": True}
    queries = pick_nightly_queries(db, settings.nightly_refresh_max_queries)
    if not settings.quickcommerce_api_key:
        logger.warning("Daily price refresh skipped: QUICKCOMMERCE_API_KEY is not configured")
        return {"queries": len(queries), "refreshed": 0, "purged_cache": purged}

    refreshed = 0
    seen: set[tuple[str, str, str]] = set()  # one price per listing and city a night, even when two searches return it
    for query, city in queries:
        try:
            result = await group_search(
                db,
                query,
                *coordinates(city),
                _PLATFORMS,
                limit=30,
                city=city,
                fresh=True,  # last night's saved reply can still be valid for a few seconds: never reuse it
            )
        except CreditGuardError as exc:
            logger.warning("Nightly price refresh stopped: %s", exc)
            break
        except (QuickCommerceError, httpx.HTTPError):
            logger.exception("Daily price refresh failed for one tracked query")
            continue
        fresh = [item for item in result["items"]
                 if (str(item.get("platform")), str(item.get("external_id")), city) not in seen]
        seen.update((str(item.get("platform")), str(item.get("external_id")), city) for item in fresh)
        record_price_observations(db, fresh, not result.get("cached"), city)
        refreshed += 1
    return {"queries": len(queries), "refreshed": refreshed, "purged_cache": purged}


def check_price_alerts():
    db: Session = SessionLocal()
    try:
        result = asyncio.run(refresh_daily_prices(db))
        logger.info(
            "Daily price refresh completed: %s of %s tracked queries refreshed",
            result["refreshed"],
            result["queries"],
        )
        # Runs even when the refresh is off: saved prices are checked without any store API call.
        result["alerts_triggered"] = check_alerts_against_saved_prices(db)
        logger.info("Nightly alert check: %s alerts reached their target", result["alerts_triggered"])
        return result
    finally:
        db.close()


scheduler = BackgroundScheduler(timezone="UTC")
scheduler.add_job(check_price_alerts, "cron", hour=0, minute=0, id="price-alert-check")
