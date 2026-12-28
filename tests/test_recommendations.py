from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import ProductInteraction, SearchHistory, User
from backend.routers import products as products_router
from backend.services.recommendation_model import build_recommendations


def _session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _user(email: str, age: int = 28, gender: str = "female") -> User:
    return User(
        name="Recommendation test",
        email=email,
        password_hash="test-hash",
        age=age,
        gender=gender,
    )


def test_recommender_ranks_candidates_from_search_and_click_signals():
    engine, session_factory = _session_factory()
    try:
        with session_factory() as db:
            user = _user("user@example.test")
            other_users = [_user(f"other-{index}@example.test") for index in range(2)]
            db.add_all([user, *other_users])
            db.flush()
            db.add_all([
                SearchHistory(user_id=user.id, query="trail running shoes", result_count=4),
                ProductInteraction(
                    user_id=user.id,
                    search_query="trail running shoes",
                    product_name="Trail Running Shoes",
                    brand="Acme",
                    category="Running footwear",
                    platform="Amazon",
                ),
            ])
            for other_user in other_users:
                db.add_all([
                    SearchHistory(user_id=other_user.id, query="trail running backpack", result_count=5),
                    SearchHistory(user_id=other_user.id, query="espresso coffee machine", result_count=5),
                    ProductInteraction(
                        user_id=other_user.id,
                        search_query="trail running backpack",
                        product_name="Trail Running Backpack",
                        brand="Acme",
                        category="Outdoor running gear",
                        platform="Amazon",
                    ),
                    ProductInteraction(
                        user_id=other_user.id,
                        search_query="espresso coffee machine",
                        product_name="Espresso Coffee Machine",
                        brand="Kitchen Co",
                        category="Kitchen appliance",
                        platform="Flipkart",
                    ),
                ])
            db.commit()

            recommendations = build_recommendations(db, user, limit=20)

            ranked_queries = [item["search_query"] for item in recommendations["items"]]
            assert recommendations["model"] == "tfidf_content_similarity"
            assert recommendations["learning_status"] == "personalized"
            assert recommendations["behavior_events"] == 2
            assert ranked_queries[0] == "trail running backpack"
            assert ranked_queries.index("trail running backpack") < ranked_queries.index("espresso coffee machine")
            assert "trail running shoes" not in ranked_queries
    finally:
        engine.dispose()


def test_recommender_hides_shared_candidates_with_only_one_other_user():
    engine, session_factory = _session_factory()
    try:
        with session_factory() as db:
            user = _user("user@example.test")
            other_user = _user("other@example.test")
            db.add_all([user, other_user])
            db.flush()
            db.add(SearchHistory(
                user_id=other_user.id,
                query="rare private search",
                result_count=5,
            ))
            db.commit()

            recommendations = build_recommendations(db, user)

            assert recommendations["learning_status"] == "cold_start"
            assert all(item["search_query"] != "rare private search" for item in recommendations["items"])
    finally:
        engine.dispose()


def test_authenticated_searches_and_product_clicks_feed_recommendations(monkeypatch):
    engine, session_factory = _session_factory()

    def override_get_db():
        with session_factory() as db:
            yield db

    async def fake_group_search(db, query, lat, lon, platforms, pincode=None, limit=30, page=1, city=None, saved_only=False):
        return {
            "count": 1,
            "items": [{
                "external_id": "amazon-test-product",
                "name": "Trail Running Shoes",
                "brand": "Acme",
                "category": "Running footwear",
                "quantity": "1 pair",
                "image_url": None,
                "platform": "Amazon",
                "mrp": 120.0,
                "selling_price": 100.0,
                "discount_percent": None,
                "availability": "in_stock",
                "delivery_fee": None,
                "url": "https://www.amazon.in/dp/B000123456",
                "last_updated": datetime.now(timezone.utc).isoformat(),
            }],
        }

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            registration = client.post("/api/auth/register", json={
                "name": "Recommendation test",
                "email": f"recommendation-events-{uuid4().hex}@example.com",
                "password": "test-password-123",
                "age": 28,
                "gender": "female",
            })
            assert registration.status_code == 200
            token = registration.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            unauthenticated_click = client.post("/api/recommendations/interactions", json={
                "search_query": "trail running shoes",
                "product_name": "Trail Running Shoes",
                "platform": "Amazon",
            })
            assert unauthenticated_click.status_code == 401

            search = client.get(
                "/api/products/search?q=trail%20running%20shoes",
                headers=headers,
            )
            assert search.status_code == 200

            stale_token_search = client.get(
                "/api/products/search?q=running%20backpack",
                headers={"Authorization": "Bearer expired-token"},
            )
            assert stale_token_search.status_code == 200

            click = client.post("/api/recommendations/interactions", headers=headers, json={
                "search_query": "trail running shoes",
                "product_name": "Trail Running Shoes",
                "brand": "Acme",
                "category": "Running footwear",
                "platform": "Amazon",
            })
            assert click.status_code == 201

            recommendations = client.get("/api/recommendations", headers=headers)
            assert recommendations.status_code == 200
            data = recommendations.json()
            assert data["learning_status"] == "personalized"
            assert data["behavior_events"] == 2

            with session_factory() as db:
                user = db.query(User).filter_by(email=registration.json()["user"]["email"]).one()
                search_history = db.query(SearchHistory).filter_by(
                    user_id=user.id,
                    query="trail running shoes",
                ).one()
                anonymous_search = db.query(SearchHistory).filter_by(
                    user_id=None,
                    query="running backpack",
                ).one()
                interaction = db.query(ProductInteraction).filter_by(user_id=user.id).one()
                assert search_history.query == "trail running shoes"
                assert anonymous_search.result_count == 1
                assert interaction.product_name == "Trail Running Shoes"
                assert interaction.platform == "Amazon"
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()
