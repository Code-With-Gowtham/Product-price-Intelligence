"""Saved customer ratings and the value score (ratings, price and discount together)."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceHistory, Product, SearchHistory, User
from backend.services.price_tracking import record_price_observations
from backend.services.product_matching import confidence, is_accessory
from backend.services.recommendation_model import build_recommendations
from backend.services.value_score import USUAL_RATING, add_value_scores, fair_rating


@pytest.fixture()
def env(monkeypatch):
    async def no_store_call(*args, **kwargs):
        raise AssertionError("saved ratings must not need a store API call")

    monkeypatch.setattr("backend.routers.products.group_search", no_store_call)
    monkeypatch.setattr("backend.config.settings.saved_results_first", True)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    yield {"client": TestClient(app), "factory": factory}
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def _item(name="Gaming Mouse", price=500.0, rating=4.4, count=1000, claimed=0, verdict="none", checked=None, **extra):
    return {"name": name, "selling_price": price, "rating": rating, "rating_count": count, "availability": "in_stock",
            "check": {"claimed": claimed, "verdict": verdict, "checked": checked}, **extra}


# ------------------------------------------------------------- quality

def test_a_few_top_ratings_do_not_beat_many_good_ones():
    assert fair_rating(5.0, 3) < fair_rating(4.4, 5000)
    assert fair_rating(1.0, 1) > 4.0  # one unhappy buyer does not sink a product either


def test_many_ratings_speak_for_themselves():
    assert fair_rating(4.6, 100_000) == 4.6 and fair_rating(3.2, 100_000) == 3.2


@pytest.mark.parametrize("rating, count, expected", [(None, None, None), (0, 10, None), (USUAL_RATING, None, USUAL_RATING)])
def test_missing_ratings(rating, count, expected):
    assert fair_rating(rating, count) == expected


@pytest.mark.parametrize("extra", [{"rating": None, "count": None}, {"count": 9}, {"count": None}, {"price": None}])
def test_no_score_without_enough_to_go_on(extra):
    assert add_value_scores([_item(**extra)])[0]["value"] is None


# ------------------------------------------------------------- price and discount

def test_price_is_judged_against_similar_products():
    items = add_value_scores([_item(price=price) for price in (250, 500, 500, 500, 1000)])
    assert [item["value"]["price"] for item in items] == [100, 50, 50, 50, 0]
    assert [item["value"]["below_similar"] for item in items] == [50, 0, 0, 0, -100]


def test_price_is_neutral_with_too_few_similar_products():
    items = add_value_scores([_item(price=price) for price in (100, 500, 500, 500)] + [_item(name="HP Laptop", price=50000)])
    assert {(item["value"]["price"], item["value"]["below_similar"]) for item in items} == {(50, None)}


def test_groceries_are_compared_per_kg():
    big = _item(name="Basmati Rice", price=400, quantity="5 kg")
    items = add_value_scores([big] + [_item(name="Basmati Rice", price=100, quantity="1 kg") for _ in range(4)])
    assert items[0]["value"]["below_similar"] == 20  # Rs 80 per kg against Rs 100, although the pack costs more


@pytest.mark.parametrize("name, others", [
    ("Prism Gaming Mouse Pad", "Gaming Mouse"),
    ("Sona Masoori Rice 1 kg", "Basmati Rice 1 kg"),
    ("HP 15 Laptop", "ASUS TUF Gaming Laptop"),
    ("Laptop Sleeve", "Laptop Stand"),
])
def test_only_the_same_kind_of_product_is_similar(name, others):
    items = add_value_scores([_item(name=name, price=80)] + [_item(name=others, price=500) for _ in range(6)])
    assert items[0]["value"]["below_similar"] is None and items[1]["value"]["below_similar"] == 0


@pytest.mark.parametrize("query, name, related", [
    ("gaming mouse", "Prism Gaming Mouse Pad", True),
    ("mouse", "Extended Mousepad XL", True),
    ("gaming mouse", "Phero Wired Gaming Mouse with Mouse Pad", False),
    ("gaming mouse pad", "Prism Gaming Mouse Pad", False),
    ("mousepad", "Prism Gaming Mouse Pad", False),
])
def test_a_mouse_pad_is_not_a_mouse(query, name, related):
    assert is_accessory({"name": name}, query) is related


@pytest.mark.parametrize("other, same", [
    ("Daawat Brown Basmati Rice (Long Grain)", False),
    ("Daawat Rozana Super Basmati Rice (Long Grain)", False),
    ("Super Basmati Rice (Long Grain) (Basmati Akki)", True),
])
def test_rice_varieties_are_different_products(other, same):
    first = {"name": "Daawat Super Basmati Rice (Long Grain)", "brand": "Daawat", "quantity": "1 kg"}
    assert (confidence(first, {"name": other, "brand": "Daawat", "quantity": "1 kg"}) >= 80) is same


def test_rice_of_unknown_size_is_not_matched():
    known = {"name": "Biryani Pure Basmati Rice", "brand": "Daawat", "quantity": "500 g"}
    assert confidence(known, {**known, "quantity": None}) == 0 and confidence(known, known) >= 80


def test_out_of_stock_prices_do_not_move_the_usual_price():
    items = add_value_scores([_item(price=500) for _ in range(5)] + [_item(price=5) | {"availability": "out_of_stock"} for _ in range(9)])
    assert items[0]["value"]["below_similar"] == 0


@pytest.mark.parametrize("check, points", [
    (dict(claimed=0, verdict="none"), 0),
    (dict(claimed=40, verdict="confirmed", checked=40), 80),
    (dict(claimed=59, verdict="smaller", checked=29), 58),   # only the checked part counts
    (dict(claimed=40, verdict="unchecked"), 40),             # half, until it is checked
    (dict(claimed=90, verdict="confirmed", checked=90), 100),
])
def test_discount_points(check, points):
    assert add_value_scores([_item(**check)])[0]["value"]["discount"] == points


def test_score_adds_up_and_quality_counts_most():
    value = add_value_scores([_item(rating=4.7, count=1_000_000, claimed=50, verdict="confirmed", checked=50)])[0]["value"]
    assert (value["quality"], value["price"], value["discount"], value["score"]) == (100, 50, 100, 85)
    poor, good = add_value_scores([_item(rating=3.0, count=9000, claimed=60, verdict="confirmed", checked=60), _item(rating=4.6, count=9000)])
    assert good["value"]["score"] > poor["value"]["score"]  # a big discount does not make up for a poor product


# ------------------------------------------------------------- saving ratings, search and recommendations

def _listing(name, rating=None, count=None, price=500.0, platform="Amazon", brand=None):
    return {"external_id": f"{platform}-{name}", "name": name, "brand": brand, "platform": platform, "selling_price": price,
            "mrp": None, "availability": "in_stock", "rating": rating, "rating_count": count}


def test_ratings_are_saved_and_kept_when_the_store_sends_none(env):
    with env["factory"]() as db:
        record_price_observations(db, [_listing("Gaming Mouse", 4.2, 900)])
        record_price_observations(db, [_listing("Gaming Mouse")])
        assert db.query(Product.rating, Product.rating_count).one() == (4.2, 900)
        record_price_observations(db, [_listing("Gaming Mouse", 4.5, None)])
        assert db.query(Product.rating, Product.rating_count).one() == (4.5, None)


def test_saved_search_has_ratings_and_scores(env):
    with env["factory"]() as db:
        record_price_observations(db, [_listing(f"Gaming Mouse {n}x", 4.0 + n / 10, 500) for n in range(5)] + [_listing("Gaming Mouse Zed")])
    reply = env["client"].get("/api/products/search?q=gaming mouse").json()
    offers = {offer["name"]: offer for group in reply["groups"] for offer in group["offers"]}
    assert reply["source"] == "saved" and len(offers) == 6
    assert offers["Gaming Mouse 4x"]["rating"] == 4.4 and offers["Gaming Mouse 4x"]["rating_count"] == 500
    assert offers["Gaming Mouse 4x"]["value"]["score"] > offers["Gaming Mouse 0x"]["value"]["score"]
    assert offers["Gaming Mouse Zed"]["value"] is None


def _picks(env, listings, query="gaming mouse"):
    with env["factory"]() as db:
        user = User(name="Asha", email="asha@example.com", password_hash="x")
        db.add(user)
        db.flush()
        db.add(SearchHistory(user_id=user.id, query=query, result_count=5, created_at=datetime.utcnow() - timedelta(hours=1)))
        record_price_observations(db, listings)
        return build_recommendations(db, user)["products"]


def test_better_rated_product_is_recommended_first(env):
    picks = _picks(env, [_listing("Alpha Gaming Mouse", 3.4, 4000, brand="Alpha"), _listing("Bravo Gaming Mouse", 4.6, 4000, brand="Bravo"),
                         _listing("Carbo Gaming Mouse", brand="Carbo")])
    assert [pick["brand"] for pick in picks] == ["Bravo", "Carbo", "Alpha"]  # the unrated one is neither helped nor hurt
    assert (picks[0]["rating"], picks[0]["rating_count"]) == (4.6, 4000) and picks[1]["value"] is None


def test_quality_does_not_override_what_the_shopper_wants(env):
    picks = _picks(env, [_listing("Alpha Gaming Mouse", 3.4, 4000, brand="Alpha"),
                         _listing("Bravo Gaming Chair With Footrest And Lumbar Support", 4.9, 90000, brand="Bravo")])
    assert picks[0]["brand"] == "Alpha"


def test_best_value_can_be_the_usual_sort(env):
    client = env["client"]
    token = client.post("/api/auth/register", json={"name": "Asha", "email": "a@example.com", "password": "a-password", "age": 25,
                                                    "gender": "female"}).json()["access_token"]
    reply = client.patch("/api/auth/me/preferences", json={"default_sort": "value"}, headers={"Authorization": f"Bearer {token}"})
    assert reply.status_code == 200 and reply.json()["default_sort"] == "value"
