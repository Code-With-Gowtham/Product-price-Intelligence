"""Tests for the fixes to the open issues in docs/TEST_REPORT.md section 4 (December 2026)."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.config import settings
from backend.database import Base, get_db
from backend.main import app
from backend.models import (CachedResponse, PriceAlert, PriceHistory, Product, ProductInteraction, SearchHistory,
                            User, Wishlist)
from backend.scheduler import jobs
from backend.services import quickcommerce
from backend.services.product_matching import split_by_relevance
from backend.services.quickcommerce import _fixed_name, normalize_response, purge_expired_cache, supported_only
from backend.services.recommendation_model import build_recommendations
from backend.utils.security import create_access_token, hash_password


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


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


def _user(factory, email, role="user", password="right-password-1"):
    with factory() as db:
        user = User(name=email.split("@")[0].title(), email=email, password_hash=hash_password(password), role=role)
        db.add(user)
        db.commit()
        return user.id


def _auth(user_id):
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


# ------------------------------------------------------------------ #14 tests never use the real database

def test_tests_run_on_a_temporary_database():
    assert settings.database_url.startswith("sqlite:///") and "nexbuy-tests-" in settings.database_url
    assert settings.quickcommerce_base_url == "http://127.0.0.1:9"


# ------------------------------------------------------------------ #1 sign-in and sign-up limits

def test_login_locks_after_five_failures_and_says_when_to_retry(env):
    _user(env["factory"], "asha@example.com")
    c = env["client"]
    for _ in range(5):
        assert c.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong-password"}).status_code == 401
    blocked = c.post("/api/auth/login", json={"email": "ASHA@example.com", "password": "right-password-1"})
    assert blocked.status_code == 429  # even the right password, and the email's case does not matter
    assert 0 < int(blocked.headers["Retry-After"]) <= 15 * 60
    assert "Too many attempts" in blocked.json()["detail"]


def test_successful_login_clears_the_failure_count(env):
    _user(env["factory"], "ravi@example.com")
    c = env["client"]
    for _ in range(4):
        c.post("/api/auth/login", json={"email": "ravi@example.com", "password": "wrong-password"})
    assert c.post("/api/auth/login", json={"email": "ravi@example.com", "password": "right-password-1"}).status_code == 200
    for _ in range(4):
        assert c.post("/api/auth/login", json={"email": "ravi@example.com", "password": "wrong-password"}).status_code == 401


def test_unknown_email_failures_are_limited_too(env):
    c = env["client"]
    codes = [c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "whatever-1"}).status_code
             for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_sign_ups_are_limited_per_address(env):
    c = env["client"]
    body = {"password": "long-enough-1", "age": 25, "gender": "female"}
    codes = [c.post("/api/auth/register", json={**body, "name": f"Person {i}", "email": f"p{i}@example.com"}).status_code
             for i in range(11)]
    assert codes == [200] * 10 + [429]


# ------------------------------------------------------------------ #2 security headers and staying signed in

def test_pages_and_api_send_security_headers(env):
    for path in ("/", "/api/health"):
        headers = env["client"].get(path).headers
        csp = headers["Content-Security-Policy"]
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp.split("style-src")[0]
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["X-Frame-Options"] == "DENY"
        assert "Referrer-Policy" in headers and "Permissions-Policy" in headers


def test_api_docs_keep_working_without_the_strict_policy(env):
    response = env["client"].get("/docs")
    assert response.status_code == 200 and "Content-Security-Policy" not in response.headers
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_refresh_gives_a_new_token_only_for_a_valid_one(env):
    user_id = _user(env["factory"], "meera@example.com")
    c = env["client"]
    fresh = c.post("/api/auth/refresh", headers=_auth(user_id))
    assert fresh.status_code == 200 and fresh.json()["user"]["id"] == user_id
    assert c.get("/api/auth/me", headers={"Authorization": "Bearer " + fresh.json()["access_token"]}).status_code == 200
    assert c.post("/api/auth/refresh").status_code == 401
    assert c.post("/api/auth/refresh", headers={"Authorization": "Bearer not-a-token"}).status_code == 401


# ------------------------------------------------------------------ #6 other names for the same thing

def _offer(platform, name, price=50, brand=""):
    return {"external_id": f"{platform}-{name}", "name": name, "brand": brand, "quantity": None,
            "platform": platform, "selling_price": price, "mrp": None, "availability": "in_stock", "url": None}


def test_whole_wheat_flour_counts_as_atta():
    items = [_offer("Flipkart", f"Brand{i} Chakki Atta") for i in range(5)]
    items += [_offer("Amazon", "Natureland Organics Whole Wheat Flour 1kg"), _offer("Amazon", "Organic Aata 5kg"),
              _offer("Flipkart", "NAGA Maida")]
    main, related = split_by_relevance(items, "atta")
    assert {i["name"] for i in related} == {"NAGA Maida"}
    assert "Natureland Organics Whole Wheat Flour 1kg" in {i["name"] for i in main}


def test_dahi_counts_as_curd():
    items = [_offer("BlinkIt", f"Brand{i} Curd 400 g") for i in range(4)] + [_offer("Zepto", "Amul Masti Dahi 400 g"),
                                                                          _offer("Zepto", "Amul Butter 100 g")]
    main, related = split_by_relevance(items, "curd")
    assert "Amul Masti Dahi 400 g" in {i["name"] for i in main} and {i["name"] for i in related} == {"Amul Butter 100 g"}


# ------------------------------------------------------------------ #8 product picks are not all one brand

def test_one_brand_cannot_take_every_pick(env):
    with env["factory"]() as db:
        user = User(name="U", email="brand@example.com", password_hash="x")
        db.add(user)
        db.flush()
        db.add_all([SearchHistory(user_id=user.id, query="atta", result_count=8, created_at=_now())])
        for i, name in enumerate(["Aashirvaad Atta 1kg", "Aashirvaad Atta 5kg", "Aashirvaad Multigrain Atta 1kg",
                                  "Aashirvaad Select Atta 5kg", "Aashirvaad Sugar Release Atta 1kg", "Aashirvaad Organic Atta 5kg",
                                  "Fortune Chakki Atta 5kg", "Pillsbury Chakki Atta 5kg", "Annapurna Atta 5kg",
                                  "Patanjali Atta 5kg", "Nature Fresh Atta 5kg", "Rajdhani Atta 5kg"]):
            product = Product(external_id=f"p{i}", name=name, brand=name.split()[0])
            db.add(product)
            db.flush()
            db.add(PriceHistory(product_id=product.id, platform="BlinkIt", selling_price=60 + i, availability="in_stock",
                                observed_at=_now()))
        # The rest of a real catalog, so "atta" stands out the way it does among real products.
        for i, name in enumerate(["Amul Toned Milk", "India Gate Basmati Rice", "Bru Instant Coffee", "Tata Salt",
                                  "Lays Classic Chips", "Britannia Marie Biscuits", "Fortune Sunflower Oil", "Maggi Noodles",
                                  "Dettol Soap", "Colgate Toothpaste", "Surf Excel Detergent", "Red Label Tea"]):
            product = Product(external_id=f"other{i}", name=name, brand=name.split()[0])
            db.add(product)
            db.flush()
            db.add(PriceHistory(product_id=product.id, platform="BlinkIt", selling_price=40 + i, availability="in_stock",
                                observed_at=_now()))
        db.commit()
        brands = [p["brand"] for p in build_recommendations(db, user)["products"]]
    assert len(brands) == 8
    assert brands.count("Aashirvaad") == 2 and {"Fortune", "Pillsbury", "Annapurna", "Patanjali"} <= set(brands)


# ------------------------------------------------------------------ #10 admin account management

@pytest.fixture()
def admin_env(env):
    f = env["factory"]
    env["admin"] = _user(f, "admin@example.com", "admin")
    env["asha"] = _user(f, "asha@example.com")
    env["ravi"] = _user(f, "ravi@example.com")
    return env


def test_only_admins_can_manage_accounts(admin_env):
    c, asha = admin_env["client"], admin_env["asha"]
    assert c.get("/api/admin/users").status_code == 401
    assert c.get("/api/admin/users", headers=_auth(asha)).status_code == 403
    assert c.patch(f"/api/admin/users/{asha}", json={"role": "admin"}, headers=_auth(asha)).status_code == 403
    assert c.delete(f"/api/admin/users/{admin_env['ravi']}", headers=_auth(asha)).status_code == 403


def test_admin_lists_and_searches_accounts(admin_env):
    c, admin = admin_env["client"], admin_env["admin"]
    every = c.get("/api/admin/users", headers=_auth(admin)).json()
    assert every["total"] == 3 and every["me"] == admin
    assert {"id", "name", "email", "role", "created_at", "watchlist_items", "alerts"} <= set(every["users"][0])
    assert "password_hash" not in every["users"][0]
    found = c.get("/api/admin/users", params={"q": "RAVI"}, headers=_auth(admin)).json()
    assert [u["email"] for u in found["users"]] == ["ravi@example.com"]
    page = c.get("/api/admin/users", params={"limit": 2, "offset": 2}, headers=_auth(admin)).json()
    assert page["total"] == 3 and len(page["users"]) == 1


def test_admin_changes_roles_but_not_their_own(admin_env):
    c, admin, asha = admin_env["client"], admin_env["admin"], admin_env["asha"]
    promoted = c.patch(f"/api/admin/users/{asha}", json={"role": "admin"}, headers=_auth(admin))
    assert promoted.status_code == 200 and promoted.json()["role"] == "admin"
    assert c.get("/api/admin/users", headers=_auth(asha)).status_code == 200  # the new role works at once
    assert c.patch(f"/api/admin/users/{admin}", json={"role": "user"}, headers=_auth(admin)).status_code == 400
    assert c.patch(f"/api/admin/users/{asha}", json={"role": "owner"}, headers=_auth(admin)).status_code == 422
    assert c.patch("/api/admin/users/99999", json={"role": "user"}, headers=_auth(admin)).status_code == 404


def test_last_admin_rule_blocks_demotion_and_deletion(admin_env):
    # Over the API the "own account" rule already stops the last admin; this guards the helper
    # itself in case two admins demote each other at the same moment.
    from backend.routers.other import _ensure_another_admin
    from fastapi import HTTPException

    with admin_env["factory"]() as db:
        only_admin = db.get(User, admin_env["admin"])
        with pytest.raises(HTTPException) as refused:
            _ensure_another_admin(db, only_admin)
        assert refused.value.status_code == 409
        _ensure_another_admin(db, db.get(User, admin_env["asha"]))  # a normal user can always be changed


def test_deleting_an_account_removes_its_data_and_keeps_search_counts(admin_env):
    c, admin, asha = admin_env["client"], admin_env["admin"], admin_env["asha"]
    with admin_env["factory"]() as db:
        product = Product(external_id="x", name="Milk")
        db.add(product)
        db.flush()
        db.add_all([Wishlist(user_id=asha, product_id=product.id),
                    PriceAlert(user_id=asha, product_id=product.id, target_price=20),
                    ProductInteraction(user_id=asha, product_name="Milk", platform="BlinkIt"),
                    SearchHistory(user_id=asha, query="milk", result_count=3)])
        db.commit()
    assert c.delete(f"/api/admin/users/{admin}", headers=_auth(admin)).status_code == 400
    assert c.delete(f"/api/admin/users/{asha}", headers=_auth(admin)).json() == {"deleted": asha}
    with admin_env["factory"]() as db:
        assert db.get(User, asha) is None
        assert db.query(Wishlist).count() == db.query(PriceAlert).count() == db.query(ProductInteraction).count() == 0
        history = db.query(SearchHistory).one()
        assert history.user_id is None and history.query == "milk"
    assert c.delete(f"/api/admin/users/{asha}", headers=_auth(admin)).status_code == 404
    assert c.post("/api/auth/login", json={"email": "asha@example.com", "password": "right-password-1"}).status_code == 401


# ------------------------------------------------------------------ #11 one Watchlist row per product

def test_saving_the_same_product_twice_keeps_one_row(env):
    user_id = _user(env["factory"], "dup@example.com")
    with env["factory"]() as db:
        product = Product(external_id="dup", name="Milk")
        db.add(product)
        db.commit()
        product_id = product.id
    c = env["client"]
    first = c.post("/api/wishlist", params={"product_id": product_id}, headers=_auth(user_id)).json()
    second = c.post("/api/wishlist", params={"product_id": product_id}, headers=_auth(user_id)).json()
    assert first == second
    with env["factory"]() as db:
        assert db.query(Wishlist).count() == 1
        db.add(Wishlist(user_id=user_id, product_id=product_id))
        with pytest.raises(Exception):  # the database itself refuses a duplicate
            db.commit()


# ------------------------------------------------------------------ #16 stores and old cache rows

def test_only_the_stores_asked_for_are_kept():
    items = [{"platform": "blinkit"}, {"platform": "Swiggy"}, {"platform": "Zepto"}, {"platform": "Unknown"}]
    assert [i["platform"] for i in supported_only(items, ["BlinkIt", "Zepto"])] == ["BlinkIt", "Zepto", "Unknown"]


def test_search_drops_stores_nexbuy_does_not_support(env, monkeypatch):
    reply = {"data": {"results": {
        "BlinkIt": [{"id": "b1", "name": "Amul Milk 500 ml", "price": 28}],
        "Swiggy": [{"id": "s1", "name": "Amul Milk 500 ml", "price": 27}],
    }}}

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return reply

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(quickcommerce.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(quickcommerce.settings, "quickcommerce_api_key", "test-key")
    quickcommerce._memory_cache.clear()
    with env["factory"]() as db:
        result = asyncio.run(quickcommerce.group_search(db, "milk unique-store-test", 12.9, 77.5, ["Amazon", "BlinkIt"]))
    assert [i["platform"] for i in result["items"]] == ["BlinkIt"] and result["count"] == 1


def test_expired_cache_rows_are_deleted_by_the_nightly_job(env, monkeypatch):
    with env["factory"]() as db:
        db.add_all([CachedResponse(cache_key="old", payload={}, expires_at=_now() - timedelta(days=2)),
                    CachedResponse(cache_key="new", payload={}, expires_at=_now() + timedelta(minutes=10))])
        db.commit()
        quickcommerce._memory_cache["gone"] = (_now() - timedelta(minutes=1), {})
        assert purge_expired_cache(db) == 1
        assert [row.cache_key for row in db.query(CachedResponse)] == ["new"]
        assert "gone" not in quickcommerce._memory_cache
        db.add(CachedResponse(cache_key="old2", payload={}, expires_at=_now() - timedelta(hours=1)))
        db.commit()
        monkeypatch.setattr(jobs.settings, "quickcommerce_api_key", "")
        assert asyncio.run(jobs.refresh_daily_prices(db))["purged_cache"] == 1


# ------------------------------------------------------------------ #17 a letter typed for the digit 1

def test_letter_l_for_one_is_fixed_only_when_the_size_field_agrees():
    assert _fixed_name("Superior MP Chakki Atta - l kg (Godihittu)", "1 kg") == "Superior MP Chakki Atta - 1 kg (Godihittu)"
    assert _fixed_name("Fresh Milk l L pouch", "1000 ml") == "Fresh Milk 1 L pouch"
    assert _fixed_name("Superior MP Chakki Atta - l kg", "5 kg") == "Superior MP Chakki Atta - l kg"
    assert _fixed_name("Pull kg", "1 kg") == "Pull kg" and _fixed_name("Atta l kg", None) == "Atta l kg"
    item = normalize_response([{"id": "1", "name": "Superior MP Chakki Atta - l kg", "quantity": "1 kg", "price": 60}],
                              "BlinkIt")[0]
    assert item["name"] == "Superior MP Chakki Atta - 1 kg"


# ------------------------------------------------------------------ #7 found while running the nightly job end to end

def test_nightly_job_saves_one_price_per_listing_even_when_searches_overlap(env, monkeypatch):
    # Live data: "atta" and a watched atta's own name both return that atta, which was saved twice a night.
    with env["factory"]() as db:
        user = User(name="Owl", email="owl@example.com", password_hash="x")
        product = Product(external_id="flip-1", name="Hunza Zero Grain Atta 2.5 KG")
        db.add_all([user, product])
        db.flush()
        db.add_all([Wishlist(user_id=user.id, product_id=product.id),
                    SearchHistory(user_id=user.id, query="atta", result_count=2, created_at=_now())])
        db.commit()
        offers = [{"external_id": "flip-1", "name": "Hunza Zero Grain Atta 2.5 KG", "platform": "Flipkart",
                   "selling_price": 474.0, "availability": "in_stock"},
                  {"external_id": "blink-9", "name": "Organic Atta 1 kg", "platform": "BlinkIt",
                   "selling_price": 74.0, "availability": "in_stock"}]

        async def fake_group_search(db, query, *args, **kwargs):
            return {"query": query, "count": len(offers), "items": [dict(o) for o in offers]}

        monkeypatch.setattr(jobs, "group_search", fake_group_search)
        monkeypatch.setattr(jobs.settings, "quickcommerce_api_key", "test-key")
        result = asyncio.run(jobs.refresh_daily_prices(db))
        assert result["refreshed"] == 2
        assert db.query(PriceHistory).count() == 2
