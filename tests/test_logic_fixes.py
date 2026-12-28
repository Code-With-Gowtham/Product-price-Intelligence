"""One group of tests for each logical error found in the December 2026 review, so none can come back.

No test calls the real store API: the HTTP client is replaced by a stub.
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
from backend.models import ApiCall, CachedResponse, PriceAlert, PriceHistory, Product, SearchHistory, User, Wishlist
from backend.routers import products as products_router
from backend.routers.other import deal_score
from backend.scheduler import jobs
from backend.services import quickcommerce
from backend.services.assistant import _UNDER, _money, _normal
from backend.services.deals import section_for
from backend.services.price_tracking import PRICE_MAX_AGE_DAYS, check_alerts_against_saved_prices
from backend.services.product_matching import is_accessory, listing_quantity, match_products, parse_quantity
from backend.services.quickcommerce import CreditGuardError, QuickCommerceError
from backend.utils.security import create_access_token, hash_password
from backend.utils.times import utc_iso


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)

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


def _product(factory, name, platform="Amazon", price=100.0, mrp=None, days_ago=0, availability="in_stock", quantity=None):
    with factory() as db:
        product = Product(external_id=f"{platform}-{name}-{quantity}", name=name, quantity=quantity)
        db.add(product)
        db.flush()
        db.add(PriceHistory(product_id=product.id, platform=platform, selling_price=price, mrp=mrp,
                            availability=availability, observed_at=_now() - timedelta(days=days_ago)))
        db.commit()
        return product.id


def _price(factory, product_id, platform, price, days_ago):
    with factory() as db:
        db.add(PriceHistory(product_id=product_id, platform=platform, selling_price=price, availability="in_stock",
                            observed_at=_now() - timedelta(days=days_ago)))
        db.commit()


def _user(factory, email="asha@example.com", password="first-password"):
    with factory() as db:
        user = User(name="Asha", email=email, password_hash=hash_password(password), age=25, gender="female")
        db.add(user)
        db.commit()
        return user.id


def _stub_store(monkeypatch, results):
    """Replace the store API; returns the list of searches it was asked."""
    asked = []

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": {"results": results}}

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, params=None, headers=None):
            asked.append(params["q"])
            return Reply()

    monkeypatch.setattr(quickcommerce.httpx, "AsyncClient", Client)
    monkeypatch.setattr(quickcommerce.settings, "quickcommerce_api_key", "test-key")
    return asked


# ------------------------------------------------------------------ 1. the Assistant's budgets

@pytest.mark.parametrize("message, amount", [
    ("laptop under 50k", 50_000),
    ("laptop under ₹50K", 50_000),
    ("phone within 1.5 lakh", 150_000),
    ("tv below rs. 40 thousand", 40_000),
    ("earbuds under 2,000", 2_000),
    ("laptop max 60000", 60_000),
])
def test_budget_is_read_with_its_unit(message, amount):
    match = _UNDER.search(_normal(message))
    assert match and _money(match.group(1), match.group(2)) == amount


@pytest.mark.parametrize("message", [
    "iphone 17 pro max 256gb price", "iPhone 17 Pro Max 256 GB", "iphone 17 pro max 256", "rice under 5 kg", "oil under 1 litre",
])
def test_model_names_and_sizes_are_not_budgets(message):
    assert _UNDER.search(_normal(message)) is None


def test_assistant_answers_with_the_real_budget(env):
    _product(env["factory"], "Acer Aspire Laptop", price=42000)
    _product(env["factory"], "HP Omen Laptop", price=98000)
    products = env["client"].post("/api/ai/chat", json={"message": "laptop under 50k"}).json()["products"]
    assert [item["price"] for item in products] == [42000]
    products = env["client"].post("/api/ai/chat", json={"message": "laptop under 1 lakh"}).json()["products"]
    assert [item["price"] for item in products] == [42000, 98000]


def test_assistant_finds_a_pro_max_phone_by_its_storage(env):
    _product(env["factory"], "iPhone 17 Pro Max (256 GB, Silver)", price=149900)
    _product(env["factory"], "iPhone 17 Pro Max (512 GB, Silver)", price=169900)
    data = env["client"].post("/api/ai/chat", json={"message": "iphone 17 pro max 256gb price"}).json()
    assert [item["price"] for item in data["products"]] == [149900]
    assert "under ₹" not in data["reply"]


# ------------------------------------------------------------------ 2. products with only a few saved prices

def _failing_search(error):
    async def fail(*args, **kwargs):
        raise error
    return fail


@pytest.mark.parametrize("error", [CreditGuardError("paused"), QuickCommerceError("no key"), RuntimeError("stores down")])
def test_even_one_saved_price_is_shown_when_the_stores_cannot_be_asked(env, monkeypatch, error):
    _product(env["factory"], "NS1500 Laptop Stand", price=299)
    monkeypatch.setattr(products_router, "group_search", _failing_search(error))
    response = env["client"].get("/api/products/search?q=NS1500 laptop stand")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 1 and data["source"] == "saved" and "notice" not in data


def test_no_recorded_prices_is_only_said_when_it_is_true(env, monkeypatch):
    monkeypatch.setattr(products_router, "group_search", _failing_search(CreditGuardError("paused")))
    data = env["client"].get("/api/products/search?q=never seen").json()
    assert data["count"] == 0 and "haven’t recorded prices" in data["notice"]


# ------------------------------------------------------------------ 3. pack sizes

@pytest.mark.parametrize("text, expected", [
    ("4 x 50 g, Chicory Flavoured", (50, "g", 4)),
    ("3x100g", (100, "g", 3)),
    ("500 ml x 2", (500, "ml", 2)),
    ("5 kg (Pack of 2)", (5000, "g", 2)),
    ("5 Kg (Pack of 1)", (5000, "g", 1)),
    ("Pack of 3", (3, "pcs", 1)),
    ("Pack of 10 pcs", (10, "pcs", 1)),
])
def test_multipacks_are_read(text, expected):
    assert parse_quantity(text) == expected


@pytest.mark.parametrize("quantity, name, expected", [
    ("396 g", "Parle Cookies, 396 g, Pack of 2", (396, "g", 2)),  # only the title gives the count
    ("2 x 37 g", "Koalas Biscuits, 37 g, Pack of 22", (37, "g", 2)),  # the store's own count wins
    ("4 kg", "Real Basmati Rice (Pack of 4)", (4000, "g", 1)),  # may already be the total: left as the store says
    ("1 pc", "Cotton T-Shirt Pack of 2", (2, "pcs", 1)),
    (None, "Atta 5 kg", (5000, "g", 1)),
])
def test_size_field_and_title_are_read_together(quantity, name, expected):
    assert listing_quantity(quantity, name) == expected


def _offer(name, platform, price, quantity=None, brand="Continental"):
    return {"name": name, "platform": platform, "selling_price": price, "quantity": quantity, "brand": brand}


@pytest.mark.parametrize("single, multi", [
    (("Continental Coffee XTRA Instant Coffee", "50 g"), ("Continental Coffee XTRA Instant Coffee", "4 x 50 g, Chicory Flavoured")),
    (("Continental Atta 5 kg", None), ("Continental Atta 5 kg (Pack of 2)", None)),
    (("Continental Atta 5 kg", None), ("Continental Atta 2 x 5 kg", None)),
    (("Continental T-Shirt", None), ("Continental T-Shirt (Pack of 2)", None)),
])
def test_a_multipack_is_never_matched_with_a_single_pack(single, multi):
    groups = match_products([_offer(single[0], "Zepto", 99, single[1]), _offer(multi[0], "Flipkart", 599, multi[1])])
    assert len(groups) == 2 and all(group["potential_savings"] == 0 for group in groups)


def test_the_same_multipack_still_matches_across_stores():
    groups = match_products([_offer("Continental Coffee 50 g (Pack of 4)", "Zepto", 380),
                             _offer("Continental Coffee", "Flipkart", 400, "4 x 50 g")])
    assert len(groups) == 1 and groups[0]["potential_savings"] == 20


# ------------------------------------------------------------------ 4. times are marked as UTC

def test_utc_iso_marks_the_time_zone():
    assert utc_iso(datetime(2026, 12, 28, 7, 26, 57)) == "2026-12-28T07:26:57Z"
    assert utc_iso(None) is None


def test_every_time_sent_to_the_page_is_marked_as_utc(env):
    factory, client = env["factory"], env["client"]
    product_id = _product(factory, "Marked Milk 1 L", price=60, mrp=80, quantity="1 L")
    user_id = _user(factory)
    with factory() as db:
        db.get(User, user_id).role = "admin"
        db.add_all([Wishlist(user_id=user_id, product_id=product_id), SearchHistory(user_id=user_id, query="milk", result_count=1),
                    ApiCall(query="milk", credits_remaining=50),
                    PriceAlert(user_id=user_id, product_id=product_id, target_price=70, enabled=False, last_triggered_at=_now())])
        db.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user_id))}"}
    replies = [client.get(path, headers=headers) for path in (
        f"/api/products/{product_id}", "/api/products", "/api/deals", "/api/wishlist", "/api/alerts", "/api/recommendations",
        "/api/auth/me", "/api/auth/me/summary", "/api/auth/me/insights", "/api/admin/users", "/api/admin/dashboard")]
    replies.append(client.post("/api/compare/basket", json={"lines": [[product_id]]}))
    replies.append(client.post("/api/compare/products", json={"lines": [[product_id], [product_id]]}))
    replies.append(client.post("/api/ai/chat", json={"message": "milk"}))
    names = {"observed_at", "last_seen", "triggered_at", "updated_at", "created_at", "checked_at", "member_since",
             "last_search_at", "last_updated", "saved_at"}
    found = []

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in names and item is not None:
                    found.append(key)
                    assert item.endswith("Z") and not item.endswith("ZZ"), (key, item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for reply in replies:
        assert reply.status_code == 200
        walk(reply.json())
    assert {"observed_at", "last_seen", "triggered_at", "updated_at", "created_at", "checked_at"} <= set(found)


# ------------------------------------------------------------------ 5. deal score

def _compare(env, *lines):
    return env["client"].post("/api/compare/products", json={"lines": [list(line) for line in lines]}).json()["items"]


def test_a_gap_between_two_stores_is_not_a_price_drop(env):
    f = env["factory"]
    zepto, amazon = _product(f, "Tea A", "Zepto", 100), _product(f, "Tea A", "Amazon", 200)
    alone = _product(f, "Tea B", "Zepto", 100)
    two_stores, one_store = _compare(env, (zepto, amazon), (alone,))
    assert two_stores["deal_score"] == one_store["deal_score"] == 25  # neither price has ever moved
    assert two_stores["at_30d_low"] is False and one_store["at_30d_low"] is False
    assert two_stores["lowest_30d"] == two_stores["highest_30d"] == 100


def test_a_real_price_drop_still_scores_high(env):
    f = env["factory"]
    dropped = _product(f, "Tea A", "Zepto", 150, days_ago=9)
    _price(f, dropped, "Zepto", 100, 0)
    steady = _product(f, "Tea B", "Zepto", 100)
    first, second = _compare(env, (dropped,), (steady,))
    assert first["at_30d_low"] is True and first["deal_score"] == 65 > second["deal_score"]


def test_deal_score_for_a_price_that_never_moved_is_neutral():
    assert deal_score(100, None, 100, 100) == 25


# ------------------------------------------------------------------ 6. old prices are not today's price

def test_an_old_price_does_not_set_off_an_alert(env):
    f = env["factory"]
    old = _product(f, "Old Phone", price=900, days_ago=200)
    headers = {"Authorization": f"Bearer {create_access_token(str(_user(f)))}"}
    data = env["client"].post("/api/alerts", json={"product_id": old, "target_price": 950}, headers=headers).json()
    assert data["enabled"] is True and data["triggered_at"] is None
    with f() as db:
        assert check_alerts_against_saved_prices(db) == 0


def test_a_reached_alert_shows_the_day_the_price_was_seen(env):
    f = env["factory"]
    recent = _product(f, "Phone", price=900, days_ago=5)
    headers = {"Authorization": f"Bearer {create_access_token(str(_user(f)))}"}
    data = env["client"].post("/api/alerts", json={"product_id": recent, "target_price": 950}, headers=headers).json()
    assert data["enabled"] is False
    assert data["triggered_at"][:10] == (_now() - timedelta(days=5)).date().isoformat()


def test_old_prices_are_left_out_of_basket_and_comparison(env):
    f = env["factory"]
    old = _product(f, "Phone", "Amazon", 900, days_ago=PRICE_MAX_AGE_DAYS + 1)
    new = _product(f, "Phone", "Flipkart", 1000, days_ago=PRICE_MAX_AGE_DAYS - 1)
    only_old = _product(f, "Radio", "Amazon", 50, days_ago=200)
    basket = env["client"].post("/api/compare/basket", json={"lines": [[old, new]]}).json()
    assert basket["cheapest_mix_total"] == 1000 and [store["platform"] for store in basket["stores"]] == ["Flipkart"]
    phone, radio = _compare(env, (old, new), (only_old,))
    assert phone["price"] == 1000 and len(phone["stores"]) == 1
    assert radio["price"] is None and radio["stores"] == []


# ------------------------------------------------------------------ 7 and 8. nightly refresh

@pytest.fixture()
def nights(env, monkeypatch):
    """Run the job as if at midnight on a given night, with a store that takes 4 seconds to answer."""
    asked = _stub_store(monkeypatch, {"Amazon": [{"id": "x1", "name": "Atta", "offer_price": 90, "available": True}]})
    clock = {"now": datetime(2026, 1, 1)}

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return clock["now"]

        @classmethod
        def now(cls, tz=None):
            return clock["now"].replace(tzinfo=tz)

    record = quickcommerce._record_api_call

    def slow_record(db, query, data, city):
        clock["now"] += timedelta(seconds=4)
        record(db, query, data, city)
        db.query(ApiCall).order_by(ApiCall.id.desc()).first().created_at = clock["now"]
        db.commit()

    monkeypatch.setattr(quickcommerce, "datetime", Clock)
    monkeypatch.setattr(jobs, "datetime", Clock)
    monkeypatch.setattr(quickcommerce, "_record_api_call", slow_record)
    monkeypatch.setattr(jobs.settings, "nightly_refresh_enabled", True)
    monkeypatch.setattr(jobs.settings, "nightly_refresh_max_queries", 3)

    def run(night, hour=0):
        clock["now"] = datetime(2026, 1, 1, hour) + timedelta(days=night)
        before = len(asked)
        with env["factory"]() as db:
            result = asyncio.run(jobs.refresh_daily_prices(db))
        return result, asked[before:]

    return run


def _watch(factory, user_id, names):
    for name in names:
        product_id = _product(factory, name)
        with factory() as db:
            db.add(Wishlist(user_id=user_id, product_id=product_id))
            db.commit()


def test_the_stores_are_asked_every_night(env, nights):
    _watch(env["factory"], _user(env["factory"]), ["Atta"])
    for night in range(4):
        result, asked = nights(night)
        assert result["refreshed"] == 1 and asked == ["atta"], f"night {night + 1}"


def test_every_watched_product_gets_its_turn(env, nights):
    names = [f"Item{letter}" for letter in "abcdef"]
    _watch(env["factory"], _user(env["factory"]), names)
    first, second, third = nights(0)[1], nights(1)[1], nights(2)[1]
    assert len(first) == len(second) == 3
    assert sorted(first + second) == [name.lower() for name in names]
    assert third == first  # then the round starts again


def test_watched_products_come_before_recent_searches(env, nights):
    f = env["factory"]
    user_id = _user(f)
    with f() as db:
        db.add_all([SearchHistory(user_id=user_id, query=f"search{n}", result_count=5, created_at=datetime(2025, 12, 31))
                    for n in range(4)])
        db.commit()
    _watch(f, user_id, ["Atta", "Milk"])
    for night in (0, 1):
        asked = nights(night)[1]
        assert set(asked[:2]) == {"atta", "milk"} and asked[2].startswith("search")


def test_a_search_just_asked_live_is_not_paid_for_again(env, nights):
    _watch(env["factory"], _user(env["factory"]), ["Atta"])
    assert nights(0)[1] == ["atta"]
    assert nights(0, hour=1)[1] == []


# ------------------------------------------------------------------ 9. empty store replies

@pytest.mark.parametrize("results, minutes", [
    ({"Amazon": []}, quickcommerce.EMPTY_REPLY_MINUTES),
    ({"Amazon": [{"id": "m1", "name": "Milk", "offer_price": 30}]}, 1440),
])
def test_an_empty_reply_is_kept_for_a_short_time_only(env, monkeypatch, results, minutes):
    _stub_store(monkeypatch, results)
    monkeypatch.setattr(quickcommerce.settings, "cache_expire_minutes", 1440)
    with env["factory"]() as db:
        asyncio.run(quickcommerce.group_search(db, "milk", 12.9, 77.5, ["Amazon"]))
        left = (db.query(CachedResponse).one().expires_at - _now()).total_seconds() / 60
    assert minutes - 1 < left <= minutes


# ------------------------------------------------------------------ 10. password change

def _sign_in(client, password):
    return client.post("/api/auth/login", json={"email": "asha@example.com", "password": password})


def test_changing_the_password_signs_out_other_devices(env):
    client = env["client"]
    _user(env["factory"])
    phone = {"Authorization": f"Bearer {_sign_in(client, 'first-password').json()['access_token']}"}
    laptop = {"Authorization": f"Bearer {_sign_in(client, 'first-password').json()['access_token']}"}
    changed = client.post("/api/auth/me/password", headers=laptop,
                          json={"current_password": "first-password", "new_password": "second-password"})
    assert changed.status_code == 200
    assert client.get("/api/auth/me", headers=phone).status_code == 401
    assert client.post("/api/auth/refresh", headers=phone).status_code == 401  # and it can't renew itself
    # The device that changed the password carries on with its new token.
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {changed.json()['access_token']}"}).status_code == 200
    assert _sign_in(client, "first-password").status_code == 401
    assert _sign_in(client, "second-password").status_code == 200


def test_a_refreshed_sign_in_still_works_and_hides_the_password(env):
    client = env["client"]
    _user(env["factory"])
    token = _sign_in(client, "first-password").json()["access_token"]
    fresh = client.post("/api/auth/refresh", headers={"Authorization": f"Bearer {token}"}).json()["access_token"]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {fresh}"}).status_code == 200
    with env["factory"]() as db:
        assert db.query(User).one().password_hash not in fresh


# ------------------------------------------------------------------ 11. a product that only mentions the searched one

CLEANING_KIT = ("BonKaso Electronic Cleaning Kit with Adjustable Phone Stand, Multipurpose Cleaning Brush Set for "
                "Laptop, Keyboard, Mobile, Earbuds, Camera & Screens")


def test_assistant_does_not_offer_a_cleaning_kit_as_earbuds(env):
    _product(env["factory"], CLEANING_KIT, price=699)
    _product(env["factory"], "Astra TWS Earbuds (Black)", "BlinkIt", price=1299)
    products = env["client"].post("/api/ai/chat", json={"message": "earbuds under 2000"}).json()["products"]
    assert [item["name"] for item in products] == ["Astra TWS Earbuds (Black)"]


@pytest.mark.parametrize("name, query, expected", [
    (CLEANING_KIT, "earbuds", True),
    (CLEANING_KIT, "camera", True),
    (CLEANING_KIT, "cleaning kit", False),  # the kit is what was searched
    (CLEANING_KIT, "bonkaso", False),
    ("Harpic Toilet Cleaner, 1 L", "harpic", False),
    (CLEANING_KIT, "laptop cleaning kit", False),
    ("Foldable Laptop Table", "laptop table", False),
    ("Foldable Laptop Table", "laptop", True),
    ("Amul Milk Chocolate Bar", "milk chocolate", False),
    ("Amul Milk Chocolate Bar", "milk", True),
    ("boAt Airdopes 141, Beast Mode for Gaming, TWS Earbuds", "earbuds", False),
])
def test_a_kit_is_related_only_when_something_else_was_searched(name, query, expected):
    assert is_accessory({"name": name}, query) is expected


@pytest.mark.parametrize("name, section", [
    (CLEANING_KIT, "Accessories"),
    ("Apple iPhone 16 128 GB: 5G Mobile Phone with Camera Control. Works with AirPods; White", "Mobiles"),
    ("Astra TWS Earbuds (Black)", "Earbuds & headphones"),
])
def test_deals_section_ignores_products_that_are_only_mentioned(name, section):
    assert section_for(name) == section
