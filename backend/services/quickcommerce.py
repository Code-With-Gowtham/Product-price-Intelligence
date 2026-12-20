from datetime import datetime, timedelta
import asyncio
from hashlib import sha256
from typing import Any

import httpx
from sqlalchemy.orm import Session

from ..config import settings
from ..models import CachedResponse


PLATFORMS = [
    "Amazon", "Flipkart", "BlinkIt", "Zepto",
]

_search_locks: dict[str, asyncio.Lock] = {}
_memory_cache: dict[str, tuple[datetime, dict]] = {}


class QuickCommerceError(Exception):
    pass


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
        if isinstance(platform, dict):
            platform = platform.get("name") or platform_hint or "Unknown"
        name = item.get("name") or item.get("title") or item.get("product_name") or "Unnamed product"
        mrp = item.get("mrp") or item.get("original_price") or item.get("maximum_retail_price")
        price = item.get("offer_price") or item.get("price") or item.get("selling_price") or item.get("final_price") or item.get("discounted_price")
        price = float(price) if price not in (None, "") else None
        mrp = float(mrp) if mrp not in (None, "") else None
        discount = item.get("discount")
        if discount is None and mrp and price:
            discount = round((1 - price / mrp) * 100, 1)
        normalized.append({
            "external_id": str(item.get("id") or item.get("product_id") or item.get("sku") or f"{platform}-{rank}-{name[:40]}"),
            "name": str(name),
            "brand": item.get("brand"),
            "category": item.get("category"),
            "quantity": item.get("quantity") or item.get("pack") or item.get("size"),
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
            "url": item.get("url") or item.get("product_url") or item.get("deeplink"),
            "last_updated": item.get("last_updated") or datetime.utcnow().isoformat(),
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
) -> dict:
    normalized_query = " ".join(query.lower().split())
    platform_list = ",".join(sorted({platform.strip() for platform in platforms if platform.strip()}))
    raw_cache_key = f"group-search:{normalized_query}:{lat}:{lon}:{platform_list}:{pincode or ''}:{limit}:{page}"
    cache_key = sha256(raw_cache_key.encode("utf-8")).hexdigest()

    memory_cached = _memory_cache.get(cache_key)
    if memory_cached and memory_cached[0] > datetime.utcnow():
        return memory_cached[1]
    if memory_cached:
        _memory_cache.pop(cache_key, None)

    cached = db.query(CachedResponse).filter(
        CachedResponse.cache_key == cache_key,
        CachedResponse.expires_at > datetime.utcnow(),
    ).first()
    if cached:
        _memory_cache[cache_key] = (cached.expires_at, cached.payload)
        return cached.payload

    if not settings.quickcommerce_api_key:
        raise QuickCommerceError("QUICKCOMMERCE_API_KEY is not configured")

    lock = _search_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        cached = db.query(CachedResponse).filter(
            CachedResponse.cache_key == cache_key,
            CachedResponse.expires_at > datetime.utcnow(),
        ).first()
        if cached:
            _memory_cache[cache_key] = (cached.expires_at, cached.payload)
            return cached.payload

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
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{settings.quickcommerce_base_url}/v1/groupsearch",
                params=params,
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()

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

    payload = {"query": query, "count": len(items), "items": items, "raw": False}
    expires_at = datetime.utcnow() + timedelta(minutes=max(settings.cache_expire_minutes, 30 if not items else settings.cache_expire_minutes))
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
