"""The city typed at sign-up decides where the stores are asked and whose Blinkit and Zepto prices are shown."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import ApiCall, PriceAlert, PriceHistory, Product, User, UserPreference, Wishlist
from backend.routers import products as products_router
from backend.scheduler import jobs
from backend.services import quickcommerce
from backend.services.cities import coordinates, find_city, suggest_cities
from backend.services.price_tracking import check_alerts_against_saved_prices, record_price_observations
from backend.services.recommendation_model import build_recommendations


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override():
        with factory() as db:
            yield db

    calls = []

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"credits_remaining": 80, "data": {"credit_cost": 4, "results": {
                "Amazon": [{"id": "amz-rice", "name": "Daawat Basmati Rice 1 kg", "price": 150, "mrp": 200, "available": True}],
                "Zepto": [{"id": "zep-rice", "name": "Daawat Basmati Rice 1 kg", "price": 120, "mrp": 200, "available": True}]}}}

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            calls.append(kwargs["params"])
            return Reply()

    monkeypatch.setattr(quickcommerce.httpx, "AsyncClient", Client)
    monkeypatch.setattr(quickcommerce.settings, "quickcommerce_api_key", "test-key")
    monkeypatch.setattr(products_router.settings, "saved_results_first", True)
    app.dependency_overrides[get_db] = override
    quickcommerce._memory_cache.clear()
    yield {"client": TestClient(app), "factory": factory, "calls": calls}
    app.dependency_overrides.pop(get_db, None)
    quickcommerce._memory_cache.clear()
    engine.dispose()


def _sign_up(env, city=None, name="asha"):
    body = {"name": name.title(), "email": f"{name}@example.com", "password": "right-password-1", "age": 25, "gender": "female"}
    response = env["client"].post("/api/auth/register", json={**body, "city": city} if city is not None else body)
    assert response.status_code == 200, response.text
    return response.json()["user"]["id"], {"Authorization": f"Bearer {response.json()['access_token']}"}


def _listing(price, platform="Zepto", key="zep-milk", name="Amul Taaza Milk 1 l", mrp=200):
    return {"external_id": key, "name": name, "brand": "Amul", "platform": platform, "selling_price": price,
            "mrp": mrp, "availability": "in_stock", "quantity": "1 l"}


# ---------------------------------------------------------------- the typed name

@pytest.mark.parametrize("typed, label", [
    ("Chennai", "Chennai"), ("  chennai ", "Chennai"), ("Madras", "Chennai"), ("Chennai, Tamil Nadu", "Chennai"),
    ("Bangalore", "Bengaluru"), ("Bombay", "Mumbai"), ("Trichy", "Tiruchirappalli"), ("New Delhi", "Delhi"),
    ("Udaipur", "Udaipur"), ("Udaipur, Tripura", "Udaipur, Tripura"), ("Aurangabad, Bihar", "Aurangabad, Bihar"),
])
def test_city_names_are_understood(typed, label):
    city = find_city(typed)
    assert city.label == label
    assert find_city(label) == city  # what is saved leads back to the same place


def test_every_saved_label_leads_back_to_its_own_city():
    from backend.services.cities import _cities
    assert all(find_city(city.label) == city for known in _cities() for city in known.values())


def test_chennai_is_asked_for_at_its_own_place():
    lat, lon = coordinates("Chennai")
    assert abs(lat - 13.08) < 0.05 and abs(lon - 80.27) < 0.05
    assert coordinates("Bengaluru") == (quickcommerce.settings.default_lat, quickcommerce.settings.default_lon)


def test_a_misspelt_city_gets_suggestions_not_a_guess(env):
    assert find_city("Chennnaii") is None
    assert suggest_cities("Chennnaii")[0].label == "Chennai"
    reply = env["client"].get("/api/cities", params={"q": "Coimbatoor"}).json()
    assert reply["city"] is None and reply["suggestions"][0]["label"] == "Coimbatore"
    assert env["client"].get("/api/cities", params={"q": "chennai"}).json()["city"]["state"] == "Tamil Nadu"
    assert env["client"].get("/api/cities", params={"q": "!!"}).json() == {"city": None, "suggestions": []}


# ---------------------------------------------------------------- sign-up and profile

def test_the_sign_up_city_is_saved_and_can_be_changed(env):
    _, headers = _sign_up(env, "madras")
    get = lambda: env["client"].get("/api/auth/me", headers=headers).json()["preferences"]["city"]
    assert get() == "Chennai"
    changed = env["client"].patch("/api/auth/me/preferences", headers=headers, json={"city": "Coimbatore"})
    assert changed.json()["city"] == "Coimbatore" and get() == "Coimbatore"
    refused = env["client"].patch("/api/auth/me/preferences", headers=headers, json={"city": "Chennnaii"})
    assert refused.status_code == 422 and "Did you mean Chennai" in refused.json()["detail"]
    assert get() == "Coimbatore"


def test_an_unknown_city_creates_no_account(env):
    response = env["client"].post("/api/auth/register", json={
        "name": "Asha", "email": "a@example.com", "password": "right-password-1", "age": 25, "gender": "female", "city": "Zzqxv"})
    assert response.status_code == 422 and "nearest bigger city" in response.json()["detail"]
    with env["factory"]() as db:
        assert db.query(User).count() == 0


def test_an_account_without_a_city_uses_the_default(env):
    _, headers = _sign_up(env)
    assert env["client"].get("/api/auth/me", headers=headers).json()["preferences"]["city"] == "Bengaluru"


# ---------------------------------------------------------------- searching and credits

def test_a_search_asks_the_shoppers_city_once_and_no_other(env):
    _, headers = _sign_up(env, "Chennai")
    reply = env["client"].get("/api/products/search", params={"q": "basmati rice"}, headers=headers).json()
    assert reply["source"] == "live" and reply["city"] == "Chennai"
    assert [(call["lat"], call["lon"]) for call in env["calls"]] == [coordinates("Chennai")]  # one call, not two
    with env["factory"]() as db:
        assert {row.city for row in db.query(PriceHistory)} == {"Chennai"}
        assert [row.city for row in db.query(ApiCall)] == ["Chennai"]
    env["client"].get("/api/products/search", params={"q": "basmati rice"}, headers=headers)
    assert len(env["calls"]) == 1  # the same search again is answered without credits


def test_a_new_citys_first_grocery_search_is_not_answered_with_another_citys_prices(env):
    with env["factory"]() as db:
        record_price_observations(db, [_listing(60 + n, key=f"z{n}", name=f"Daawat Basmati Rice {n} kg") for n in range(1, 6)])
        record_price_observations(db, [_listing(90 + n, "Amazon", f"a{n}", f"Daawat Basmati Rice {n} kg") for n in range(1, 6)])
    _, bengaluru = _sign_up(env, "Bengaluru", "ravi")
    _, chennai = _sign_up(env, "Chennai")
    search = lambda headers: env["client"].get("/api/products/search", params={"q": "basmati rice"}, headers=headers).json()
    assert search(bengaluru)["source"] == "saved" and not env["calls"]
    assert search({})["source"] == "saved" and not env["calls"]  # a guest never triggers the extra city search
    assert search(chennai)["source"] == "live" and len(env["calls"]) == 1
    assert {item["selling_price"] for item in search(chennai)["items"] if item["platform"] == "Zepto"} == {120}
    assert len(env["calls"]) == 1
    assert 120 not in {item["selling_price"] for item in search(bengaluru)["items"] if item["platform"] == "Zepto"}


def test_products_only_on_amazon_and_flipkart_need_no_city_search(env):
    with env["factory"]() as db:
        record_price_observations(db, [_listing(50000 + n, "Amazon", f"a{n}", f"Dell Laptop {n}") for n in range(5)])
    _, headers = _sign_up(env, "Chennai")
    reply = env["client"].get("/api/products/search", params={"q": "dell laptop"}, headers=headers).json()
    assert reply["source"] == "saved" and reply["count"] == 5 and not env["calls"]


def test_the_six_hour_wait_counts_each_city_on_its_own(env):
    with env["factory"]() as db:
        db.add(ApiCall(query="milk", city="Chennai", credits_remaining=80))
        db.commit()
        assert quickcommerce.next_live_refresh(db, "milk", "Chennai") is not None
        assert quickcommerce.next_live_refresh(db, "milk", "Mumbai") is None
        assert quickcommerce.next_live_refresh(db, "milk") is None


def test_a_paused_search_never_shows_another_citys_local_prices(env, monkeypatch):
    with env["factory"]() as db:
        record_price_observations(db, [_listing(60)])
        record_price_observations(db, [_listing(70, "Amazon", "a1")])
        db.add(ApiCall(query="x", credits_remaining=0))
        db.commit()
    _, headers = _sign_up(env, "Chennai")
    reply = env["client"].get("/api/products/search", params={"q": "milk"}, headers=headers).json()
    assert reply["live_paused"] and [item["platform"] for item in reply["items"]] == ["Amazon"] and not env["calls"]


# ---------------------------------------------------------------- everything built from saved prices

def _two_cities(env):
    """One Zepto listing: ₹100 in Bengaluru three days ago, ₹60 in Chennai now."""
    with env["factory"]() as db:
        product = record_price_observations(db, [_listing(100)])[0]["product_id"]
        db.query(PriceHistory).update({PriceHistory.observed_at: datetime.utcnow() - timedelta(days=3)})
        db.commit()
        record_price_observations(db, [_listing(60)], True, "Chennai")
    return product


def test_a_cheaper_city_is_not_a_price_drop(env):
    product = _two_cities(env)
    _, headers = _sign_up(env, "Chennai")
    client = env["client"]
    chennai = client.get(f"/api/products/{product}", headers=headers).json()
    assert [row["selling_price"] for row in chennai["history"]] == [60] and chennai["city"] == "Chennai"
    assert chennai["check"]["advice"]["action"] == "early"  # one reading: nothing fell
    assert [row["selling_price"] for row in client.get(f"/api/products/{product}").json()["history"]] == [100]
    top = client.get("/api/deals/top", headers=headers).json()["deal"]
    assert top is None or top["kind"] != "price_drop"


def test_deals_basket_watchlist_compare_and_assistant_use_the_shoppers_city(env):
    product = _two_cities(env)
    user_id, headers = _sign_up(env, "Chennai")
    client = env["client"]
    client.post(f"/api/wishlist?product_id={product}", headers=headers)
    for who, price in ((headers, 60), ({}, 100)):
        assert [deal["price"] for deal in client.get("/api/deals", headers=who).json()["deals"]] == [price]
        assert client.post("/api/compare/basket", headers=who, json={"lines": [[product]]}).json()["cheapest_mix_total"] == price
        compared = client.post("/api/compare/products", headers=who, json={"lines": [[product], [product]]}).json()["items"][0]
        assert (compared["price"], compared["lowest_30d"], compared["highest_30d"]) == (price, price, price)
        assert client.post("/api/ai/chat", headers=who, json={"message": "milk"}).json()["products"][0]["price"] == price
        assert client.get("/api/products", headers=who).json()["items"][0]["lowest_price"] == price
    assert client.get("/api/wishlist", headers=headers).json()["items"][0]["latest"]["price"] == 60
    assert client.get("/api/auth/me/insights", headers=headers).json()["watchlist_moves"][0]["change"] == 0


def test_a_third_city_sees_no_local_price_at_all(env):
    product = _two_cities(env)
    _, headers = _sign_up(env, "Mumbai")
    assert env["client"].get(f"/api/products/{product}", headers=headers).json()["history"] == []
    assert env["client"].get("/api/deals", headers=headers).json()["count"] == 0
    env["client"].post(f"/api/wishlist?product_id={product}", headers=headers)
    assert env["client"].get("/api/wishlist", headers=headers).json()["items"][0]["latest"] is None


def test_alerts_only_react_to_the_shoppers_own_city(env):
    product = _two_cities(env)
    chennai, _ = _sign_up(env, "Chennai", "asha")
    mumbai, _ = _sign_up(env, "Mumbai", "ravi")
    with env["factory"]() as db:
        db.add_all([PriceAlert(user_id=user, product_id=product, target_price=50, enabled=True) for user in (chennai, mumbai)])
        db.commit()
        record_price_observations(db, [_listing(45)], True, "Chennai")
        assert {alert.user_id: alert.enabled for alert in db.query(PriceAlert)} == {chennai: False, mumbai: True}
        assert check_alerts_against_saved_prices(db) == 0  # the nightly check agrees: nothing recorded in Mumbai
        record_price_observations(db, [_listing(40)], True, "Mumbai")
        assert not db.query(PriceAlert).filter(PriceAlert.enabled.is_(True)).count()


def test_an_amazon_price_from_any_city_reaches_every_shoppers_alert(env):
    user, _ = _sign_up(env, "Chennai")
    with env["factory"]() as db:
        product = record_price_observations(db, [_listing(100, "Amazon", "a1")])[0]["product_id"]
        db.add(PriceAlert(user_id=user, product_id=product, target_price=90, enabled=True))
        db.commit()
        record_price_observations(db, [_listing(80, "Amazon", "a1")])
        assert db.query(PriceAlert).one().enabled is False


def test_recommendations_use_the_shoppers_city(env):
    from backend.models import SearchHistory
    _two_cities(env)
    user_id, _ = _sign_up(env, "Chennai")
    with env["factory"]() as db:
        db.add(SearchHistory(user_id=user_id, query="amul milk", result_count=3))
        db.commit()
        picks = build_recommendations(db, db.get(User, user_id))["products"]
    assert [pick["price"] for pick in picks] == [60]


def test_the_nightly_refresh_asks_each_watchers_city(env):
    product = _two_cities(env)
    users = [_sign_up(env, city, name)[0] for city, name in (("Chennai", "asha"), ("Mumbai", "ravi"), ("Chennai", "neha"))]
    with env["factory"]() as db:
        db.add_all([Wishlist(user_id=user, product_id=product) for user in users])
        db.commit()
        assert sorted(city for _, city in jobs.pick_nightly_queries(db, 10)) == ["Chennai", "Mumbai"]
        assert jobs.collect_daily_queries(db) == ["Amul Taaza Milk 1 l"]


def test_deleting_the_account_forgets_the_city(env):
    _, headers = _sign_up(env, "Chennai")
    env["client"].request("DELETE", "/api/auth/me", headers=headers, json={"password": "right-password-1"})
    with env["factory"]() as db:
        assert db.query(UserPreference).count() == 0


# ---------------------------------------------------------------- guests never spend credits

def test_a_guest_search_never_asks_the_stores(env):
    reply = env["client"].get("/api/products/search", params={"q": "basmati rice"}).json()
    assert reply["source"] == "sign_in" and reply["live_needs_sign_in"] and "Sign in" in reply["notice"]
    assert env["client"].get("/api/products/search", params={"q": "basmati rice", "page": 2}).json()["source"] == "sign_in"
    assert env["client"].get("/api/products/search", params={"q": "basmati rice"},
                             headers={"Authorization": "Bearer not-a-token"}).json()["source"] == "sign_in"
    assert env["client"].get("/api/products/search", params={"q": "basmati rice", "live": True}).status_code == 403
    assert env["calls"] == []


def test_a_guest_still_sees_saved_prices_even_old_ones(env):
    with env["factory"]() as db:
        record_price_observations(db, [_listing(60)])
        db.query(PriceHistory).update({PriceHistory.observed_at: datetime.utcnow() - timedelta(days=60)})
        db.commit()
    reply = env["client"].get("/api/products/search", params={"q": "milk"}).json()
    assert reply["source"] == "saved" and reply["count"] == 1 and env["calls"] == []


def test_a_guest_gets_the_saved_store_reply_of_an_earlier_shopper(env, monkeypatch):
    _, headers = _sign_up(env, "Bengaluru")
    monkeypatch.setattr(products_router.settings, "saved_results_first", False)
    assert env["client"].get("/api/products/search", params={"q": "basmati rice"}, headers=headers).json()["source"] == "live"
    assert env["client"].get("/api/products/search", params={"q": "basmati rice"}).json()["source"] == "cached"
    assert len(env["calls"]) == 1
