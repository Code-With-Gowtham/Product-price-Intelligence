"""Deeper tests for the price-alert system and the recommendation model.

Each test runs on its own in-memory database. The store search is faked, so nothing spends API quota.
"""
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
from backend.models import PriceAlert, PriceHistory, Product, ProductInteraction, SearchHistory, User, Wishlist
from backend.scheduler import jobs
from backend.services.price_tracking import record_price_observations
from backend.services.recommendation_model import build_recommendations
from backend.utils.security import create_access_token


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


def _make_user(db, email, age=28, gender="female"):
    user = User(name="Test user", email=email, password_hash="x", age=age, gender=gender)
    db.add(user)
    db.flush()
    return user


def _auth(user_id):
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


def _offer(external_id, price, availability="in_stock", name="Test Earbuds"):
    return {"external_id": external_id, "name": name, "platform": "Amazon", "selling_price": price,
            "mrp": None, "availability": availability, "url": None}


def _setup_alert(factory, target, price_history=()):
    """A user, a product with the given (price, availability) observations, and one alert on it."""
    with factory() as db:
        user = _make_user(db, "alert@example.test")
        product = Product(external_id="p-1", name="Test Earbuds")
        db.add(product)
        db.flush()
        base = _now() - timedelta(hours=len(price_history))
        for i, (price, availability) in enumerate(price_history):
            db.add(PriceHistory(product_id=product.id, platform="Amazon", selling_price=price,
                                availability=availability, observed_at=base + timedelta(hours=i)))
        alert = PriceAlert(user_id=user.id, product_id=product.id, target_price=target)
        db.add(alert)
        db.commit()
        return user.id, product.id, alert.id


def _alert(factory, alert_id):
    with factory() as db:
        return db.get(PriceAlert, alert_id)


# ====================================================================== price alerts: triggering

def test_price_exactly_at_target_triggers(env):
    _, _, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 100)])
    alert = _alert(env["factory"], alert_id)
    assert alert.enabled is False and alert.triggered_price == 100


def test_price_above_target_keeps_monitoring(env):
    _, _, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 100.01)])
    alert = _alert(env["factory"], alert_id)
    assert alert.enabled is True and alert.triggered_price is None and alert.last_triggered_at is None


def test_out_of_stock_price_does_not_trigger(env):
    """A price you cannot buy at must not tell the user their target was reached."""
    _, _, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 50, availability="out_of_stock")])
    assert _alert(env["factory"], alert_id).enabled is True
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 95, availability="in_stock")])
    alert = _alert(env["factory"], alert_id)
    assert alert.enabled is False and alert.triggered_price == 95


@pytest.mark.parametrize("label", ["Out of Stock", "out-of-stock", "SOLD OUT", "unavailable"])
def test_store_wording_for_out_of_stock_is_recognised(env, label):
    _, _, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 50, availability=label)])
    assert _alert(env["factory"], alert_id).enabled is True


def test_unknown_availability_still_triggers(env):
    """Stores that don't report stock should not silently disable alerts."""
    _, _, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 90, availability="unknown")])
    assert _alert(env["factory"], alert_id).enabled is False


def test_offer_without_price_records_nothing_and_does_not_trigger(env):
    _, product_id, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", None)])
        assert db.query(PriceHistory).filter_by(product_id=product_id).count() == 0
    assert _alert(env["factory"], alert_id).enabled is True


def test_every_users_alert_on_the_product_triggers_once(env):
    with env["factory"]() as db:
        users = [_make_user(db, f"u{i}@example.test") for i in range(3)]
        product = Product(external_id="p-1", name="Test Earbuds")
        db.add(product)
        db.flush()
        targets = [120, 100, 80]
        alerts = [PriceAlert(user_id=u.id, product_id=product.id, target_price=t) for u, t in zip(users, targets)]
        db.add_all(alerts)
        db.commit()
        ids = [a.id for a in alerts]
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 100)])
    states = [_alert(env["factory"], i).enabled for i in ids]
    assert states == [False, False, True]  # 120 and 100 reached, 80 still monitoring


def test_alert_on_other_listing_is_not_triggered(env):
    _, _, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-other", 10, name="Other product")])
    assert _alert(env["factory"], alert_id).enabled is True


# ====================================================================== price alerts: API

def test_create_alert_when_current_price_already_below_target(env):
    user_id, product_id, alert_id = _setup_alert(env["factory"], 50, [(120, "in_stock"), (90, "in_stock")])
    client = env["client"]
    data = client.post("/api/alerts", headers=_auth(user_id), json={"product_id": product_id, "target_price": 95}).json()
    assert data["id"] == alert_id  # existing alert updated, not duplicated
    assert data["enabled"] is False and data["triggered_price"] == 90 and data["triggered_at"]


def test_create_alert_ignores_out_of_stock_latest_price(env):
    user_id, product_id, _ = _setup_alert(env["factory"], 50, [(120, "in_stock"), (60, "out_of_stock")])
    data = env["client"].post("/api/alerts", headers=_auth(user_id),
                              json={"product_id": product_id, "target_price": 100}).json()
    assert data["enabled"] is True and data["triggered_price"] is None


def test_rearming_a_triggered_alert(env):
    user_id, product_id, alert_id = _setup_alert(env["factory"], 100, [(120, "in_stock")])
    with env["factory"]() as db:
        record_price_observations(db, [_offer("p-1", 90)])
    assert _alert(env["factory"], alert_id).enabled is False
    # Lower target below the current price: monitoring again, old trigger cleared.
    data = env["client"].post("/api/alerts", headers=_auth(user_id),
                              json={"product_id": product_id, "target_price": 80}).json()
    assert data["enabled"] is True and data["triggered_price"] is None and data["triggered_at"] is None
    with env["factory"]() as db:
        assert db.query(PriceAlert).count() == 1
        record_price_observations(db, [_offer("p-1", 79)])
    assert _alert(env["factory"], alert_id).triggered_price == 79


@pytest.mark.parametrize("body", [
    {"product_id": 1, "target_price": 0},
    {"product_id": 1, "target_price": -5},
    {"product_id": 1, "target_price": "cheap"},
    {"product_id": 1, "target_price": 10_000_001},
    {"product_id": 1},
    {"target_price": 10},
])
def test_invalid_alert_input_is_422(env, body):
    user_id, _, _ = _setup_alert(env["factory"], 100)
    assert env["client"].post("/api/alerts", headers=_auth(user_id), json=body).status_code == 422


@pytest.mark.parametrize("raw", ['{"product_id": 1, "target_price": Infinity}',
                                 '{"product_id": 1, "target_price": NaN}',
                                 '{"product_id": 1, "target_price": 1e309}'])
def test_non_finite_target_price_is_rejected(env, raw):
    user_id, _, _ = _setup_alert(env["factory"], 100)
    response = env["client"].post("/api/alerts", content=raw,
                                  headers={**_auth(user_id), "Content-Type": "application/json"})
    assert response.status_code == 422


@pytest.mark.parametrize("params", [{"q": "milk", "page": "inf"}, {"q": "milk", "limit": "nan"}])
def test_non_finite_numbers_elsewhere_give_422_not_500(env, params):
    assert env["client"].get("/api/products/search", params=params).status_code == 422


def test_validation_errors_do_not_echo_submitted_values(env):
    secret = "short1"
    response = env["client"].post("/api/auth/register", json={"name": "Al", "email": "al@example.test",
                                                               "password": secret, "age": 30, "gender": "male"})
    assert response.status_code == 422
    assert secret not in response.text
    assert all("msg" in e and "loc" in e for e in response.json()["detail"])


def test_alert_for_missing_product_is_404(env):
    user_id, _, _ = _setup_alert(env["factory"], 100)
    response = env["client"].post("/api/alerts", headers=_auth(user_id), json={"product_id": 9999, "target_price": 10})
    assert response.status_code == 404


def test_alerts_require_sign_in(env):
    client = env["client"]
    assert client.get("/api/alerts").status_code == 401
    assert client.post("/api/alerts", json={"product_id": 1, "target_price": 10}).status_code == 401
    assert client.delete("/api/alerts/1").status_code == 401


def test_users_cannot_see_or_delete_each_others_alerts(env):
    owner_id, _, alert_id = _setup_alert(env["factory"], 100)
    with env["factory"]() as db:
        intruder = _make_user(db, "intruder@example.test")
        db.commit()
        intruder_id = intruder.id
    client = env["client"]
    assert client.get("/api/alerts", headers=_auth(intruder_id)).json()["items"] == []
    assert client.delete(f"/api/alerts/{alert_id}", headers=_auth(intruder_id)).status_code == 404
    assert len(client.get("/api/alerts", headers=_auth(owner_id)).json()["items"]) == 1


# ====================================================================== price alerts: nightly job

def test_nightly_job_triggers_alerts_and_survives_a_failing_query(env, monkeypatch):
    with env["factory"]() as db:
        user = _make_user(db, "night@example.test")
        good = Product(external_id="p-good", name="Good Earbuds")
        bad = Product(external_id="p-bad", name="Broken query")
        db.add_all([good, bad])
        db.flush()
        db.add_all([PriceAlert(user_id=user.id, product_id=good.id, target_price=100),
                    PriceAlert(user_id=user.id, product_id=bad.id, target_price=100)])
        db.commit()

    from backend.services.quickcommerce import QuickCommerceError

    async def fake_group_search(db, query, lat, lon, platforms, limit=30, **_):
        if query == "Broken query":
            raise QuickCommerceError("store down")
        return {"items": [_offer("p-good", 85, name="Good Earbuds")], "count": 1}

    monkeypatch.setattr(jobs, "group_search", fake_group_search)
    monkeypatch.setattr(settings, "quickcommerce_api_key", "test-key")
    with env["factory"]() as db:
        result = asyncio.run(jobs.refresh_daily_prices(db))
    assert result == {"queries": 2, "refreshed": 1, "purged_cache": 0}
    with env["factory"]() as db:
        states = {a.product_id: (a.enabled, a.triggered_price) for a in db.query(PriceAlert)}
        good_id = db.query(Product).filter_by(external_id="p-good").one().id
    assert states[good_id] == (False, 85)


def test_nightly_job_skips_without_api_key_and_ignores_triggered_alerts(env, monkeypatch):
    with env["factory"]() as db:
        user = _make_user(db, "night@example.test")
        product = Product(external_id="p-1", name="Done Earbuds")
        db.add(product)
        db.flush()
        db.add(PriceAlert(user_id=user.id, product_id=product.id, target_price=100, enabled=False))
        db.commit()
        assert jobs.collect_daily_queries(db) == []  # triggered alerts are not refreshed

    async def must_not_run(*_, **__):
        raise AssertionError("the API must not be called without a key")

    monkeypatch.setattr(jobs, "group_search", must_not_run)
    monkeypatch.setattr(settings, "quickcommerce_api_key", "")
    with env["factory"]() as db:
        db.add(SearchHistory(user_id=1, query="earbuds", result_count=3))
        db.commit()
        assert asyncio.run(jobs.refresh_daily_prices(db)) == {"queries": 1, "refreshed": 0, "purged_cache": 0}


def test_nightly_job_is_scheduled_daily_at_midnight_utc():
    job = jobs.scheduler.get_job("price-alert-check")
    assert job is not None
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert fields["hour"] == "0" and fields["minute"] == "0"
    assert str(job.trigger.timezone) == "UTC"


# ====================================================================== recommendations: cold start

@pytest.mark.parametrize("age,stage,first_query", [
    (15, "teen", "school backpack"),
    (25, "young adult", "wireless earbuds"),
    (40, "adult", "smart watch"),
    (55, "middle age", "home appliances"),
    (70, "senior", "health monitoring device"),
    (None, "adult", "smart watch"),
])
def test_cold_start_uses_age_band(env, age, stage, first_query):
    with env["factory"]() as db:
        user = _make_user(db, "cold@example.test", age=age, gender=None)
        db.commit()
        result = build_recommendations(db, user)
    assert result["learning_status"] == "cold_start" and result["behavior_events"] == 0
    by_query = {i["search_query"]: i for i in result["items"]}
    assert first_query in by_query
    assert by_query[first_query]["reason"] == f"Suggested for {'an' if stage == 'adult' else 'a'} {stage} profile."


@pytest.mark.parametrize("gender,query", [("male", "men's personal care"), ("female", "women's personal care"),
                                          ("non_binary", "personal care"), ("prefer_not_to_say", "personal care"),
                                          (None, "personal care")])
def test_gender_catalog_suggestion(env, gender, query):
    with env["factory"]() as db:
        user = _make_user(db, "g@example.test", age=40, gender=gender)
        db.commit()
        result = build_recommendations(db, user)
    assert query in [i["search_query"] for i in result["items"]]


# ====================================================================== recommendations: learning

def test_searches_and_clicks_rerank_suggestions(env):
    with env["factory"]() as db:
        user = _make_user(db, "learn@example.test", age=40)  # adult: smart watch first by default
        before = [i["search_query"] for i in build_recommendations(db, user)["items"]]
        db.add(SearchHistory(user_id=user.id, query="office chair", result_count=5))
        db.add(ProductInteraction(user_id=user.id, search_query="office chair", product_name="Desk Organizer",
                                  category="office essentials", platform="Amazon"))
        db.commit()
        result = build_recommendations(db, user)
    assert result["learning_status"] == "personalized" and result["behavior_events"] == 2
    assert before[0] != "office essentials"
    top = result["items"][0]
    assert top["search_query"] == "office essentials"
    assert top["reason"] == "Related to your recent searches and product clicks."


def test_recent_activity_beats_old_activity(env):
    with env["factory"]() as db:
        user = _make_user(db, "recent@example.test", age=25)  # young adult candidates
        old = _now() - timedelta(days=170)
        db.add_all([
            SearchHistory(user_id=user.id, query="smart watch straps", result_count=4, created_at=old),
            SearchHistory(user_id=user.id, query="fitness tracker band", result_count=4, created_at=_now()),
        ])
        db.commit()
        queries = [i["search_query"] for i in build_recommendations(db, user)["items"]]
    assert queries.index("fitness products") < queries.index("smart watch")


def test_already_searched_queries_are_not_suggested_again(env):
    with env["factory"]() as db:
        user = _make_user(db, "seen@example.test", age=25)
        db.add(SearchHistory(user_id=user.id, query="  Wireless   EARBUDS ", result_count=3))
        db.commit()
        queries = [i["search_query"].casefold() for i in build_recommendations(db, user)["items"]]
    assert "wireless earbuds" not in queries


def test_zero_result_and_expired_searches_are_ignored(env):
    with env["factory"]() as db:
        user = _make_user(db, "ignore@example.test", age=25)
        db.add_all([
            SearchHistory(user_id=user.id, query="xyzzy gadget", result_count=0),
            SearchHistory(user_id=user.id, query="fitness band", result_count=3,
                          created_at=_now() - timedelta(days=181)),
        ])
        db.commit()
        result = build_recommendations(db, user)
    assert result["learning_status"] == "cold_start" and result["behavior_events"] == 0


def test_popular_needs_two_other_signed_in_users(env):
    with env["factory"]() as db:
        me = _make_user(db, "me@example.test")
        a = _make_user(db, "a@example.test")
        b = _make_user(db, "b@example.test")
        db.add_all([
            # one user searching three times is not "popular"
            *[SearchHistory(user_id=a.id, query="secret hobby kit", result_count=2) for _ in range(3)],
            # anonymous searches never count
            SearchHistory(user_id=None, query="anonymous thing", result_count=2),
            SearchHistory(user_id=None, query="anonymous thing", result_count=2),
            # two different users, differently written: grouped and shown
            SearchHistory(user_id=a.id, query="Basmati Rice", result_count=2),
            SearchHistory(user_id=b.id, query="basmati rice ", result_count=2),
        ])
        db.commit()
        queries = [i["search_query"].casefold().strip() for i in build_recommendations(db, me, limit=50)["items"]]
    assert "secret hobby kit" not in queries
    assert "anonymous thing" not in queries
    assert queries.count("basmati rice") == 1


def test_my_own_searches_never_count_as_popular_for_me(env):
    with env["factory"]() as db:
        me = _make_user(db, "me@example.test")
        other = _make_user(db, "other@example.test")
        db.add_all([SearchHistory(user_id=me.id, query="green tea", result_count=2),
                    SearchHistory(user_id=other.id, query="green tea", result_count=2)])
        db.commit()
        assert "green tea" not in [i["search_query"] for i in build_recommendations(db, other, limit=50)["items"]]


def test_no_duplicate_suggestions_and_limit_respected(env):
    with env["factory"]() as db:
        me = _make_user(db, "me@example.test", age=25)
        others = [_make_user(db, f"o{i}@example.test") for i in range(3)]
        for o in others:  # 3 users each search the same 4 things; "Wireless Earbuds" is also a profile item
            db.add_all([SearchHistory(user_id=o.id, query=q, result_count=2)
                        for q in ("Wireless Earbuds", "rice", "dal", "ghee")])
        db.commit()
        items = build_recommendations(db, me)["items"]
    keys = [i["search_query"].casefold() for i in items]
    assert len(items) == 6 and len(keys) == len(set(keys))


# ====================================================================== recommendations: API

def test_recommendations_api_requires_sign_in_and_returns_profile(env):
    client = env["client"]
    assert client.get("/api/recommendations").status_code == 401
    with env["factory"]() as db:
        user = _make_user(db, "api@example.test", age=19, gender="male")
        db.commit()
        uid = user.id
    data = client.get("/api/recommendations", headers=_auth(uid)).json()
    assert data["profile"] == {"age": 19, "gender": "male"} and data["personalized"] is True
    assert data["model"] == "tfidf_content_similarity" and len(data["items"]) == 5
    assert all(set(i) == {"title", "search_query", "reason"} for i in data["items"])


def test_click_tracking_api_records_and_validates(env):
    client = env["client"]
    with env["factory"]() as db:
        user = _make_user(db, "click@example.test")
        db.commit()
        uid = user.id
    body = {"search_query": "earbuds", "product_name": "boAt Airdopes 141", "brand": "boAt", "platform": "Amazon"}
    assert client.post("/api/recommendations/interactions", json=body).status_code == 401
    assert client.post("/api/recommendations/interactions", headers=_auth(uid), json=body).status_code == 201
    for bad in ({**body, "product_name": "   "}, {**body, "platform": ""}, {**body, "product_name": "x" * 501},
                {k: v for k, v in body.items() if k != "product_name"}):
        assert client.post("/api/recommendations/interactions", headers=_auth(uid), json=bad).status_code == 422
    with env["factory"]() as db:
        rows = db.query(ProductInteraction).all()
    assert len(rows) == 1 and rows[0].user_id == uid and rows[0].brand == "boAt"
    # the click now shapes this user's ranking
    assert client.get("/api/recommendations", headers=_auth(uid)).json()["learning_status"] == "personalized"


# ====================================================================== recommendations: tracked products

def _listing_with_price(db, external_id, name, brand, platform, price, availability="in_stock", days_ago=0, quantity=None):
    product = Product(external_id=external_id, name=name, brand=brand, quantity=quantity)
    db.add(product)
    db.flush()
    db.add(PriceHistory(product_id=product.id, platform=platform, selling_price=price, availability=availability,
                        observed_at=_now() - timedelta(days=days_ago)))
    return product


def test_no_product_suggestions_without_activity(env):
    with env["factory"]() as db:
        user = _make_user(db, "new@example.test")
        _listing_with_price(db, "a", "Amul Toned Milk", "Amul", "BlinkIt", 27)
        db.commit()
        assert build_recommendations(db, user)["products"] == []


def test_related_product_is_suggested_at_cheapest_in_stock_store(env):
    with env["factory"]() as db:
        user = _make_user(db, "buyer@example.test")
        db.add(SearchHistory(user_id=user.id, query="wireless earbuds", result_count=4))
        a = _listing_with_price(db, "nb-amz", "OnePlus Nord Buds 3 Wireless Earbuds", "OnePlus", "Amazon", 2299)
        b = _listing_with_price(db, "nb-fk", "OnePlus Nord Buds 3 TWS Earbuds", "OnePlus", "Flipkart", 2199, "out_of_stock")
        c = _listing_with_price(db, "nb-zp", "OnePlus Nord Buds 3 Earbuds", "OnePlus", "Zepto", 2249)
        _listing_with_price(db, "rice", "India Gate Basmati Rice", "India Gate", "Amazon", 210)
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert len(products) == 1  # the rice is unrelated
    top = products[0]
    assert top["price"] == 2249 and top["platform"] == "Zepto"   # 2199 is out of stock
    assert top["store_count"] == 2 and set(top["product_ids"]) == {a.id, c.id} and b.id not in top["product_ids"]
    assert top["reason"] == "Because you searched “wireless earbuds”."


def test_a_deal_click_is_not_called_a_search(env):
    # Older Deals page clicks stored the section name ("Shoes & footwear") as their query.
    with env["factory"]() as db:
        user = _make_user(db, "dealer@example.test")
        db.add(ProductInteraction(user_id=user.id, search_query="Shoes & footwear", product_name="Lapster Laptop Camera Cover",
                                  brand="Lapster", category="Accessories", platform="Amazon"))
        _listing_with_price(db, "cover", "Lapster Laptop Camera Cover Pack of 6", "Lapster", "Amazon", 99)
        _listing_with_price(db, "heels", "Ayush Footwear Women Heels", "Ayush", "Flipkart", 272)
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert [p["title"] if "title" in p else p["name"] for p in products] == ["Lapster Laptop Camera Cover Pack of 6"]
    assert products[0]["reason"] == "Similar to “Lapster Laptop Camera Cover”, which you viewed."


def test_a_click_after_a_real_search_keeps_the_search_reason(env):
    with env["factory"]() as db:
        user = _make_user(db, "searcher@example.test")
        db.add(SearchHistory(user_id=user.id, query="camera cover", result_count=4))
        db.add(ProductInteraction(user_id=user.id, search_query="camera cover", product_name="Lapster Laptop Camera Cover",
                                  brand="Lapster", platform="Amazon"))
        _listing_with_price(db, "cover", "Lapster Laptop Camera Cover Pack of 6", "Lapster", "Amazon", 99)
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert products[0]["reason"] == "Because you searched “camera cover”."


def test_one_letter_words_do_not_match(env):
    # "Cashew I Jeera I Digestive" shares only the letter "i" with "i phone 17".
    with env["factory"]() as db:
        user = _make_user(db, "letters@example.test")
        db.add(SearchHistory(user_id=user.id, query="i phone 17", result_count=4))
        phone = _listing_with_price(db, "ip17", "iPhone 17 (256 GB, Black)", "Apple", "Flipkart", 89900)
        _listing_with_price(db, "cookies", "Unibic Cookies Assorted|Fruit&Nut||Honey Oatmeal I Cashew I Jeera I Digestive", "", "Zepto", 20)
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert [p["product_id"] for p in products] == [phone.id]
    assert products[0]["reason"] == "Because you searched “i phone 17”."


def test_t_shirt_search_still_finds_t_shirts(env):
    with env["factory"]() as db:
        user = _make_user(db, "tee@example.test")
        db.add(SearchHistory(user_id=user.id, query="T shirt", result_count=4))
        tee = _listing_with_price(db, "tee", "Allen Solly Men Polo T-Shirt", "Allen Solly", "Amazon", 599)
        db.commit()
        assert [p["product_id"] for p in build_recommendations(db, user)["products"]] == [tee.id]


def test_the_product_you_opened_is_not_called_similar_to_itself(env):
    with env["factory"]() as db:
        user = _make_user(db, "opener@example.test")
        db.add(ProductInteraction(user_id=user.id, search_query="", product_name="Lapster Laptop Camera Cover",
                                  brand="Lapster", platform="Amazon"))
        _listing_with_price(db, "cover", "Lapster Laptop Camera Cover", "Lapster", "Amazon", 99)
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert products[0]["reason"] == "You opened this product earlier."


def test_watched_products_are_not_suggested_on_any_store(env):
    with env["factory"]() as db:
        user = _make_user(db, "watcher@example.test")
        db.add(SearchHistory(user_id=user.id, query="basmati rice", result_count=4))
        watched = _listing_with_price(db, "ig-amz", "India Gate Basmati Rice Classic", "India Gate", "Amazon", 210, quantity="1 kg")
        _listing_with_price(db, "ig-fk", "India Gate Classic Basmati Rice", "India Gate", "Flipkart", 205, quantity="1 kg")
        other = _listing_with_price(db, "dw-amz", "Daawat Rozana Basmati Rice", "Daawat", "Amazon", 189, quantity="1 kg")
        db.add(Wishlist(user_id=user.id, product_id=watched.id))
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert [p["product_id"] for p in products] == [other.id]


def test_products_with_alerts_are_not_suggested(env):
    with env["factory"]() as db:
        user = _make_user(db, "alerted@example.test")
        db.add(SearchHistory(user_id=user.id, query="coffee", result_count=4))
        p = _listing_with_price(db, "bru", "Bru Instant Coffee", "Bru", "BlinkIt", 299)
        db.add(PriceAlert(user_id=user.id, product_id=p.id, target_price=250))
        db.commit()
        assert build_recommendations(db, user)["products"] == []


def test_stale_prices_and_old_activity_are_not_suggested(env):
    with env["factory"]() as db:
        user = _make_user(db, "stale@example.test")
        db.add(SearchHistory(user_id=user.id, query="coffee", result_count=4))
        _listing_with_price(db, "old", "Bru Instant Coffee", "Bru", "BlinkIt", 299, days_ago=20)
        db.commit()
        assert build_recommendations(db, user)["products"] == []


def test_at_most_eight_product_suggestions(env):
    with env["factory"]() as db:
        user = _make_user(db, "many@example.test")
        db.add(SearchHistory(user_id=user.id, query="coffee", result_count=4))
        for i, brand in enumerate(["Bru", "Nescafe", "Davidoff", "Sleepy Owl", "Blue Tokai", "Continental",
                                   "Rage", "Lavazza", "Starbucks", "Tata"]):
            _listing_with_price(db, f"c{i}", f"{brand} Instant Coffee", brand, "Amazon", 200 + i)
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert len(products) == 8 and len({p["product_id"] for p in products}) == 8


def test_the_same_model_in_another_colour_is_not_a_second_pick(env):
    with env["factory"]() as db:
        user = _make_user(db, "colours@example.test")
        db.add(SearchHistory(user_id=user.id, query="iphone 17", result_count=4))
        _listing_with_price(db, "black", "Apple iPhone 17 (Black, 256 GB)", "Apple", "Flipkart", 89100)
        _listing_with_price(db, "sage", "Apple iPhone 17 (Sage, 256 GB)", "Apple", "Flipkart", 89100)
        big = _listing_with_price(db, "big", "Apple iPhone 17 (Black, 512 GB)", "Apple", "Flipkart", 114100)
        db.commit()
        products = build_recommendations(db, user)["products"]
    assert len(products) == 2 and big.id in {p["product_id"] for p in products}


def test_product_suggestions_on_demo_data(env):
    from backend import seed as seed_module
    with env["factory"]() as db:
        seed_module.seed(db)
        users = {u.email.split("@")[0]: u for u in db.query(User)}
        asha = build_recommendations(db, users["asha"])["products"]
        vikram = build_recommendations(db, users["vikram"])["products"]
        assert build_recommendations(db, users["neha"])["products"] == []
    asha_names = " | ".join(p["name"] for p in asha)
    assert "Nandini" in asha_names and "Nord Buds" in asha_names and "Fortune" in asha_names
    assert "Amul" not in asha_names and "boAt" not in asha_names  # already on her Watchlist
    buds = next(p for p in asha if "Nord Buds" in p["name"])
    assert buds["platform"] == "Amazon" and buds["price"] == 2299  # Flipkart's 2199 is out of stock
    assert {p["brand"] for p in vikram} >= {"Amazfit", "Bru", "Daawat"}
    assert all(p["is_sample"] for p in asha + vikram)


def test_recommendations_api_returns_products(env):
    with env["factory"]() as db:
        user = _make_user(db, "apiprod@example.test")
        db.add(SearchHistory(user_id=user.id, query="coffee", result_count=4))
        _listing_with_price(db, "bru", "Bru Instant Coffee", "Bru", "BlinkIt", 299)
        db.commit()
        uid = user.id
    data = env["client"].get("/api/recommendations", headers=_auth(uid)).json()
    assert [p["name"] for p in data["products"]] == ["Bru Instant Coffee"]
    assert set(data["products"][0]) >= {"product_id", "product_ids", "price", "platform", "store_count", "reason", "is_sample"}


def test_alert_target_far_below_latest_price_is_rejected(env):
    user_id, product_id, _ = _setup_alert(env["factory"], 50, [(120, "in_stock")])
    response = env["client"].post("/api/alerts", headers=_auth(user_id), json={"product_id": product_id, "target_price": 1})
    assert response.status_code == 422
    assert "₹12.00" in response.json()["detail"]
    ok = env["client"].post("/api/alerts", headers=_auth(user_id), json={"product_id": product_id, "target_price": 12})
    assert ok.status_code == 200


def test_alerts_and_watchlist_include_latest_price(env):
    user_id, product_id, _ = _setup_alert(env["factory"], 50, [(120, "in_stock")])
    alerts = env["client"].get("/api/alerts", headers=_auth(user_id)).json()["items"]
    assert alerts[0]["latest"]["price"] == 120 and alerts[0]["latest"]["in_stock"] is True
    env["client"].post(f"/api/wishlist?product_id={product_id}", headers=_auth(user_id))
    items = env["client"].get("/api/wishlist", headers=_auth(user_id)).json()["items"]
    assert items[0]["latest"]["price"] == 120
