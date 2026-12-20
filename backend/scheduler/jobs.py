import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy.orm import Session

from ..config import settings
from ..database import SessionLocal
from ..models import PriceAlert, Product, SearchHistory, Wishlist
from ..services.price_tracking import record_price_observations
from ..services.quickcommerce import QuickCommerceError, group_search


logger = logging.getLogger(__name__)
_HISTORY_LOOKBACK_DAYS = 30
_MAX_DAILY_QUERIES = 100
_PLATFORMS = ["Amazon", "Flipkart", "BlinkIt", "Zepto"]


def _add_query(queries: dict[str, str], query: str | None) -> None:
    if not query or len(queries) >= _MAX_DAILY_QUERIES:
        return
    cleaned = " ".join(query.split())
    normalized = cleaned.casefold()
    if cleaned and normalized not in queries:
        queries[normalized] = cleaned


def collect_daily_queries(db: Session) -> list[str]:
    queries: dict[str, str] = {}
    alert_products = (
        db.query(Product.name)
        .join(PriceAlert, PriceAlert.product_id == Product.id)
        .filter(PriceAlert.enabled.is_(True))
        .distinct()
        .all()
    )
    wishlist_products = (
        db.query(Product.name)
        .join(Wishlist, Wishlist.product_id == Product.id)
        .distinct()
        .all()
    )
    for (name,) in alert_products + wishlist_products:
        _add_query(queries, name)

    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=_HISTORY_LOOKBACK_DAYS)
    recent_searches = (
        db.query(SearchHistory.query)
        .filter(
            SearchHistory.user_id.isnot(None),
            SearchHistory.result_count > 0,
            SearchHistory.created_at >= cutoff,
        )
        .order_by(SearchHistory.created_at.desc())
        .limit(500)
        .all()
    )
    for (query,) in recent_searches:
        _add_query(queries, query)
    return list(queries.values())


async def refresh_daily_prices(db: Session) -> dict[str, int]:
    queries = collect_daily_queries(db)
    if not settings.quickcommerce_api_key:
        logger.warning("Daily price refresh skipped: QUICKCOMMERCE_API_KEY is not configured")
        return {"queries": len(queries), "refreshed": 0}

    refreshed = 0
    for query in queries:
        try:
            result = await group_search(
                db,
                query,
                settings.default_lat,
                settings.default_lon,
                _PLATFORMS,
                limit=30,
            )
        except (QuickCommerceError, httpx.HTTPError):
            logger.exception("Daily price refresh failed for one tracked query")
            continue
        record_price_observations(db, result["items"])
        refreshed += 1
    return {"queries": len(queries), "refreshed": refreshed}


def check_price_alerts():
    db: Session = SessionLocal()
    try:
        result = asyncio.run(refresh_daily_prices(db))
        logger.info(
            "Daily price refresh completed: %s of %s tracked queries refreshed",
            result["refreshed"],
            result["queries"],
        )
        return result
    finally:
        db.close()


scheduler = BackgroundScheduler(timezone="UTC")
scheduler.add_job(check_price_alerts, "cron", hour=0, minute=0, id="price-alert-check")
