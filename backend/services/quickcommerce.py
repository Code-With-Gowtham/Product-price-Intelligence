from datetime import datetime, timedelta
import asyncio
import logging
import re
import time
from hashlib import sha256
from typing import Any

import httpx
from sqlalchemy.orm import Session

from ..config import DEFAULT_CITY, settings
from ..models import ApiCall, CachedResponse
from ..utils.times import utc_iso


PLATFORMS = [
    "Amazon", "Flipkart", "BlinkIt", "Zepto",
]

EMPTY_REPLY_MINUTES = 30  # how long a reply with no products is reused

_search_locks: dict[str, asyncio.Lock] = {}
_memory_cache: dict[str, tuple[datetime, dict]] = {}


logger = logging.getLogger(__name__)


class QuickCommerceError(Exception):
    pass


class CreditGuardError(QuickCommerceError):
    """A live search was refused to protect the limited store API credits."""


class SignInRequiredError(QuickCommerceError):
    """No saved reply, and a guest may not spend store API credits."""


def query_words(query: str) -> list[str]:
    """Lower-case words with simple plurals removed: "Laptops" and "laptop" give ["laptop"]."""
    words = re.sub(r"[^0-9a-z]+", " ", query.casefold()).split()
    return [word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word for word in words]


def search_key(query: str) -> str:
    """The form a search is saved and counted under: "Laptops" and "laptop" are the same search."""
    return " ".join(query_words(query)) or " ".join(query.lower().split())


def next_live_refresh(db: Session, query: str, city: str = DEFAULT_CITY) -> datetime | None:
    """When "Get live prices" may ask the stores again for this search in this city; None if it may now."""
    since = datetime.utcnow() - timedelta(hours=settings.live_refresh_cooldown_hours)
    last = (
        db.query(ApiCall.created_at)
        .filter(ApiCall.query == search_key(query)[:500], ApiCall.city == city, ApiCall.created_at >= since)
        .order_by(ApiCall.created_at.desc())
        .first()
    )
    return last[0] + timedelta(hours=settings.live_refresh_cooldown_hours) if last else None


def _today_start() -> datetime:
    now = datetime.utcnow()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def credit_status(db: Session) -> dict:
    """Credits left (as last reported by the API) and today's paid calls against the daily limit."""
    last = db.query(ApiCall).filter(ApiCall.credits_remaining.isnot(None)).order_by(ApiCall.id.desc()).first()
    calls_today = db.query(ApiCall).filter(ApiCall.created_at >= _today_start()).count()
    return {
        "credits_remaining": last.credits_remaining if last else None,
        "checked_at": utc_iso(last.created_at) if last else None,
        "calls_today": calls_today,
        "daily_limit": settings.api_daily_call_limit,
        "reserve": settings.api_credit_reserve,
    }


def check_credit_guard(db: Session) -> None:
    status = credit_status(db)
    remaining = status["credits_remaining"]
    if remaining is not None and remaining <= settings.api_credit_reserve:
        raise CreditGuardError(
            f"Live search is paused: only {remaining} store API credits are left "
            f"({settings.api_credit_reserve} are kept in reserve)."
        )
    if 0 < settings.api_daily_call_limit <= status["calls_today"]:
        raise CreditGuardError(
            f"Live search is paused for today: the daily limit of {settings.api_daily_call_limit} "
            f"store API {'call' if settings.api_daily_call_limit == 1 else 'calls'} has been reached."
        )


def _record_api_call(db: Session, query: str, data: Any, city: str = DEFAULT_CITY) -> None:
    details = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}

    def number(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    remaining = number(data.get("credits_remaining")) if isinstance(data, dict) else None
    db.add(ApiCall(query=query[:500], city=city, credit_cost=number(details.get("credit_cost")), credits_remaining=remaining))
    db.commit()


def _checked_quantity(quantity, name: str):
    """Use the size in the title when the store's size field is off by 1000 ("2 g" for "Atta 2 KG")."""
    if not isinstance(quantity, str):
        return quantity
    from .product_matching import _QTY_RE, parse_quantity  # local import: product_matching is independent of this module
    field, titled = parse_quantity(quantity), parse_quantity(name)
    match = _QTY_RE.search(name)
    if field and titled and match and field[1] == titled[1] and field[2] in (1, titled[2]):
        if field[0] in (titled[0] * 1000, titled[0] / 1000):
            return match.group(0)
    return quantity


_LETTER_ONE_RE = re.compile(r"(?<![\w.])[lI](\s*(?i:kg|g|gm|ml|l|ltr|litre|liter)s?\b)")


def _fixed_name(name: str, quantity) -> str:
    """Turn a letter l or I typed for the digit 1 back into 1 ("Atta - l kg" -> "Atta - 1 kg").

    Only done when the store's own size field says the pack is 1 of that unit,
    so a real word is never changed.
    """
    if not isinstance(quantity, str):
        return name
    from .product_matching import parse_quantity  # local import, as in _checked_quantity
    size = parse_quantity(quantity)
    if not size:
        return name

    def replace(match: re.Match) -> str:
        # parse_quantity gives grams or ml, so "1 kg" == "1000 g" here
        return "1" + match.group(1) if parse_quantity("1" + match.group(1)) == size else match.group(0)

    return _LETTER_ONE_RE.sub(replace, name)


def supported_only(items: list[dict], platforms: list[str]) -> list[dict]:
    """Keep the stores NEXBUY was asked to search, with their usual spelling.

    The API sometimes adds stores that were not asked for; NEXBUY can't link to or
    track those, so they are dropped. Offers with no store name at all are kept.
    """
    wanted = {platform.strip().lower(): platform.strip() for platform in platforms if platform.strip()}
    kept = []
    for item in items:
        name = str(item.get("platform") or "").strip()
        if name.lower() in wanted:
            kept.append({**item, "platform": wanted[name.lower()]})
        elif name in ("", "Unknown"):
            kept.append(item)
    return kept


def purge_expired_cache(db: Session) -> int:
    """Delete saved search replies that have expired; returns how many were deleted."""
    now = datetime.utcnow()
    deleted = db.query(CachedResponse).filter(CachedResponse.expires_at <= now).delete(synchronize_session=False)
    db.commit()
    for key, (expires_at, _payload) in list(_memory_cache.items()):
        if expires_at <= now:
            _memory_cache.pop(key, None)
    return deleted


def _rating(value) -> float | None:
    """A store rating out of 5, or None when missing or not a sensible number."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 1) if 0 < number <= 5 else None


def _count(value) -> int | None:
    try:
        number = int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def normalize_response(raw: Any, platform_hint: str | None = None) -> list[dict]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = raw.get("products") or raw.get("data") or raw.get("results") or []
        if not isinstance(items, list):
            items = []
    else:
        items = []

    normalized = []
    for rank, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        platform = item.get("platform") or item.get("store") or platform_hint or "Unknown"
        delivery = None
        if isinstance(platform, dict):
            delivery = platform.get("sla") or platform.get("delivery")
            platform = platform.get("name") or platform_hint or "Unknown"
        name = item.get("name") or item.get("title") or item.get("product_name") or "Unnamed product"
        mrp = item.get("mrp") or item.get("original_price") or item.get("maximum_retail_price")
        price = item.get("offer_price") or item.get("price") or item.get("selling_price") or item.get("final_price") or item.get("discounted_price")
        price = float(price) if price not in (None, "") else None
        mrp = float(mrp) if mrp not in (None, "") else None
        discount = item.get("discount")
        if discount is None and mrp and price:
            discount = round((1 - price / mrp) * 100, 1)
        quantity = _checked_quantity(item.get("quantity") or item.get("pack") or item.get("size"), str(name))
        normalized.append({
            "external_id": str(item.get("id") or item.get("product_id") or item.get("sku") or f"{platform}-{rank}-{name[:40]}"),
            "name": _fixed_name(str(name), quantity),
            "brand": item.get("brand"),
            "category": item.get("category"),
            "quantity": quantity,
            "image_url": (
                item.get("image")
                or item.get("image_url")
                or item.get("thumbnail")
                or (item.get("images")[0] if isinstance(item.get("images"), list) and item.get("images") else None)
            ),
            "platform": str(platform),
            "mrp": mrp,
            "selling_price": price,
            "discount_percent": float(discount) if discount not in (None, "") else None,
            "availability": item.get("availability") or ("in_stock" if item.get("available") is True or item.get("in_stock") is True else "out_of_stock" if item.get("available") is False or item.get("in_stock") is False else "unknown"),
            "delivery_fee": item.get("delivery_fee"),
            "delivery": str(delivery)[:80] if delivery else None,
            "rating": _rating(item.get("rating")),
            "rating_count": _count(item.get("rating_count") or item.get("ratings_count") or item.get("reviews")),
            "url": item.get("url") or item.get("product_url") or item.get("deeplink"),
            "last_updated": item.get("last_updated") or utc_iso(datetime.utcnow()),
        })
    return normalized


async def fetch_supported_platforms() -> list[str]:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(f"{settings.quickcommerce_base_url}/v1/supported-platforms")
        response.raise_for_status()
        data = response.json()
    if isinstance(data, dict):
        return list(data.get("platforms") or data.get("supported_platforms") or PLATFORMS)
    if isinstance(data, list):
        return data
    return PLATFORMS


async def group_search(
    db: Session,
    query: str,
    lat: float,
    lon: float,
    platforms: list[str],
    pincode: str | None = None,
    limit: int = 30,
    page: int = 1,
    fresh: bool = False,
    city: str = DEFAULT_CITY,
    saved_only: bool = False,
) -> dict:
    """Search the stores at lat, lon (in city). A saved reply is reused unless fresh; a paid call must pass the credit guard
    and is never made when saved_only (a guest is searching)."""
    normalized_query = " ".join(query.lower().split())
    platform_list = ",".join(sorted({platform.strip() for platform in platforms if platform.strip()}))
    # "Laptops", "laptop" and "LAPTOP" share one saved reply, so a near-repeat costs no credits.
    key_query = search_key(query)
    raw_cache_key = f"group-search:{key_query}:{lat}:{lon}:{platform_list}:{pincode or ''}:{limit}:{page}"
    cache_key = sha256(raw_cache_key.encode("utf-8")).hexdigest()

    def saved_reply():
        if fresh:
            return None
        memory_cached = _memory_cache.get(cache_key)
        if memory_cached and memory_cached[0] > datetime.utcnow():
            return {**memory_cached[1], "cached": True}
        if memory_cached:
            _memory_cache.pop(cache_key, None)
        cached = db.query(CachedResponse).filter(
            CachedResponse.cache_key == cache_key,
            CachedResponse.expires_at > datetime.utcnow(),
        ).first()
        if cached:
            _memory_cache[cache_key] = (cached.expires_at, cached.payload)
            return {**cached.payload, "cached": True}
        return None

    reply = saved_reply()
    if reply:
        return reply
    if saved_only:
        raise SignInRequiredError("Sign in to search the stores")

    if not settings.quickcommerce_api_key:
        raise QuickCommerceError("QUICKCOMMERCE_API_KEY is not configured")

    lock = _search_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        reply = saved_reply()
        if reply:
            return reply
        check_credit_guard(db)

        params = {
            "q": normalized_query,
            "lat": lat,
            "lon": lon,
            "platforms": platform_list,
            "limit": limit,
            "page": page,
        }
        if pincode:
            params["pincode"] = pincode
        headers = {"X-API-Key": settings.quickcommerce_api_key}
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{settings.quickcommerce_base_url}/v1/groupsearch",
                params=params,
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
        logger.info("Store API search %r answered in %.1f s", normalized_query, time.perf_counter() - started)
        _record_api_call(db, key_query, data, city)

    if isinstance(data, dict):
        # The API reports what each call cost; logged so credit use can be checked without extra calls.
        details = data.get("data") if isinstance(data.get("data"), dict) else {}
        logger.info(
            "Store API search %r: credit_cost=%s credits_remaining=%s failed_platforms=%s",
            normalized_query, details.get("credit_cost"), data.get("credits_remaining"), details.get("failed_platforms"),
        )

    items = []
    if isinstance(data, dict) and isinstance(data.get("data"), dict) and isinstance(data["data"].get("results"), dict):
        for platform, values in data["data"]["results"].items():
            items.extend(normalize_response(values, platform))
    elif isinstance(data, dict) and isinstance(data.get("results"), dict):
        for platform, values in data["results"].items():
            items.extend(normalize_response(values, platform))
    elif isinstance(data, dict) and isinstance(data.get("platform_results"), dict):
        for platform, values in data["platform_results"].items():
            items.extend(normalize_response(values, platform))
    else:
        items = normalize_response(data)
    items = supported_only(items, platforms)

    payload = {"query": query, "count": len(items), "items": items, "raw": False,
               "fetched_at": utc_iso(datetime.utcnow())}
    # No results may only mean a store was briefly down, so an empty reply is asked again sooner.
    keep_minutes = settings.cache_expire_minutes if items else min(EMPTY_REPLY_MINUTES, settings.cache_expire_minutes)
    expires_at = datetime.utcnow() + timedelta(minutes=keep_minutes)
    existing = db.query(CachedResponse).filter(CachedResponse.cache_key == cache_key).first()
    if existing:
        existing.payload = payload
        existing.expires_at = expires_at
    else:
        db.add(CachedResponse(
            cache_key=cache_key,
            payload=payload,
            expires_at=expires_at,
        ))
    db.commit()
    _memory_cache[cache_key] = (expires_at, payload)
    return payload
