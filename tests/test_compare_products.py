"""Basket product comparison: /api/compare/products uses recorded prices only (no store calls)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, get_db
from backend.main import app
from backend.models import PriceHistory, Product
from backend.routers.other import deal_score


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


def _product(db, external_id, name, quantity=None):
    product = Product(external_id=external_id, name=name, quantity=quantity, image_url=f"https://img.example/{external_id}.png")
    db.add(product)
    db.flush()
    return product.id


def _price(db, product_id, platform, price, mrp=None, days_ago=0, availability="in_stock"):
    db.add(PriceHistory(product_id=product_id, platform=platform, selling_price=price, mrp=mrp,
                        availability=availability, observed_at=_now() - timedelta(days=days_ago),
                        source_url=f"https://www.{platform.lower()}.com/p/{product_id}"))
    db.flush()


def test_deal_score_rewards_a_price_at_its_30_day_low():
    assert deal_score(100, 200, 100, 150) == 50 + 25 + 15  # at the low, 50% off
    assert deal_score(150, None, 100, 150) == 0             # at the 30-day high, no discount
    assert deal_score(None, 200, 100, 150) is None          # no price: no score
    assert deal_score(100, None, None, None) == 25          # no history: neutral position only


def test_compare_two_basket_items_side_by_side(env):
    with env["factory"]() as db:
        atta_amazon = _product(db, "a1", "Aashirvaad Atta 5 kg", "5 kg")
        atta_flipkart = _product(db, "a2", "Aashirvaad Atta 5 kg", "5 kg")
        _price(db, atta_amazon, "Amazon", 320, 350, days_ago=10)
        _price(db, atta_amazon, "Amazon", 290, 350)
        _price(db, atta_flipkart, "Flipkart", 280, 350, availability="out_of_stock")
        fortune = _product(db, "f1", "Fortune Atta 10 kg", "10 kg")
        _price(db, fortune, "Zepto", 500, 520, days_ago=5)
        _price(db, fortune, "Zepto", 540, 560)
        old = _product(db, "o1", "Old listing")
        _price(db, old, "Amazon", 10, None, days_ago=60)
        db.commit()

    response = env["client"].post("/api/compare/products", json={"lines": [[atta_amazon, atta_flipkart], [fortune]]})
    assert response.status_code == 200
    body = response.json()
    first, second = body["items"]
    # The out-of-stock Flipkart price can't be bought, so Amazon is today's best price.
    assert first["price"] == 290 and first["platform"] == "Amazon" and first["url"].startswith("https://www.amazon.com/")
    assert first["discount_percent"] == 17 and first["mrp"] == 350
    # The range is Amazon's own: the out-of-stock Flipkart price (280) is not a fall in the Amazon price.
    assert first["lowest_30d"] == 290 and first["highest_30d"] == 320
    assert first["in_stock_stores"] == 1 and len(first["stores"]) == 2 and first["stores"][1]["in_stock"] is False
    assert first["unit_price"] == {"value": 58.0, "unit": "kg"}
    assert second["price"] == 540 and second["lowest_30d"] == 500 and second["unit_price"] == {"value": 54.0, "unit": "kg"}
    assert first["deal_score"] > second["deal_score"]  # atta is below its 30-day high; Fortune is at its high
    assert body["best_value_index"] == 0 and body["history_days"] == 30


def test_compare_needs_two_or_three_items(env):
    with env["factory"]() as db:
        ids = [_product(db, f"p{n}", f"Product {n}") for n in range(4)]
        db.commit()
    client = env["client"]
    assert client.post("/api/compare/products", json={"lines": [[ids[0]]]}).status_code == 422
    assert client.post("/api/compare/products", json={"lines": [[i] for i in ids]}).status_code == 422
    missing = client.post("/api/compare/products", json={"lines": [[ids[0]], [999999]]})
    assert missing.status_code == 404


def test_item_without_a_buyable_price_is_shown_as_out_of_stock(env):
    with env["factory"]() as db:
        a = _product(db, "x1", "Thing A")
        b = _product(db, "x2", "Thing B")
        _price(db, a, "Amazon", 100, 120)
        _price(db, b, "Flipkart", 90, 100, availability="out_of_stock")
        db.commit()
    body = env["client"].post("/api/compare/products", json={"lines": [[a], [b]]}).json()
    assert body["items"][1]["price"] is None and body["items"][1]["deal_score"] is None
    assert body["best_value_index"] == 0
