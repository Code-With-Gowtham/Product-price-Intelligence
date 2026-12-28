import asyncio
from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceAlert, PriceHistory, Product, SearchHistory, User, Wishlist
from backend.routers import products as products_router
from backend.scheduler import jobs
from backend.services.price_tracking import record_price_observations
from backend.utils.security import create_access_token


def _session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _user() -> User:
    return User(
        name="Price alert test",
        email=f"price-alert-{uuid4().hex}@example.test",
        password_hash="test-hash",
    )


def _offer(external_id: str, name: str, price: float) -> dict:
    return {
        "external_id": external_id,
        "name": name,
        "brand": "Sample Brand",
        "category": "Sample category",
        "quantity": "1 unit",
        "image_url": None,
        "platform": "Amazon",
        "mrp": price + 20,
        "selling_price": price,
        "discount_percent": None,
        "availability": "in_stock",
        "delivery_fee": 0,
        "url": "https://example.test/product",
    }


def test_live_price_triggers_one_shot_alert_and_records_observation():
    engine, session_factory = _session_factory()
    try:
        with session_factory() as db:
            user = _user()
            product = Product(external_id="sample-watch", name="Sample watch")
            db.add_all([user, product])
            db.flush()
            alert = PriceAlert(user_id=user.id, product_id=product.id, target_price=100)
            db.add(alert)
            db.commit()

            first_result = record_price_observations(db, [_offer("sample-watch", "Sample watch", 90)])
            db.refresh(alert)
            assert first_result[0]["product_id"] == product.id
            assert alert.enabled is False
            assert alert.triggered_price == 90
            assert alert.last_triggered_at is not None

            record_price_observations(db, [_offer("sample-watch", "Sample watch", 80)])
            db.refresh(alert)
            assert alert.triggered_price == 90
            assert db.query(PriceHistory).filter_by(product_id=product.id).count() == 2
    finally:
        engine.dispose()


def test_daily_refresh_includes_search_history_and_watchlist_once(monkeypatch):
    engine, session_factory = _session_factory()
    try:
        with session_factory() as db:
            user = _user()
            wishlisted_product = Product(external_id="wishlisted-camera", name="Wishlisted camera")
            db.add_all([user, wishlisted_product])
            db.flush()
            db.add_all([
                Wishlist(user_id=user.id, product_id=wishlisted_product.id),
                PriceAlert(user_id=user.id, product_id=wishlisted_product.id, target_price=80),
                SearchHistory(user_id=user.id, query="Wireless headphones", result_count=3),
                SearchHistory(user_id=user.id, query="wireless headphones", result_count=2),
            ])
            db.commit()

            called_queries = []

            async def fake_group_search(db, query, lat, lon, platforms, pincode=None, limit=30, page=1, fresh=False, city=None, saved_only=False):
                called_queries.append(query)
                if query == "Wishlisted camera":
                    return {"items": [_offer("wishlisted-camera", query, 75)], "count": 1}
                return {"items": [_offer("searched-headphones", query, 120)], "count": 1}

            monkeypatch.setattr(jobs, "group_search", fake_group_search)
            monkeypatch.setattr(jobs.settings, "quickcommerce_api_key", "test-api-key")

            result = asyncio.run(jobs.refresh_daily_prices(db))

            assert result == {"queries": 2, "refreshed": 2, "purged_cache": 0}
            assert set(called_queries) == {"Wishlisted camera", "Wireless headphones"}
            alert = db.query(PriceAlert).filter_by(product_id=wishlisted_product.id).one()
            assert alert.enabled is False
            assert alert.triggered_price == 75
    finally:
        engine.dispose()


def test_alert_api_updates_and_returns_only_signed_in_users_alerts():
    engine, session_factory = _session_factory()

    def override_get_db():
        with session_factory() as db:
            yield db

    with session_factory() as db:
        user = _user()
        product = Product(external_id="alert-api-watch", name="Alert API watch")
        db.add_all([user, product])
        db.flush()
        db.add(PriceHistory(
            product_id=product.id,
            platform="Amazon",
            selling_price=75,
            observed_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        db.commit()
        user_id = user.id
        product_id = product.id

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            headers = {"Authorization": f"Bearer {create_access_token(str(user_id))}"}
            created = client.post(
                "/api/alerts",
                headers=headers,
                json={"product_id": product_id, "target_price": 80},
            )
            assert created.status_code == 200
            assert created.json()["enabled"] is False
            assert created.json()["triggered_price"] == 75

            listed = client.get("/api/alerts", headers=headers)
            assert listed.status_code == 200
            assert listed.json()["items"][0]["product_name"] == "Alert API watch"
            assert listed.json()["items"][0]["triggered_price"] == 75

            updated = client.post(
                "/api/alerts",
                headers=headers,
                json={"product_id": product_id, "target_price": 50},
            )
            assert updated.status_code == 200
            assert updated.json()["enabled"] is True
            assert updated.json()["triggered_at"] is None

            deleted = client.delete(f"/api/alerts/{updated.json()['id']}", headers=headers)
            assert deleted.status_code == 200
            assert client.get("/api/alerts", headers=headers).json()["items"] == []
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def test_live_search_persists_products_for_watchlist_and_alert_controls(monkeypatch):
    engine, session_factory = _session_factory()

    def override_get_db():
        with session_factory() as db:
            yield db

    with session_factory() as db:
        user = _user()
        db.add(user)
        db.commit()
        user_id = user.id

    async def fake_group_search(db, query, lat, lon, platforms, pincode=None, limit=30, page=1, city=None, saved_only=False):
        return {"items": [_offer("search-result-1", "Sample headphones", 99)], "count": 1}

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            response = client.get(
                "/api/products/search?q=sample%20headphones",
                headers={"Authorization": f"Bearer {create_access_token(str(user_id))}"},
            )
            assert response.status_code == 200
            data = response.json()
            product_id = data["items"][0]["product_id"]
            assert product_id > 0
            assert data["groups"][0]["offers"][0]["product_id"] == product_id

            with session_factory() as db:
                product = db.get(Product, product_id)
                observation = db.query(PriceHistory).filter_by(product_id=product_id).one()
                assert product.name == "Sample headphones"
                assert observation.selling_price == 99
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()
