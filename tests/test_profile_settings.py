"""The profile page's settings: preferences, activity summary, password, history and account deletion."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import (PriceAlert, Product, ProductInteraction, SearchHistory, User, UserPreference,
                            Wishlist)
from backend.utils.security import create_access_token, hash_password, verify_password

PASSWORD = "right-password-1"


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    yield {"client": TestClient(app), "factory": factory}
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def _user(factory, email="asha@example.com", role="user"):
    with factory() as db:
        user = User(name="Asha", email=email, password_hash=hash_password(PASSWORD), age=30, gender="female", role=role)
        db.add(user)
        db.commit()
        return user.id, {"Authorization": f"Bearer {create_access_token(str(user.id))}"}


def _activity(factory, user_id):
    with factory() as db:
        product = Product(external_id=f"p-{user_id}", name="Milk")
        db.add(product)
        db.flush()
        db.add_all([
            Wishlist(user_id=user_id, product_id=product.id),
            PriceAlert(user_id=user_id, product_id=product.id, target_price=20, enabled=True),
            SearchHistory(user_id=user_id, query="milk", result_count=4),
            SearchHistory(user_id=user_id, query="rice", result_count=4),
            ProductInteraction(user_id=user_id, search_query="milk", product_name="Milk", platform="Amazon"),
        ])
        db.commit()


def test_preferences_have_defaults_and_save_partially(env):
    _, headers = _user(env["factory"])
    c = env["client"]
    assert c.get("/api/auth/me", headers=headers).json()["preferences"] == {
        "avatar_color": "blue", "preferred_stores": [], "default_sort": "relevance", "in_stock_only": False,
        "city": "Bengaluru"}
    saved = c.patch("/api/auth/me/preferences", json={"avatar_color": "rose", "preferred_stores": ["zepto", "Amazon"]},
                    headers=headers).json()
    assert saved["avatar_color"] == "rose" and saved["preferred_stores"] == ["Amazon", "Zepto"]  # known spelling and order
    saved = c.patch("/api/auth/me/preferences", json={"default_sort": "price-asc", "in_stock_only": True}, headers=headers).json()
    assert saved == {"avatar_color": "rose", "preferred_stores": ["Amazon", "Zepto"], "default_sort": "price-asc", "in_stock_only": True,
                     "city": "Bengaluru"}
    assert c.get("/api/auth/me", headers=headers).json()["preferences"] == saved


@pytest.mark.parametrize("body", [
    {"avatar_color": "neon"}, {"default_sort": "random"}, {"preferred_stores": ["Myntra"]}, {}, {"in_stock_only": "maybe"},
])
def test_bad_preferences_are_refused(env, body):
    _, headers = _user(env["factory"])
    assert env["client"].patch("/api/auth/me/preferences", json=body, headers=headers).status_code == 422


def test_preferences_and_summary_need_sign_in(env):
    c = env["client"]
    assert c.patch("/api/auth/me/preferences", json={"avatar_color": "rose"}).status_code == 401
    assert c.get("/api/auth/me/summary").status_code == 401


def test_summary_counts_only_your_own_activity(env):
    me, headers = _user(env["factory"])
    other, _ = _user(env["factory"], "ravi@example.com")
    _activity(env["factory"], me)
    _activity(env["factory"], other)
    summary = env["client"].get("/api/auth/me/summary", headers=headers).json()
    assert {k: summary[k] for k in ("watchlist", "active_alerts", "alerts_reached", "searches", "product_clicks")} == {
        "watchlist": 1, "active_alerts": 1, "alerts_reached": 0, "searches": 2, "product_clicks": 1}
    assert summary["last_search_at"].endswith("Z")


def test_change_password_checks_the_current_one(env):
    user_id, headers = _user(env["factory"])
    c = env["client"]
    wrong = c.post("/api/auth/me/password", json={"current_password": "nope", "new_password": "another-pass-9"}, headers=headers)
    assert wrong.status_code == 400 and "not correct" in wrong.json()["detail"]
    same = c.post("/api/auth/me/password", json={"current_password": PASSWORD, "new_password": PASSWORD}, headers=headers)
    assert same.status_code == 422
    short = c.post("/api/auth/me/password", json={"current_password": PASSWORD, "new_password": "short"}, headers=headers)
    assert short.status_code == 422
    ok = c.post("/api/auth/me/password", json={"current_password": PASSWORD, "new_password": "another-pass-9"}, headers=headers)
    assert ok.status_code == 200
    with env["factory"]() as db:
        assert verify_password("another-pass-9", db.get(User, user_id).password_hash)
    assert c.post("/api/auth/login", json={"email": "asha@example.com", "password": "another-pass-9"}).status_code == 200


def test_wrong_current_passwords_are_rate_limited(env):
    _, headers = _user(env["factory"])
    codes = [env["client"].post("/api/auth/me/password", json={"current_password": f"guess-{n}", "new_password": "another-pass-9"},
                                headers=headers).status_code for n in range(12)]
    assert 429 in codes


def test_clear_history_keeps_watchlist_and_alerts(env):
    me, headers = _user(env["factory"])
    _activity(env["factory"], me)
    result = env["client"].delete("/api/auth/me/history", headers=headers).json()
    assert result == {"searches_cleared": 2, "clicks_cleared": 1}
    with env["factory"]() as db:
        assert db.query(SearchHistory).filter(SearchHistory.user_id == me).count() == 0
        assert db.query(SearchHistory).count() == 2  # still counted anonymously
        assert db.query(Wishlist).count() == 1 and db.query(PriceAlert).count() == 1


def test_delete_account_needs_the_password_and_removes_everything(env):
    me, headers = _user(env["factory"])
    _activity(env["factory"], me)
    c = env["client"]
    c.patch("/api/auth/me/preferences", json={"avatar_color": "green"}, headers=headers)
    assert c.request("DELETE", "/api/auth/me", json={"password": "nope"}, headers=headers).status_code == 400
    assert c.request("DELETE", "/api/auth/me", json={"password": PASSWORD}, headers=headers).json() == {"deleted": True}
    with env["factory"]() as db:
        assert db.get(User, me) is None
        assert db.query(Wishlist).count() == db.query(PriceAlert).count() == db.query(ProductInteraction).count() == 0
        assert db.query(UserPreference).count() == 0
        assert db.query(SearchHistory).filter(SearchHistory.user_id.isnot(None)).count() == 0
    assert c.get("/api/auth/me", headers=headers).status_code == 401


def test_last_admin_cannot_delete_their_own_account(env):
    _, headers = _user(env["factory"], "boss@example.com", role="admin")
    response = env["client"].request("DELETE", "/api/auth/me", json={"password": PASSWORD}, headers=headers)
    assert response.status_code == 409


def test_insights_show_only_your_own_activity(env):
    from datetime import datetime, timedelta
    from backend.models import PriceHistory

    me, headers = _user(env["factory"])
    other, _ = _user(env["factory"], "ravi@example.com")
    _activity(env["factory"], me)
    _activity(env["factory"], other)
    with env["factory"]() as db:
        saved = db.query(Wishlist).filter(Wishlist.user_id == me).one()
        saved.created_at = datetime.utcnow() - timedelta(days=3)
        db.add_all([
            PriceHistory(product_id=saved.product_id, platform="Zepto", selling_price=30, availability="in_stock",
                         observed_at=datetime.utcnow() - timedelta(days=4)),
            PriceHistory(product_id=saved.product_id, platform="Zepto", selling_price=26, availability="in_stock",
                         observed_at=datetime.utcnow() - timedelta(days=1)),
            SearchHistory(user_id=me, query="Milk", result_count=4),
        ])
        db.commit()
    data = env["client"].get("/api/auth/me/insights", headers=headers).json()
    assert data["searches"] == 3 and data["products_opened"] == 1 and data["watchlist"] == 1
    assert data["top_searches"][0] == {"query": "milk", "count": 2}
    assert data["stores_opened"] == [{"platform": "Amazon", "count": 1}]
    assert data["watchlist_moves"][0]["saved_price"] == 30 and data["watchlist_moves"][0]["latest_price"] == 26
    assert data["watchlist_drop_total"] == 4 and data["watchlist_drops"] == 1
    summary = env["client"].get("/api/auth/me/summary", headers=headers).json()
    assert summary["recent_searches"] == ["Milk", "rice"]  # newest first, "milk" and "Milk" are one search
    assert env["client"].get("/api/auth/me/insights").status_code == 401
