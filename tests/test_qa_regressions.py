"""Regression tests for problems found by the full-site QA run with live store data (December 2026)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceAlert, PriceHistory, Product, SearchHistory, User, Wishlist
from backend.routers import products as products_router
from backend.scheduler import jobs
from backend.services.product_matching import match_products, split_by_relevance
from backend.services.quickcommerce import _checked_quantity
from backend.services.recommendation_model import build_recommendations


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


def _offer(platform, name, price, brand="", quantity=None, external_id=None):
    return {"external_id": external_id or f"{platform}-{name}", "name": name, "brand": brand, "quantity": quantity,
            "platform": platform, "selling_price": price, "mrp": None, "availability": "in_stock", "url": None}


# ------------------------------------------------------------------ matching with live-data shapes

def test_brandless_listing_must_name_the_other_brand():
    # Amazon sends no brand field. These pairs were grouped as one product with a fake saving.
    pairs = [
        (_offer("Amazon", "Anveshan Cold-Pressed Khapli Multigrain Atta (2Kg)", 295, quantity="2Kg"),
         _offer("Flipkart", "Sugar.fit Multigrain Atta Low GI 8-in-1 Flour(2kg)", 329, "Sugar.fit", "2 kg")),
        (_offer("Amazon", "MillD High Protein Atta, 1kg", 249, quantity="1kg"),
         _offer("BlinkIt", "High Protein Atta", 71, "Aashirvaad", "1 kg")),
    ]
    for a, b in pairs:
        assert len(match_products([a, b])) == 2, (a["name"], b["name"])


def test_brandless_listing_that_names_the_brand_still_matches():
    a = _offer("Amazon", "Aashirvaad Superior MP Atta, 1kg Pack", 70, quantity="1kg")
    b = _offer("BlinkIt", "Superior MP Atta", 65, "Aashirvaad", "1 kg")
    assert len(match_products([a, b])) == 1


def test_items_not_mentioning_the_search_move_to_related():
    items = [_offer("Flipkart", f"Brand{i} Chakki Atta", 50 + i) for i in range(6)]
    items += [_offer("Flipkart", "NAGA Maida", 92), _offer("Flipkart", "FORTUNE SUJI SEMOLINA", 288)]
    main, related = split_by_relevance(items, "atta")
    assert {i["name"] for i in related} == {"NAGA Maida", "FORTUNE SUJI SEMOLINA"} and len(main) == 6


def test_relevance_rule_does_not_fire_when_few_results_name_the_search():
    items = [_offer("Amazon", "Apple iPhone 17 (256 GB)", 1), _offer("Amazon", "Samsung Galaxy S25", 2),
             _offer("Amazon", "Budget Smartphone X", 3)]
    main, related = split_by_relevance(items, "smartphone")
    assert len(main) == 3 and related == []


def test_plural_and_singular_count_as_mentions():
    items = [_offer("Amazon", "Parle-G Biscuit", 10), _offer("Amazon", "Good Day Biscuits", 20)]
    assert split_by_relevance(items, "biscuits")[1] == []


def test_offers_without_a_price_stay_visible_after_priced_ones():
    groups = match_products([
        _offer("Amazon", "Fortune Chakki Fresh Atta, 5kg", None, quantity="5kg"),
        _offer("Zepto", "Fortune Chakki Fresh Atta 5 kg", 269, "Fortune", "5 kg"),
        _offer("Amazon", "Unpriced Only Atta 1kg", None, quantity="1kg"),
        _offer("BlinkIt", "Organic Atta", 74, "Aashirvaad", "1 kg"),
    ])
    fortune = next(g for g in groups if "Fortune" in g["representative"]["name"])
    assert [o["selling_price"] for o in fortune["offers"]] == [269, None] and fortune["lowest_price"] == 269
    assert groups[-1]["lowest_price"] is None  # a product with no price at all is listed last


def test_store_size_off_by_1000_uses_the_title():
    assert _checked_quantity("2 g", "AASHIRVAAD ATTA 2 KG") == "2 KG"
    assert _checked_quantity("5 kg", "Atta 5 kg") == "5 kg"
    assert _checked_quantity("1 kg, Pack of 2", "Kasturi MIX 1 KG (2 * 500g)") == "1 kg, Pack of 2"
    assert _checked_quantity(None, "Atta 2 KG") is None


# ------------------------------------------------------------------ cached replies are not new prices

def test_cached_search_reply_does_not_add_price_observations(env, monkeypatch):
    calls = {"n": 0}

    async def fake_group_search(db, query, lat, lon, platforms, pincode=None, limit=30, page=1, city=None, saved_only=False):
        calls["n"] += 1
        payload = {"items": [_offer("BlinkIt", "Organic Atta", 74, "Aashirvaad", "1 kg", "live-organic-atta")], "count": 1}
        return payload if calls["n"] == 1 else {**payload, "cached": True}

    monkeypatch.setattr(products_router, "group_search", fake_group_search)
    client = env["client"]
    for _ in range(3):
        assert client.get("/api/products/search?q=atta").status_code == 200
    with env["factory"]() as db:
        assert db.query(PriceHistory).count() == 1
        assert db.query(SearchHistory).count() == 3  # each search is still logged


# ------------------------------------------------------------------ nightly refresh

def test_nightly_refresh_ignores_demo_users_live_products(env):
    with env["factory"]() as db:
        demo = User(name="Demo", email="asha@demo.nexbuy.example", password_hash="x")
        real = User(name="Real", email="real@example.test", password_hash="x")
        demo_live = Product(external_id="live-1", name="Demo watched atta")
        real_live = Product(external_id="live-2", name="Real watched atta")
        db.add_all([demo, real, demo_live, real_live])
        db.flush()
        db.add_all([Wishlist(user_id=demo.id, product_id=demo_live.id),
                    PriceAlert(user_id=demo.id, product_id=demo_live.id, target_price=10),
                    Wishlist(user_id=real.id, product_id=real_live.id)])
        db.commit()
        assert jobs.collect_daily_queries(db) == ["Real watched atta"]


# ------------------------------------------------------------------ out-of-stock in basket and assistant

def _priced(db, external_id, name, platform, price, availability="in_stock", quantity=None):
    product = Product(external_id=external_id, name=name, quantity=quantity)
    db.add(product)
    db.flush()
    db.add(PriceHistory(product_id=product.id, platform=platform, selling_price=price, availability=availability,
                        observed_at=_now()))
    return product


def test_basket_ignores_out_of_stock_prices(env):
    with env["factory"]() as db:
        a = _priced(db, "a", "Buds", "Amazon", 2299)
        b = _priced(db, "b", "Buds", "Flipkart", 2199, "out_of_stock")
        db.commit()
        ids = [a.id, b.id]
    data = env["client"].post("/api/compare/basket", json={"lines": [ids]}).json()
    assert data["cheapest_mix_total"] == 2299 and [o["platform"] for o in data["lines"][0]["offers"]] == ["Amazon"]


def test_assistant_skips_out_of_stock_and_ranks_by_value(env):
    with env["factory"]() as db:
        _priced(db, "a1", "Small Atta", "BlinkIt", 64, quantity="1 kg")         # ₹64/kg
        _priced(db, "a5", "Family Atta", "Amazon", 262, quantity="5 kg")        # ₹52.4/kg: better value
        _priced(db, "ax", "Sold Out Atta", "Zepto", 40, "out_of_stock", quantity="1 kg")
        db.commit()
    data = env["client"].post("/api/ai/chat", json={"message": "cheapest atta"}).json()
    assert [p["name"] for p in data["products"]] == ["Family Atta", "Small Atta"]
    assert data["reply"].startswith('Best value per kg for “atta”') and "₹52/kg" in data["reply"]


# ------------------------------------------------------------------ picks are spread across searches

def test_one_search_cannot_take_every_pick(env):
    with env["factory"]() as db:
        user = User(name="U", email="u@example.test", password_hash="x")
        db.add(user)
        db.flush()
        db.add_all([SearchHistory(user_id=user.id, query="atta", result_count=5, created_at=_now()),
                    SearchHistory(user_id=user.id, query="milk", result_count=5, created_at=_now() - timedelta(days=20))])
        for i in range(10):
            _priced(db, f"atta{i}", f"Brand{i} Chakki Atta", "BlinkIt", 60 + i)
        _priced(db, "milk", "Nandini Toned Milk", "BlinkIt", 27)
        db.commit()
        names = [p["name"] for p in build_recommendations(db, user)["products"]]
    assert len(names) == 8 and "Nandini Toned Milk" in names
    assert sum("Atta" in n for n in names) == 7  # 2 by the cap, then the spare slots are filled in score order


def test_many_listings_for_one_search_still_leave_room_for_other_searches(env):
    # Live data: one "atta" search brought 60 listings and took all 4 picks.
    with env["factory"]() as db:
        user = User(name="U", email="u2@example.test", password_hash="x")
        db.add(user)
        db.flush()
        db.add_all([SearchHistory(user_id=user.id, query="atta", result_count=60, created_at=_now()),
                    SearchHistory(user_id=user.id, query="milk", result_count=5, created_at=_now() - timedelta(days=10)),
                    SearchHistory(user_id=user.id, query="wireless earbuds", result_count=5, created_at=_now() - timedelta(days=12))])
        for i in range(30):
            _priced(db, f"atta{i}", f"Brand{i} Chakki Atta", "BlinkIt", 60 + i)
        _priced(db, "milk", "Nandini Toned Milk", "BlinkIt", 27)
        _priced(db, "buds", "OnePlus Nord Buds 3 Wireless Earbuds", "Amazon", 2299)
        db.commit()
        picks = build_recommendations(db, user)["products"]
    reasons = [p["reason"] for p in picks]
    assert len(picks) == 8 and reasons.count("Because you searched “atta”.") == 6
    assert {"Nandini Toned Milk", "OnePlus Nord Buds 3 Wireless Earbuds"} <= {p["name"] for p in picks}


def test_assistant_names_the_brand_when_the_store_leaves_it_out(env):
    with env["factory"]() as db:
        product = _priced(db, "wf", "Chakki Atta (100% Atta, 0% Maida)", "BlinkIt", 419, quantity="10 kg")
        product.brand = "Whole Farm"
        db.commit()
    reply = env["client"].post("/api/ai/chat", json={"message": "cheapest atta"}).json()["reply"]
    assert "Whole Farm Chakki Atta" in reply
