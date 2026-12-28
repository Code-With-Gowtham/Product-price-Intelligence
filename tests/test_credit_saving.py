"""The four protections for the limited store API credits.

1. The nightly refresh is off by default and capped when on.
2. Near-identical searches share one saved reply.
3. Saved prices answer a search first; "live" asks the stores.
4. The credit guard stops paid calls near the reserve or at the daily limit.
"""
import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import ApiCall, PriceHistory, Product, SearchHistory, User
from backend.routers import products as products_router
from backend.scheduler import jobs
from backend.services import quickcommerce
from backend.services.quickcommerce import CreditGuardError, credit_status, query_words
from backend.utils.security import hash_password


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    quickcommerce._memory_cache.clear()
    yield {"client": TestClient(app), "factory": factory}
    app.dependency_overrides.pop(get_db, None)
    quickcommerce._memory_cache.clear()
    engine.dispose()


def _now():
    return datetime.utcnow()


def _save_products(factory, names, hours_old=1, platform="Amazon", prefix="real"):
    with factory() as db:
        for index, name in enumerate(names):
            product = Product(external_id=f"{prefix}-{index}", name=name, brand="Brand")
            db.add(product)
            db.flush()
            db.add(PriceHistory(product_id=product.id, platform=platform, selling_price=100 + index, mrp=200,
                                availability="in_stock", observed_at=_now() - timedelta(hours=hours_old),
                                source_url="https://www.amazon.in/item"))
        db.commit()


def _fake_store(monkeypatch, reply):
    calls = []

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
            calls.append(kwargs.get("params"))
            return FakeResponse()

    monkeypatch.setattr(quickcommerce.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(quickcommerce.settings, "quickcommerce_api_key", "test-key")
    return calls


STORE_REPLY = {"credits_remaining": 40, "data": {"credit_cost": 3, "failed_platforms": ["Zepto"], "results": {
    "Amazon": [{"id": "a1", "name": "Dell Laptop 15", "price": 50000}],
}}}


# ---------------------------------------------------------------- 1. nightly refresh

def _user_with_search(factory, query="milk"):
    with factory() as db:
        user = User(name="Asha", email="asha@example.com", password_hash=hash_password("right-password-1"))
        db.add(user)
        db.flush()
        db.add(SearchHistory(user_id=user.id, query=query, result_count=5))
        db.commit()


def test_nightly_refresh_is_off_by_default(env, monkeypatch):
    monkeypatch.delenv("NIGHTLY_REFRESH_ENABLED", raising=False)
    from backend.config import Settings
    assert Settings(_env_file=None).nightly_refresh_enabled is False
    monkeypatch.setattr(jobs.settings, "nightly_refresh_enabled", False)
    _user_with_search(env["factory"])

    async def must_not_run(*args, **kwargs):
        raise AssertionError("the store API must not be called")

    monkeypatch.setattr(jobs, "group_search", must_not_run)
    with env["factory"]() as db:
        result = asyncio.run(jobs.refresh_daily_prices(db))
    assert result["disabled"] is True and result["refreshed"] == 0


def test_nightly_refresh_is_capped_when_on(env, monkeypatch):
    with env["factory"]() as db:
        user = User(name="Asha", email="asha@example.com", password_hash=hash_password("right-password-1"))
        db.add(user)
        db.flush()
        for query in ["milk", "rice", "coffee", "atta", "tea"]:
            db.add(SearchHistory(user_id=user.id, query=query, result_count=5))
        db.commit()
    monkeypatch.setattr(jobs.settings, "nightly_refresh_enabled", True)
    monkeypatch.setattr(jobs.settings, "nightly_refresh_max_queries", 2)
    monkeypatch.setattr(jobs.settings, "quickcommerce_api_key", "test-key")
    searched = []

    async def fake_group_search(db, query, *args, **kwargs):
        searched.append(query)
        return {"items": [], "cached": False}

    monkeypatch.setattr(jobs, "group_search", fake_group_search)
    with env["factory"]() as db:
        assert asyncio.run(jobs.refresh_daily_prices(db))["refreshed"] == 2
    assert len(searched) == 2


def test_nightly_refresh_stops_at_the_credit_guard(env, monkeypatch):
    with env["factory"]() as db:
        user = User(name="Asha", email="asha@example.com", password_hash=hash_password("right-password-1"))
        db.add(user)
        db.flush()
        for query in ["milk", "rice", "coffee"]:
            db.add(SearchHistory(user_id=user.id, query=query, result_count=5))
        db.commit()
    monkeypatch.setattr(jobs.settings, "nightly_refresh_enabled", True)
    monkeypatch.setattr(jobs.settings, "quickcommerce_api_key", "test-key")
    tried = []

    async def guarded(db, query, *args, **kwargs):
        tried.append(query)
        raise CreditGuardError("paused")

    monkeypatch.setattr(jobs, "group_search", guarded)
    with env["factory"]() as db:
        asyncio.run(jobs.refresh_daily_prices(db))
    assert len(tried) == 1  # stops at the first refusal instead of trying every query


# ---------------------------------------------------------------- 2. shared saved replies

@pytest.mark.parametrize("query, words", [
    ("Laptops", ["laptop"]), ("laptop", ["laptop"]), ("T-Shirt", ["t", "shirt"]), ("t shirt", ["t", "shirt"]),
    ("Glass", ["glass"]), ("bus", ["bus"]), ("  Basmati   RICE ", ["basmati", "rice"]),
])
def test_query_words_ignore_case_spacing_and_plurals(query, words):
    assert query_words(query) == words


def test_near_identical_searches_share_one_paid_call(env, monkeypatch):
    calls = _fake_store(monkeypatch, STORE_REPLY)
    with env["factory"]() as db:
        asyncio.run(quickcommerce.group_search(db, "Laptops", 12.9, 77.5, ["Amazon"]))
        second = asyncio.run(quickcommerce.group_search(db, "laptop", 12.9, 77.5, ["Amazon"]))
        assert second["cached"] is True
        asyncio.run(quickcommerce.group_search(db, "laptop", 12.9, 77.5, ["Amazon"], fresh=True))
    assert len(calls) == 2  # the near-repeat was free; fresh=True asked the stores again


def test_saved_replies_last_a_day_by_default(monkeypatch):
    monkeypatch.delenv("CACHE_EXPIRE_MINUTES", raising=False)
    from backend.config import Settings
    assert Settings(_env_file=None).cache_expire_minutes == 1440


# ---------------------------------------------------------------- 3. saved prices first

def test_search_answers_from_saved_prices_without_the_store_api(env, monkeypatch):
    _save_products(env["factory"], ["Dell Laptop 15", "HP Laptop 14", "Asus Laptop", "Lenovo Laptop", "Laptop Bag"])
    monkeypatch.setattr(products_router.settings, "saved_results_first", True)

    async def must_not_run(*args, **kwargs):
        raise AssertionError("the store API must not be called")

    monkeypatch.setattr(products_router, "group_search", must_not_run)
    response = env["client"].get("/api/products/search", params={"q": "Laptops"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["source"] == "saved" and data["saved_at"] and data["count"] == 5
    with env["factory"]() as db:
        assert db.query(SearchHistory).count() == 1
        assert db.query(PriceHistory).count() == 5  # no new prices are made up from saved ones


def test_old_sample_or_thin_saved_prices_do_not_replace_a_live_search(env, monkeypatch):
    _save_products(env["factory"], ["Dell Laptop", "HP Laptop", "Asus Laptop", "Acer Laptop"], hours_old=24 * 8)
    _save_products(env["factory"], ["Milk A", "Milk B", "Milk C", "Milk D"], prefix="seed")
    _save_products(env["factory"], ["Coffee A", "Coffee B"], prefix="cof")
    monkeypatch.setattr(products_router.settings, "saved_results_first", True)
    asked = []

    async def fake_group_search(db, query, *args, **kwargs):
        asked.append(query)
        return {"query": query, "count": 0, "items": [], "cached": False}

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    for query in ["laptop", "milk", "coffee"]:
        assert env["client"].get("/api/products/search", params={"q": query}).json()["source"] == "live"
    assert asked == ["laptop", "milk", "coffee"]


def test_saved_prices_from_earlier_in_the_week_answer_without_the_stores(env, monkeypatch):
    _save_products(env["factory"], ["Dell Laptop", "HP Laptop", "Asus Laptop", "Acer Laptop"], hours_old=30)
    monkeypatch.setattr(products_router.settings, "saved_results_first", True)
    asked = []

    async def fake_group_search(db, query, *args, **kwargs):
        asked.append(query)
        return {"query": query, "count": 0, "items": [], "cached": False}

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    data = env["client"].get("/api/products/search", params={"q": "laptop"}).json()
    assert data["source"] == "saved" and data["count"] == 4 and asked == []


def test_get_live_prices_asks_the_stores_even_with_saved_prices(env, monkeypatch):
    _save_products(env["factory"], ["Dell Laptop", "HP Laptop", "Asus Laptop", "Acer Laptop"])
    monkeypatch.setattr(products_router.settings, "saved_results_first", True)
    seen = {}

    async def fake_group_search(db, query, *args, **kwargs):
        seen.update(kwargs)
        return {"query": query, "count": 0, "items": [], "cached": False}

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    headers = {"Authorization": f"Bearer {_admin_token(env['factory'], role='user', email='shopper@example.com')}"}
    data = env["client"].get("/api/products/search", params={"q": "laptop", "live": "true"}, headers=headers).json()
    assert data["source"] == "live" and seen.get("fresh") is True


# ---------------------------------------------------------------- 4. credit guard

def test_each_paid_call_is_recorded_with_its_credits(env, monkeypatch):
    _fake_store(monkeypatch, STORE_REPLY)
    with env["factory"]() as db:
        asyncio.run(quickcommerce.group_search(db, "laptop", 12.9, 77.5, ["Amazon"]))
        call = db.query(ApiCall).one()
        assert (call.query, call.credit_cost, call.credits_remaining) == ("laptop", 3, 40)
        status = credit_status(db)
        assert status["credits_remaining"] == 40 and status["calls_today"] == 1


def test_guard_stops_paid_calls_at_the_credit_reserve(env, monkeypatch):
    calls = _fake_store(monkeypatch, STORE_REPLY)
    monkeypatch.setattr(quickcommerce.settings, "api_credit_reserve", 10)
    with env["factory"]() as db:
        db.add(ApiCall(query="old", credit_cost=4, credits_remaining=10, created_at=_now() - timedelta(days=2)))
        db.commit()
        with pytest.raises(CreditGuardError, match="only 10 store API credits"):
            asyncio.run(quickcommerce.group_search(db, "laptop", 12.9, 77.5, ["Amazon"]))
    assert calls == []


def test_no_daily_limit_by_default_but_the_reserve_still_holds(env, monkeypatch):
    from backend.config import Settings
    assert Settings.model_fields["api_daily_call_limit"].default == 0
    monkeypatch.setattr(quickcommerce.settings, "api_daily_call_limit", 0)
    monkeypatch.setattr(quickcommerce.settings, "api_credit_reserve", 2)
    with env["factory"]() as db:
        db.add_all([ApiCall(query=f"q{n}", credit_cost=3, credits_remaining=90) for n in range(50)])
        db.commit()
        quickcommerce.check_credit_guard(db)  # 50 calls today: still allowed
        db.add(ApiCall(query="last", credit_cost=3, credits_remaining=2))
        db.commit()
        with pytest.raises(quickcommerce.CreditGuardError):
            quickcommerce.check_credit_guard(db)


def test_guard_stops_paid_calls_at_the_daily_limit(env, monkeypatch):
    calls = _fake_store(monkeypatch, STORE_REPLY)
    monkeypatch.setattr(quickcommerce.settings, "api_daily_call_limit", 2)
    with env["factory"]() as db:
        db.add(ApiCall(query="yesterday", credit_cost=4, credits_remaining=80, created_at=_now() - timedelta(days=1)))
        db.commit()
        asyncio.run(quickcommerce.group_search(db, "rice", 12.9, 77.5, ["Amazon"]))
        asyncio.run(quickcommerce.group_search(db, "milk", 12.9, 77.5, ["Amazon"]))
        assert asyncio.run(quickcommerce.group_search(db, "rice", 12.9, 77.5, ["Amazon"]))["cached"] is True
        with pytest.raises(CreditGuardError, match="daily limit of 2"):
            asyncio.run(quickcommerce.group_search(db, "coffee", 12.9, 77.5, ["Amazon"]))
    assert len(calls) == 2  # saved replies are still served after the limit


def test_paused_search_falls_back_to_saved_prices_of_any_age(env, monkeypatch):
    _save_products(env["factory"], ["Dell Laptop", "HP Laptop", "Asus Laptop", "Acer Laptop"], hours_old=72)

    async def paused(*args, **kwargs):
        raise CreditGuardError("Live search is paused for today.")

    monkeypatch.setattr(products_router, "group_search", paused)
    data = env["client"].get("/api/products/search", params={"q": "laptop"}).json()
    # Shoppers get a plain message; the credit details stay in the log and the admin dashboard.
    assert data["source"] == "saved" and data["live_paused"] == "Live prices are paused for now."
    response = env["client"].get("/api/products/search", params={"q": "sunscreen"})
    body = response.json()
    assert response.status_code == 200 and body["count"] == 0 and body["source"] == "unavailable"
    assert "paused" in body["notice"] and "credit" not in body["notice"].lower()


def test_admin_dashboard_shows_credit_status(env):
    from backend.utils.security import create_access_token
    with env["factory"]() as db:
        admin = User(name="Admin", email="admin@example.com", password_hash=hash_password("right-password-1"), role="admin")
        db.add(admin)
        db.add(ApiCall(query="laptop", credit_cost=4, credits_remaining=37))
        db.commit()
        token = create_access_token(str(admin.id))
    data = env["client"].get("/api/admin/dashboard", headers={"Authorization": f"Bearer {token}"}).json()
    assert data["api_credits"]["credits_remaining"] == 37 and data["api_credits"]["calls_today"] == 1


# ---------------------------------------------------------------- admin switch for the nightly refresh

def _admin_token(factory, role="admin", email="boss@example.com"):
    from backend.utils.security import create_access_token
    with factory() as db:
        user = User(name="Boss", email=email, password_hash=hash_password("right-password-1"), role=role)
        db.add(user)
        db.commit()
        return create_access_token(str(user.id))


def test_admin_can_switch_the_nightly_refresh_and_the_job_obeys(env, monkeypatch):
    monkeypatch.setattr(jobs.settings, "nightly_refresh_enabled", False)
    monkeypatch.setattr(jobs.settings, "nightly_refresh_max_queries", 3)
    monkeypatch.setattr(jobs.settings, "quickcommerce_api_key", "test-key")
    headers = {"Authorization": f"Bearer {_admin_token(env['factory'])}"}
    client = env["client"]
    status = client.get("/api/admin/dashboard", headers=headers).json()["nightly_refresh"]
    assert status == {"enabled": False, "max_queries": 3, "max_credits": 12, "set_by": "env"}

    on = client.patch("/api/admin/nightly-refresh", json={"enabled": True}, headers=headers).json()
    assert on["enabled"] is True and on["set_by"] == "admin"
    _user_with_search(env["factory"])
    searched = []

    async def fake_group_search(db, query, *args, **kwargs):
        searched.append(query)
        return {"items": [], "cached": False}

    monkeypatch.setattr(jobs, "group_search", fake_group_search)
    with env["factory"]() as db:
        assert asyncio.run(jobs.refresh_daily_prices(db))["refreshed"] == 1

    assert client.patch("/api/admin/nightly-refresh", json={"enabled": False}, headers=headers).json()["enabled"] is False
    with env["factory"]() as db:
        assert asyncio.run(jobs.refresh_daily_prices(db))["disabled"] is True
    assert searched == ["milk"]


def test_only_admins_can_switch_the_nightly_refresh(env):
    client = env["client"]
    assert client.patch("/api/admin/nightly-refresh", json={"enabled": True}).status_code == 401
    user = {"Authorization": f"Bearer {_admin_token(env['factory'], role='user', email='u@example.com')}"}
    assert client.patch("/api/admin/nightly-refresh", json={"enabled": True}, headers=user).status_code == 403
    admin = {"Authorization": f"Bearer {_admin_token(env['factory'])}"}
    assert client.patch("/api/admin/nightly-refresh", json={"enabled": "maybe"}, headers=admin).status_code == 422



# ---------------------------------------------------------------- follow-up fixes

@pytest.mark.parametrize("query, name, expected", [
    ("tea", "Basmati Rice (Long Grain, Steam)", False),
    ("pen", "Open Toe Slip-On Sandals", False),
    ("oil", "Boiled Rice 5Kg", False),
    ("tea", "Tata Tea Gold 500 g", True),
    ("laptops", "Dell Laptop 15", True),
    ("laptop", "Laptops under 50k", True),
    ("t-shirt", "Men's Cotton T-Shirt", True),
    ("T shirt", "Men's Cotton T-Shirt", True),
    ("t-shirt", "Polo Tshirt for Men", True),
    ("glasses", "Reading Glass", True),
    ("shoes", "Running Shoe", True),
    ("basmati rice", "India Gate Basmati Rice 1kg", True),
    ("basmati rice", "Sona Masoori Rice 1kg", False),
])
def test_saved_prices_match_whole_words_only(query, name, expected):
    from backend.services.saved_search import name_matches, query_terms, term_pattern
    assert name_matches(name, [term_pattern(parts) for parts in query_terms(query)]) is expected


def test_word_inside_another_word_does_not_answer_from_saved_prices(env, monkeypatch):
    _save_products(env["factory"], ["Rice (Steam) A", "Rice (Steam) B", "Steam Rice C", "Rice Steamed D"])
    monkeypatch.setattr(products_router.settings, "saved_results_first", True)
    asked = []

    async def fake_group_search(db, query, *args, **kwargs):
        asked.append(query)
        return {"query": query, "count": 0, "items": [], "cached": False}

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    assert env["client"].get("/api/products/search", params={"q": "tea"}).json()["source"] == "live"
    assert asked == ["tea"]


def test_get_live_prices_needs_sign_in(env, monkeypatch):
    async def must_not_run(*args, **kwargs):
        raise AssertionError("the store API must not be called")

    monkeypatch.setattr(products_router, "group_search", must_not_run)
    response = env["client"].get("/api/products/search", params={"q": "laptop", "live": "true"})
    assert response.status_code == 403 and "Sign in" in response.json()["detail"]


def test_get_live_prices_waits_for_the_cooldown(env, monkeypatch):
    _save_products(env["factory"], ["Dell Laptop", "HP Laptop", "Asus Laptop", "Acer Laptop"])
    monkeypatch.setattr(products_router.settings, "live_refresh_cooldown_hours", 6)
    with env["factory"]() as db:
        db.add(ApiCall(query="laptop", credit_cost=4, credits_remaining=60, created_at=_now() - timedelta(hours=1)))
        db.commit()

    async def must_not_run(*args, **kwargs):
        raise AssertionError("the store API must not be called during the cooldown")

    monkeypatch.setattr(products_router, "group_search", must_not_run)
    headers = {"Authorization": f"Bearer {_admin_token(env['factory'], role='user', email='shopper@example.com')}"}
    data = env["client"].get("/api/products/search", params={"q": "Laptops", "live": "true"}, headers=headers).json()
    assert data["source"] == "saved" and data["live_refresh_after"]
    after = datetime.fromisoformat(data["live_refresh_after"].rstrip("Z"))
    assert timedelta(hours=4, minutes=59) < after - _now() < timedelta(hours=5, minutes=1)


def test_cooldown_ends_and_other_searches_are_not_held_back(env):
    with env["factory"]() as db:
        db.add(ApiCall(query="laptop", credit_cost=4, credits_remaining=60, created_at=_now() - timedelta(hours=7)))
        db.add(ApiCall(query="rice", credit_cost=4, credits_remaining=56, created_at=_now()))
        db.commit()
        from backend.services.quickcommerce import next_live_refresh
        assert next_live_refresh(db, "laptop") is None
        assert next_live_refresh(db, "milk") is None
        assert next_live_refresh(db, "Rice") is not None


def test_day_old_store_reply_says_when_it_was_fetched(env, monkeypatch):
    from backend.services.cities import coordinates
    _fake_store(monkeypatch, STORE_REPLY)
    with env["factory"]() as db:
        first = asyncio.run(quickcommerce.group_search(db, "laptop", *coordinates("Bengaluru"), ["Amazon"]))
        assert first["fetched_at"].endswith("Z")
        call = db.query(ApiCall).one()
        assert call.query == "laptop"
    response = env["client"].get("/api/products/search", params={"q": "laptop", "platforms": "Amazon"})
    data = response.json()
    assert data["source"] == "cached" and data["saved_at"] == first["fetched_at"]
    assert data["live_needs_sign_in"] is True


# ---------------------------------------------------------------- nightly alert check without credits

def _alert(factory, product_name, target, price, availability="in_stock", prefix="real"):
    from backend.models import PriceAlert
    with factory() as db:
        user = db.query(User).filter(User.email == "alerts@example.com").first()
        if user is None:
            user = User(name="Alerts", email="alerts@example.com", password_hash=hash_password("right-password-1"))
            db.add(user)
            db.flush()
        product = Product(external_id=f"{prefix}-{product_name}", name=product_name)
        db.add(product)
        db.flush()
        db.add(PriceHistory(product_id=product.id, platform="Amazon", selling_price=price, availability=availability,
                            observed_at=_now() - timedelta(hours=2)))
        alert = PriceAlert(user_id=user.id, product_id=product.id, target_price=target, enabled=True)
        db.add(alert)
        db.commit()
        return alert.id


def test_nightly_alert_check_uses_saved_prices_without_the_store_api(env):
    from backend.models import PriceAlert
    from backend.services.price_tracking import check_alerts_against_saved_prices
    f = env["factory"]
    hit = _alert(f, "Milk", target=30, price=28)
    miss = _alert(f, "Rice", target=50, price=60)
    out = _alert(f, "Atta", target=100, price=90, availability="out_of_stock")
    sample = _alert(f, "Demo Tea", target=100, price=50, prefix="seed")
    with f() as db:
        assert check_alerts_against_saved_prices(db) == 1
        alerts = {a.id: a for a in db.query(PriceAlert)}
        assert alerts[hit].enabled is False and alerts[hit].triggered_price == 28
        assert alerts[miss].enabled and alerts[out].enabled and alerts[sample].enabled
        assert check_alerts_against_saved_prices(db) == 0  # a triggered alert is not triggered twice


def test_nightly_job_checks_alerts_even_with_the_refresh_off(env, monkeypatch):
    f = env["factory"]
    _alert(f, "Milk", target=30, price=28)
    monkeypatch.setattr(jobs, "SessionLocal", f)
    monkeypatch.setattr(jobs.settings, "nightly_refresh_enabled", False)
    result = jobs.check_price_alerts()
    assert result["disabled"] is True and result["alerts_triggered"] == 1
