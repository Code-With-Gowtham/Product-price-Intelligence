from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import SearchHistory, User
from .auth import get_optional_current_user
from ..services.product_matching import match_products
from ..services.price_tracking import record_price_observations
from ..services.quickcommerce import QuickCommerceError, group_search

router = APIRouter(prefix="/api", tags=["products"])


@router.get("/platforms")
def platforms():
    return {"platforms": [
        "Amazon", "Flipkart", "BlinkIt", "Zepto",
    ]}


@router.get("/products/search")
async def search_products(
    q: str = Query(min_length=1),
    lat: float = settings.default_lat,
    lon: float = settings.default_lon,
    pincode: str | None = None,
    platforms: str = "Amazon,Flipkart,BlinkIt,Zepto",
    limit: int = Query(default=30, ge=1, le=500),
    page: int = Query(default=1, ge=1, le=50),
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_current_user),
):
    platform_names = [value.strip() for value in platforms.split(",") if value.strip()]
    try:
        result = await group_search(db, q, lat, lon, platform_names, pincode, limit, page)
    except QuickCommerceError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"QuickCommerce request failed: {exc}")

    tracked_items = record_price_observations(db, result["items"])
    db.add(SearchHistory(user_id=user.id if user else None, query=q, result_count=result["count"]))
    db.commit()
    groups = match_products(tracked_items)
    return {
        "query": q,
        "count": len(tracked_items),
        "groups": groups,
        "items": tracked_items,
        "source": "QuickCommerce API",
    }


@router.get("/products/{product_id}")
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    history = db.query(PriceHistory).filter(PriceHistory.product_id == product_id).order_by(PriceHistory.observed_at.asc()).all()
    observations = [
        {"observed_at": row.observed_at.isoformat(), "platform": row.platform,
         "selling_price": row.selling_price, "mrp": row.mrp}
        for row in history
    ]
    return {
        "id": product.id,
        "name": product.name,
        "brand": product.brand,
        "category": product.category,
        "quantity": product.quantity,
        "image_url": product.image_url,
        "history": observations,
    }
