from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import DEFAULT_CITY, settings
from ..database import get_db
from ..models import PriceAlert, PriceHistory, Product, ProductInteraction, SearchHistory, User, UserPreference, Wishlist
from ..schemas import (AccountDeleteRequest, LoginRequest, PasswordChangeRequest, PreferencesUpdate,
                       ProfileUpdateRequest, RegisterRequest, TokenResponse)
from ..services.cities import City, find_city, seen_in, unknown_city_message, user_city
from ..services.quickcommerce import PLATFORMS
from ..utils.rate_limit import (client_ip, failed_logins_by_email, failed_logins_by_ip, raise_if_limited,
                                registrations_by_ip)
from ..utils.security import create_access_token, hash_password, token_fingerprint, verify_password
from ..utils.times import utc_iso

router = APIRouter(prefix="/api/auth", tags=["authentication"])
bearer = HTTPBearer(auto_error=False)


def _known_city(text: str) -> City:
    city = find_city(text)
    if city is None:
        raise HTTPException(status_code=422, detail=unknown_city_message(text))
    return city


@router.post("/register", response_model=TokenResponse)
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    raise_if_limited((registrations_by_ip, ip))
    city = _known_city(payload.city) if payload.city else None  # a typing mistake here is not a sign-up attempt
    registrations_by_ip.record(ip)  # every attempt counts, so accounts can't be mass-created or emails probed
    email = str(payload.email).strip().lower()
    if db.query(User).filter(func.lower(User.email) == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user = User(
        name=payload.name,
        email=email,
        password_hash=hash_password(payload.password),
        age=payload.age,
        gender=payload.gender,
    )
    db.add(user)
    db.flush()
    if city:
        db.add(UserPreference(user_id=user.id, data={"city": city.label}))
    db.commit()
    db.refresh(user)
    token = create_access_token(str(user.id), user.password_hash)
    return {"access_token": token, "token_type": "bearer", "user": {"id": user.id, "name": user.name, "email": user.email, "role": user.role}}


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    email, ip = str(payload.email).strip().lower(), client_ip(request)
    # Checked before the password, so a locked-out guesser learns nothing even with the right password.
    raise_if_limited((failed_logins_by_email, email), (failed_logins_by_ip, ip))
    user = db.query(User).filter(func.lower(User.email) == email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        failed_logins_by_email.record(email)
        failed_logins_by_ip.record(ip)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    failed_logins_by_email.reset(email)
    token = create_access_token(str(user.id), user.password_hash)
    return {"access_token": token, "token_type": "bearer", "user": {"id": user.id, "name": user.name, "email": user.email, "role": user.role}}


def _token_user(token: str, db: Session) -> User | None:
    """The user a sign-in token belongs to; None when it is invalid, expired, or older than the user's last
    password change (the token carries a fingerprint of the password it was issued under)."""
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        user_id = int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        return None
    user = db.get(User, user_id)
    if user and payload.get("pwd") not in (None, token_fingerprint(user.password_hash)):
        return None
    return user


def get_optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User | None:
    return _token_user(credentials.credentials, db) if credentials else None


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if not credentials:
        raise HTTPException(status_code=401, detail="Authentication required")
    user = _token_user(credentials.credentials, db)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user


def get_city(user: User | None = Depends(get_optional_current_user), db: Session = Depends(get_db)) -> str:
    """The city whose prices this visitor sees."""
    return user_city(db, user)


DEFAULT_PREFERENCES = {"avatar_color": "blue", "preferred_stores": [], "default_sort": "relevance", "in_stock_only": False,
                       "city": DEFAULT_CITY}


def _preferences(db: Session, user: User) -> dict:
    row = db.get(UserPreference, user.id)
    saved = row.data if row and isinstance(row.data, dict) else {}
    return {**DEFAULT_PREFERENCES, **{key: value for key, value in saved.items() if key in DEFAULT_PREFERENCES}}


def _profile(user: User, db: Session | None = None) -> dict:
    profile = {"id": user.id, "name": user.name, "email": user.email, "age": user.age, "gender": user.gender,
               "role": user.role, "member_since": utc_iso(user.created_at)}
    if db is not None:
        profile["preferences"] = _preferences(db, user)
    return profile


@router.post("/refresh", response_model=TokenResponse)
def refresh(user: User = Depends(get_current_user)):
    """Swap a still-valid token for a fresh one, so active users stay signed in.
    An expired token is refused: after an hour without activity, people sign in again."""
    token = create_access_token(str(user.id), user.password_hash)
    return {"access_token": token, "token_type": "bearer", "user": {"id": user.id, "name": user.name, "email": user.email, "role": user.role}}


@router.get("/me")
def me(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _profile(user, db)


@router.get("/me/summary")
def my_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Counts for the profile page, from the shopper's own saved activity."""
    last = db.query(func.max(SearchHistory.created_at)).filter(SearchHistory.user_id == user.id).scalar()
    return {
        "watchlist": db.query(Wishlist).filter(Wishlist.user_id == user.id).count(),
        "active_alerts": db.query(PriceAlert).filter(PriceAlert.user_id == user.id, PriceAlert.enabled.is_(True)).count(),
        "alerts_reached": db.query(PriceAlert).filter(PriceAlert.user_id == user.id,
                                                      PriceAlert.last_triggered_at.isnot(None)).count(),
        "searches": db.query(SearchHistory).filter(SearchHistory.user_id == user.id).count(),
        "product_clicks": db.query(ProductInteraction).filter(ProductInteraction.user_id == user.id).count(),
        "last_search_at": utc_iso(last),
        "recent_searches": _recent_searches(db, user, 6),
    }


def _recent_searches(db: Session, user: User, limit: int) -> list[str]:
    """The shopper's latest distinct searches, newest first."""
    rows = (db.query(SearchHistory.query).filter(SearchHistory.user_id == user.id)
            .order_by(SearchHistory.created_at.desc(), SearchHistory.id.desc()).limit(200).all())
    seen: dict[str, str] = {}
    for (query,) in rows:
        key = " ".join((query or "").split()).casefold()
        if key and key not in seen:
            seen[key] = " ".join(query.split())
        if len(seen) >= limit:
            break
    return list(seen.values())


@router.get("/me/insights")
def my_insights(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The shopper's own activity: what they search, where they shop, and how their saved products moved."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    month_ago = now - timedelta(days=30)
    searches = db.query(SearchHistory).filter(SearchHistory.user_id == user.id)
    top = (db.query(func.lower(SearchHistory.query), func.count(SearchHistory.id))
           .filter(SearchHistory.user_id == user.id)
           .group_by(func.lower(SearchHistory.query))
           .order_by(func.count(SearchHistory.id).desc(), func.max(SearchHistory.created_at).desc())
           .limit(5).all())
    stores = (db.query(ProductInteraction.platform, func.count(ProductInteraction.id))
              .filter(ProductInteraction.user_id == user.id)
              .group_by(ProductInteraction.platform)
              .order_by(func.count(ProductInteraction.id).desc()).all())

    # Saved products: the price when it was saved (last recorded at or before that moment) against the latest.
    city = user_city(db, user)
    moves = []
    rows = (db.query(Wishlist, Product).join(Product, Product.id == Wishlist.product_id)
            .filter(Wishlist.user_id == user.id).all())
    for saved, product in rows:
        prices = (db.query(PriceHistory).filter(PriceHistory.product_id == product.id, seen_in(city))
                  .order_by(PriceHistory.observed_at, PriceHistory.id).all())
        prices = [row for row in prices if row.selling_price]
        if not prices:
            continue
        before = [row for row in prices if saved.created_at and row.observed_at <= saved.created_at]
        start = before[-1] if before else prices[0]
        latest = prices[-1]
        moves.append({
            "product_id": product.id, "name": product.name, "image_url": product.image_url,
            "platform": latest.platform, "saved_price": start.selling_price, "latest_price": latest.selling_price,
            "change": round(latest.selling_price - start.selling_price, 2),
            "lowest_price": min(row.selling_price for row in prices),
            "observed_at": utc_iso(latest.observed_at),
        })
    moves.sort(key=lambda item: item["change"])
    drops = [item for item in moves if item["change"] < 0]
    return {
        "searches": searches.count(),
        "searches_30d": searches.filter(SearchHistory.created_at >= month_ago).count(),
        "products_opened": db.query(ProductInteraction).filter(ProductInteraction.user_id == user.id).count(),
        "watchlist": len(rows),
        "active_alerts": db.query(PriceAlert).filter(PriceAlert.user_id == user.id, PriceAlert.enabled.is_(True)).count(),
        "alerts_reached": db.query(PriceAlert).filter(PriceAlert.user_id == user.id,
                                                      PriceAlert.last_triggered_at.isnot(None)).count(),
        "top_searches": [{"query": query, "count": count} for query, count in top],
        "recent_searches": _recent_searches(db, user, 6),
        "stores_opened": [{"platform": platform, "count": count} for platform, count in stores if platform],
        "watchlist_moves": moves,
        "watchlist_drop_total": round(-sum(item["change"] for item in drops), 2),
        "watchlist_drops": len(drops),
    }


@router.patch("/me/preferences")
def update_preferences(payload: PreferencesUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Save the shopper's own settings; only the fields sent are changed."""
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="Nothing to update")
    if "city" in changes:
        changes["city"] = _known_city(changes["city"]).label
    if "preferred_stores" in changes:
        allowed = {name.lower(): name for name in PLATFORMS}
        unknown = [store for store in changes["preferred_stores"] if store.lower() not in allowed]
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown store: {', '.join(unknown)}. Choose from {', '.join(PLATFORMS)}.")
        picked = {allowed[store.lower()] for store in changes["preferred_stores"]}
        changes["preferred_stores"] = [name for name in PLATFORMS if name in picked]
    row = db.get(UserPreference, user.id)
    if row is None:
        row = UserPreference(user_id=user.id, data={})
        db.add(row)
    row.data = {**(row.data or {}), **changes}  # a new dict, so the JSON column is saved
    db.commit()
    return _preferences(db, user)


def _check_password(user: User, password: str) -> None:
    """Re-check the password before a sensitive change; wrong guesses count like failed sign-ins."""
    email = user.email.lower()
    raise_if_limited((failed_logins_by_email, email))
    if not verify_password(password, user.password_hash):
        failed_logins_by_email.record(email)
        raise HTTPException(status_code=400, detail="Your current password is not correct.")
    failed_logins_by_email.reset(email)


@router.post("/me/password")
def change_password(payload: PasswordChangeRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _check_password(user, payload.current_password)
    if payload.new_password == payload.current_password:
        raise HTTPException(status_code=422, detail="Choose a new password that is different from the current one.")
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    # Every older token stops working, which signs out other devices; this one gets a new token to carry on.
    return {"changed": True, "access_token": create_access_token(str(user.id), user.password_hash)}


@router.delete("/me/history")
def clear_history(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Forget the shopper's searches and product clicks, which personalise recommendations.
    Searches stay in the site's anonymous totals, as when an account is deleted."""
    searches = db.query(SearchHistory).filter(SearchHistory.user_id == user.id).update(
        {SearchHistory.user_id: None}, synchronize_session=False)
    clicks = db.query(ProductInteraction).filter(ProductInteraction.user_id == user.id).delete(synchronize_session=False)
    db.commit()
    return {"searches_cleared": searches, "clicks_cleared": clicks}


@router.delete("/me")
def delete_me(payload: AccountDeleteRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Delete the shopper's own account after re-checking the password."""
    _check_password(user, payload.password)
    if user.role == "admin" and db.query(User).filter(User.role == "admin", User.id != user.id).count() == 0:
        raise HTTPException(status_code=409, detail="NEXBUY needs at least one administrator. Make someone else an admin first.")
    # Row by row as well as by ON DELETE rules, so SQLite (foreign keys off by default) ends up the same.
    db.query(Wishlist).filter(Wishlist.user_id == user.id).delete(synchronize_session=False)
    db.query(PriceAlert).filter(PriceAlert.user_id == user.id).delete(synchronize_session=False)
    db.query(ProductInteraction).filter(ProductInteraction.user_id == user.id).delete(synchronize_session=False)
    db.query(UserPreference).filter(UserPreference.user_id == user.id).delete(synchronize_session=False)
    db.query(SearchHistory).filter(SearchHistory.user_id == user.id).update({SearchHistory.user_id: None}, synchronize_session=False)
    db.delete(user)
    db.commit()
    return {"deleted": True}


@router.patch("/me")
def update_me(payload: ProfileUpdateRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Update name, age or gender preference. Email and role cannot be changed here."""
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="Nothing to update")
    for field, value in changes.items():
        if value is None and field == "name":
            raise HTTPException(status_code=422, detail="Name cannot be empty")
        setattr(user, field, value)
    db.commit()
    db.refresh(user)
    return _profile(user, db)
