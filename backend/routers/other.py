from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Platform, PriceAlert, PriceHistory, Product, ProductInteraction, SearchHistory, User, Wishlist
from ..schemas import AlertRequest, BasketRequest, RecommendationInteractionRequest
from ..routers.auth import get_current_user
from ..services.recommendation_model import build_recommendations

router = APIRouter(prefix="/api", tags=["application"])


@router.get("/recommendations")
def recommendations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    model_data = build_recommendations(db, user)
    return {
        "profile": {"age": user.age, "gender": user.gender},
        "personalized": bool(user.age is not None),
        **model_data,
        "disclaimer": "Suggestions use your age range and optional gender catalog preference, then learn from your signed-in searches and product clicks.",
        "privacy_notice": "History is stored with your NEXBUY account; recommendation ranking runs locally. Search queries still go to the configured commerce provider.",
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
        "supported_platforms": db.query(Platform).count() or 7,
        "price_observations": db.query(PriceHistory).count(),
        "searches": db.query(SearchHistory).count(),
    }


@router.get("/wishlist")
def get_wishlist(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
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
    db.commit()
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
def get_alerts(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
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
                "target_price": alert.target_price,
                "enabled": alert.enabled,
                "triggered_at": alert.last_triggered_at.isoformat() if alert.last_triggered_at else None,
                "triggered_price": alert.triggered_price,
            }
            for alert, product in rows
        ]
    }


@router.post("/alerts")
def add_alert(payload: AlertRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    product = db.get(Product, payload.product_id)
    if product is None:
        raise HTTPException(404, "Product not found")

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

    latest = (
        db.query(PriceHistory)
        .filter(PriceHistory.product_id == product.id)
        .order_by(PriceHistory.observed_at.desc())
        .first()
    )
    if latest and latest.selling_price <= payload.target_price:
        row.enabled = False
        row.last_triggered_at = datetime.now(timezone.utc).replace(tzinfo=None)
        row.triggered_price = latest.selling_price
    db.commit()
    db.refresh(row)
    return {
        "id": row.id,
        "product_id": row.product_id,
        "product_name": product.name,
        "target_price": row.target_price,
        "enabled": row.enabled,
        "triggered_at": row.last_triggered_at.isoformat() if row.last_triggered_at else None,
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


@router.post("/compare/basket")
def compare_basket(payload: BasketRequest, db: Session = Depends(get_db)):
    products = [db.get(Product, product_id) for product_id in payload.product_ids]
    products = [p for p in products if p]
    return {"count": len(products), "items": [{"id": p.id, "name": p.name} for p in products], "note": "Basket comparison requires live offer data."}


@router.post("/ai/chat")
def ai_chat(payload: dict):
    message = str(payload.get("message", "")).strip()
    if not message:
        raise HTTPException(422, "Message is required")
    return {
        "reply": "Search for a product first. I can help interpret live prices, but I will not estimate or invent an offer.",
        "powered_by": "NEXBUY Price Intelligence",
    }


@router.get("/admin/dashboard")
def admin_dashboard(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role != "admin":
        raise HTTPException(403, "Administrator access required")
    return {
        "users": db.query(User).count(),
        "products": db.query(Product).count(),
        "price_observations": db.query(PriceHistory).count(),
    }
